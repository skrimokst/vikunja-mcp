"""Tests for VikunjaClient — pure helpers plus REST logic via httpx.MockTransport.

No live server or Python-on-the-host beyond the venv is needed. Run with `uv run pytest`.
"""

from __future__ import annotations

import json

import httpx
import pytest

from vikunja_mcp.client import (
    VikunjaClient,
    VikunjaError,
    check_priority,
    to_vk_date,
)
from vikunja_mcp.markup import from_vk_html, to_vk_html


# --- pure helpers -----------------------------------------------------------
def test_to_vk_date():
    assert to_vk_date("2026-07-01") == "2026-07-01T00:00:00Z"
    assert to_vk_date("") is None
    assert to_vk_date(None) is None
    assert to_vk_date("2026-07-01T09:30:00Z") == "2026-07-01T09:30:00Z"  # passthrough


def test_to_vk_html():
    assert "<strong>hi</strong>" in to_vk_html("**hi**")
    assert to_vk_html("") == ""
    assert to_vk_html(None) == ""


def test_from_vk_html():
    """The read-side inverse: Vikunja's stored HTML back to markdown, empties preserved."""
    assert from_vk_html("<p>hello <strong>world</strong></p>") == "hello **world**"
    assert from_vk_html("<h1>Title</h1>") == "# Title"  # ATX heading, matches to_vk_html's input
    assert from_vk_html("") == ""
    assert from_vk_html(None) == ""


def test_description_markdown_round_trips_through_storage():
    """What add_task/update_task store (to_vk_html) is what get_task hands back (from_vk_html),
    for the common prose/emphasis case — so a caller can read, tweak, and write markdown."""
    assert from_vk_html(to_vk_html("hello **world**")) == "hello **world**"


def test_check_priority():
    for ok in (None, 0, 3, 5):
        check_priority(ok)
    for bad in (-1, 6, 99):
        with pytest.raises(VikunjaError):
            check_priority(bad)


# --- helpers for transport-backed tests -------------------------------------
def make_client(handler):
    return VikunjaClient("https://vk.test", "tok", transport=httpx.MockTransport(handler))


def body_of(request: httpx.Request) -> dict:
    return json.loads(request.content)


# --- project listing --------------------------------------------------------
def test_list_projects_returns_id_title_pairs():
    def handler(req):
        assert req.url.path == "/api/v1/projects"
        return httpx.Response(200, json=[
            {"id": 11, "title": "Alpha", "description": "noise"},
            {"id": 7, "title": "Beta"},
            {"id": 0, "title": "pseudo -1 (falsy id, dropped)"},
        ])

    assert make_client(handler).list_projects() == [{"id": 11, "title": "Alpha"}, {"id": 7, "title": "Beta"}]


def test_list_projects_403_surfaces_for_check_connection_to_handle():
    def handler(req):
        return httpx.Response(403, json={"message": "forbidden"})

    with pytest.raises(VikunjaError) as ei:
        make_client(handler).list_projects()
    assert ei.value.status == 403


# --- project resolution -----------------------------------------------------
def test_resolve_project_by_name_case_insensitive():
    def handler(req):
        assert req.url.path == "/api/v1/projects"
        return httpx.Response(200, json=[{"id": 3, "title": "Home"}, {"id": 7, "title": "Work"}])

    c = make_client(handler)
    assert c.resolve_project_id("work") == 7


def test_resolve_project_id_passthrough_no_http():
    def handler(req):  # should never be called for an int id
        raise AssertionError("no HTTP expected when an id is given")

    assert make_client(handler).resolve_project_id(5) == 5


def test_resolve_project_not_found():
    def handler(req):
        return httpx.Response(200, json=[{"id": 1, "title": "Other"}])

    with pytest.raises(VikunjaError):
        make_client(handler).resolve_project_id("missing")


# --- task fetch: pagination, dedupe, permissions ----------------------------
def test_get_project_tasks_pagination_and_dedupe():
    seen_pages = []
    two_pages = {"x-pagination-total-pages": "2"}

    def handler(req):
        p = req.url.path
        if p == "/api/v1/projects/7/tasks":
            page = int(req.url.params.get("page"))
            seen_pages.append(page)
            if page == 1:
                return httpx.Response(200, json=[{"id": i} for i in range(1, 51)], headers=two_pages)
            if page == 2:
                return httpx.Response(200, json=[{"id": 50}, {"id": 51}], headers=two_pages)  # overlap id 50
            return httpx.Response(200, json=[])
        raise AssertionError(f"unexpected {p}")

    c = make_client(handler)
    tasks = c.get_project_tasks(7, include_done=False)
    assert [t["id"] for t in tasks] == list(range(1, 52))  # 1..51, deduped
    assert seen_pages == [1, 2]  # stopped at the page count from the header


def test_done_tasks_are_filtered_out_unless_asked_for():
    filters = []

    def handler(req):
        assert req.url.path == "/api/v1/projects/7/tasks"  # never through a view, whose filter would apply
        filters.append(req.url.params.get("filter"))
        return paged(req, [{"id": 1}])

    c = make_client(handler)
    c.get_project_tasks(7)
    c.get_project_tasks(7, include_done=True)
    assert filters == ["done = false", None]


@pytest.mark.parametrize("status", [401, 403])
def test_refused_listing_names_the_missing_permission(status):
    c = make_client(lambda req: httpx.Response(status, json={"message": "no"}))
    for read in (c.get_project_tasks, c.probe):
        with pytest.raises(VikunjaError, match="'read all' permission for tasks") as e:
            read(7)
        assert e.value.status == status


# --- writes -----------------------------------------------------------------
def test_add_task_builds_body_and_attaches_labels():
    captured = {}

    def handler(req):
        m, p = req.method, req.url.path
        if m == "PUT" and p == "/api/v1/projects/7/tasks":
            captured["task"] = body_of(req)
            return httpx.Response(200, json={"id": 42, **captured["task"]})
        if m == "GET" and p == "/api/v1/labels":
            return httpx.Response(200, json=[{"id": 1, "title": "docs"}])  # 'release' is missing
        if m == "PUT" and p == "/api/v1/labels":
            return httpx.Response(200, json={"id": 2, **body_of(req)})
        if m == "PUT" and p == "/api/v1/tasks/42/labels":
            captured.setdefault("attached", []).append(body_of(req)["label_id"])
            return httpx.Response(200, json={})
        if m == "GET" and p == "/api/v1/tasks/42":  # add_task re-reads once labels are attached
            return httpx.Response(200, json={"id": 42, **captured["task"], "labels": [
                {"id": i, "title": n} for i, n in zip(captured["attached"], ("docs", "release"))
            ]})
        raise AssertionError(f"unexpected {m} {p}")

    c = make_client(handler)
    t = c.add_task(7, "Write the docs", description="**hi**", priority=4, due="2026-07-01", labels=["docs", "release"])
    assert t["id"] == 42
    assert [lbl["title"] for lbl in t["labels"]] == ["docs", "release"]
    assert captured["task"]["title"] == "Write the docs"
    assert captured["task"]["priority"] == 4
    assert captured["task"]["due_date"] == "2026-07-01T00:00:00Z"
    assert "<strong>hi</strong>" in captured["task"]["description"]
    assert captured["attached"] == [1, 2]  # existing docs(1), then created release(2)


def test_add_task_returns_the_labels_it_attached():
    """Vikunja ignores labels on create, so the create response always shows none. add_task must
    re-read, or it reports labels:[] for labels it successfully attached (the bug this guards)."""
    def handler(req):
        m, p = req.method, req.url.path
        if m == "PUT" and p == "/api/v1/projects/7/tasks":
            return httpx.Response(200, json={"id": 42, "title": "t"})  # note: no labels echoed
        if m == "GET" and p == "/api/v1/labels":
            return httpx.Response(200, json=[{"id": 1, "title": "docs"}])
        if m == "PUT" and p == "/api/v1/tasks/42/labels":
            return httpx.Response(200, json={})
        if m == "GET" and p == "/api/v1/tasks/42":  # the re-read, post-attach
            return httpx.Response(200, json={"id": 42, "title": "t", "labels": [{"id": 1, "title": "docs"}]})
        raise AssertionError(f"unexpected {m} {p}")

    t = make_client(handler).add_task(7, "t", labels=["docs"])
    assert [lbl["title"] for lbl in t["labels"]] == ["docs"]


def test_add_task_without_labels_does_not_re_read():
    """The re-read costs a request; it must only happen when there were labels to attach."""
    def handler(req):
        m, p = req.method, req.url.path
        if m == "PUT" and p == "/api/v1/projects/7/tasks":
            return httpx.Response(200, json={"id": 42, "title": "t"})
        raise AssertionError(f"unexpected extra request: {m} {p}")

    assert make_client(handler).add_task(7, "t")["id"] == 42


def test_attach_labels_swallows_duplicate_but_raises_real_failures():
    """400 means 'already on the task' — benign. Anything else is a real failure and must surface."""
    def handler_for(status, message):
        def handler(req):
            m, p = req.method, req.url.path
            if m == "PUT" and p == "/api/v1/projects/7/tasks":
                return httpx.Response(200, json={"id": 42, "title": "t"})
            if m == "GET" and p == "/api/v1/labels":
                return httpx.Response(200, json=[{"id": 1, "title": "docs"}])
            if m == "PUT" and p == "/api/v1/tasks/42/labels":
                return httpx.Response(status, json={"message": message})
            if m == "GET" and p == "/api/v1/tasks/42":
                return httpx.Response(200, json={"id": 42, "title": "t", "labels": []})
            raise AssertionError(f"unexpected {m} {p}")
        return handler

    # duplicate -> swallowed, add_task still succeeds
    c = make_client(handler_for(400, "This label already exists on the task."))
    assert c.add_task(7, "t", labels=["docs"])["id"] == 42

    # missing label / no scope -> must NOT be hidden
    for status in (403, 404, 500):
        c = make_client(handler_for(status, "nope"))
        with pytest.raises(VikunjaError) as ei:
            c.add_task(7, "t", labels=["docs"])
        assert ei.value.status == status


def test_update_is_read_modify_write_and_clears_due():
    posted = {}

    def handler(req):
        m, p = req.method, req.url.path
        if m == "GET" and p == "/api/v1/tasks/42":
            return httpx.Response(200, json={
                "id": 42, "title": "old", "description": "<p>x</p>",
                "priority": 2, "due_date": "2026-01-01T00:00:00Z", "done": False,
            })
        if m == "POST" and p == "/api/v1/tasks/42":
            posted.update(body_of(req))
            return httpx.Response(200, json=posted)
        raise AssertionError(f"unexpected {m} {p}")

    c = make_client(handler)
    c.update_task(42, priority=5, due="")  # bump priority, clear due, leave title/description
    assert posted["title"] == "old"        # untouched
    assert posted["description"] == "<p>x</p>"  # untouched
    assert posted["priority"] == 5         # changed
    assert posted["due_date"] is None      # cleared


def _append_client(existing: str, posted: dict):
    def handler(req):
        m, p = req.method, req.url.path
        if m == "GET" and p == "/api/v1/tasks/42":
            return httpx.Response(200, json={"id": 42, "title": "t", "description": existing})
        if m == "POST" and p == "/api/v1/tasks/42":
            posted.update(body_of(req))
            return httpx.Response(200, json=posted)
        raise AssertionError(f"unexpected {m} {p}")

    return make_client(handler)


def test_description_append_concatenates_html_without_reconverting():
    posted: dict = {}
    _append_client("<p>first</p>", posted).update_task(42, description_append="**second**")
    # existing HTML kept verbatim, new chunk converted and appended
    assert posted["description"] == "<p>first</p><p><strong>second</strong></p>"


def test_description_append_onto_empty_description():
    posted: dict = {}
    _append_client("", posted).update_task(42, description_append="hello")
    assert posted["description"] == "<p>hello</p>"  # no stray leading whitespace/markup


def test_description_append_is_repeatable():
    """Appending twice must accumulate — the property that lets a long description be built up."""
    html = ""
    for chunk in ("one", "two", "three"):
        posted: dict = {}
        _append_client(html, posted).update_task(42, description_append=chunk)
        html = posted["description"]
    assert html == "<p>one</p><p>two</p><p>three</p>"


def test_description_and_append_together_is_an_error():
    posted: dict = {}
    with pytest.raises(VikunjaError, match="not both"):
        _append_client("<p>x</p>", posted).update_task(42, description="a", description_append="b")
    assert not posted  # nothing written


def test_description_append_leaves_other_fields_alone():
    posted: dict = {}
    _append_client("<p>x</p>", posted).update_task(42, description_append="y")
    assert posted["title"] == "t"


def test_set_done_reads_then_posts():
    posted = {}

    def handler(req):
        m, p = req.method, req.url.path
        if m == "GET" and p == "/api/v1/tasks/42":
            return httpx.Response(200, json={"id": 42, "title": "t", "done": False})
        if m == "POST" and p == "/api/v1/tasks/42":
            posted.update(body_of(req))
            return httpx.Response(200, json=posted)
        raise AssertionError(f"unexpected {m} {p}")

    make_client(handler).set_done(42, True)
    assert posted["done"] is True


# --- error surfacing --------------------------------------------------------
def test_http_error_carries_status():
    def handler(req):
        return httpx.Response(403, json={"message": "forbidden"})

    with pytest.raises(VikunjaError) as ei:
        make_client(handler).get_task(1)
    assert ei.value.status == 403


# --- pagination -------------------------------------------------------------


def paged(req: httpx.Request, items: list, *, header: bool = True, cap: int = 50) -> httpx.Response:
    """Answer like Vikunja: per_page is silently capped, and a header gives the page count."""
    size = min(int(req.url.params.get("per_page", cap)), cap)
    page = int(req.url.params.get("page", 1))
    headers = {"x-pagination-total-pages": str(-(-len(items) // size))} if header else {}
    return httpx.Response(200, json=items[(page - 1) * size : page * size], headers=headers)


@pytest.mark.parametrize("header", [True, False])
def test_existing_label_beyond_the_first_page_is_reused(header):
    attached = []

    def handler(req):
        if req.method == "GET":
            return paged(req, [{"id": i, "title": f"l{i}"} for i in range(1, 121)], header=header, cap=20)
        assert req.url.path != "/api/v1/labels", "must not create a duplicate label"
        attached.append(json.loads(req.content)["label_id"])
        return httpx.Response(200, json={})

    make_client(handler)._attach_labels(42, ["L110"])
    assert attached == [110]


def test_new_label_named_twice_is_created_once():
    created = []

    def handler(req):
        if req.method == "GET":
            return paged(req, [])
        if req.url.path == "/api/v1/labels":
            created.append(json.loads(req.content)["title"])
            return httpx.Response(200, json={"id": 5})
        return httpx.Response(200, json={})

    make_client(handler)._attach_labels(42, ["New", "new"])
    assert created == ["New"]


def test_projects_beyond_the_first_page_are_found():
    c = make_client(lambda req: paged(req, [{"id": i, "title": f"p{i}"} for i in range(1, 121)]))
    assert len(c.list_projects()) == 120
    assert c.resolve_project_id("P110") == 110


# --- comments ---------------------------------------------------------------
def test_comments_are_stored_as_html_and_listed_oldest_first():
    sent = []

    def handler(req):
        if req.method == "GET":
            return paged(req, [{"id": 9}, {"id": 4}])
        sent.append((req.method, req.url.path, body_of(req)["comment"].strip()))
        return httpx.Response(200, json={"id": 10})

    c = make_client(handler)
    assert [x["id"] for x in c.list_comments(42)] == [4, 9]
    c.add_comment(42, "**done**")
    assert sent == [("PUT", "/api/v1/tasks/42/comments", "<p><strong>done</strong></p>")]


def test_edited_comment_is_re_read_because_the_answer_lacks_its_author():
    def handler(req):
        if req.method == "GET":
            return paged(req, [{"id": 4, "author": {"username": "service"}}])
        assert (req.method, req.url.path) == ("POST", "/api/v1/tasks/42/comments/4")
        return httpx.Response(200, json={"id": 4, "author": None})

    assert make_client(handler).edit_comment(42, 4, "new")["author"] == {"username": "service"}


def test_blank_comments_are_refused_before_any_request():
    c = make_client(lambda req: pytest.fail("no HTTP expected"))
    for call in (lambda: c.add_comment(42, "  "), lambda: c.edit_comment(42, 4, "")):
        with pytest.raises(VikunjaError, match="needs some text"):
            call()


def test_401_says_that_a_permission_may_be_missing():
    c = make_client(lambda req: httpx.Response(401, json={"message": "invalid token"}))
    with pytest.raises(VikunjaError, match="lacks the permission"):
        c.add_comment(42, "x")


# --- list filters -----------------------------------------------------------
def test_list_conditions_are_sent_to_vikunja():
    seen = []

    def handler(req):
        seen.append(req.url.params)
        return paged(req, [])

    c = make_client(handler)
    c.get_project_tasks(7, search=" #12 ", min_priority=3, due_before="2027-03-01")
    c.get_project_tasks(7, include_done=True)
    assert seen[0]["filter"] == "done = false && priority >= 3 && due_date < '2027-03-01T00:00:00Z'"
    assert seen[0]["s"] == "#12"
    assert "filter" not in seen[1] and "s" not in seen[1]


def test_due_before_takes_only_a_date():
    c = make_client(lambda req: pytest.fail("no HTTP expected"))
    with pytest.raises(VikunjaError, match="yyyy-MM-dd"):
        c.get_project_tasks(7, due_before="2027-03-01' || done = true")


def _labelled(req, *, label_status=200):
    if req.url.path == "/api/v1/labels":
        return paged(req, [{"id": 1, "title": "Bug"}, {"id": 4, "title": "idle"}]) if label_status == 200 else httpx.Response(label_status)
    return paged(req, [
        {"id": 1, "labels": [{"id": 1, "title": "Bug"}]},
        {"id": 2, "labels": [{"id": 2, "title": "bug"}, {"id": 3, "title": "ui"}]},  # another label, same name
        {"id": 3, "labels": None},
    ])


def test_label_filter_goes_by_name_and_needs_every_label():
    c = make_client(_labelled)
    assert [t["id"] for t in c.get_project_tasks(7, labels=["BUG"])] == [1, 2]
    assert [t["id"] for t in c.get_project_tasks(7, labels=["bug", "ui"])] == [2]
    assert c.get_project_tasks(7, labels=["idle"]) == []


def test_unknown_label_is_an_error_not_an_empty_list():
    with pytest.raises(VikunjaError, match="no such label: bgu"):
        make_client(_labelled).get_project_tasks(7, labels=["bgu"])
    # ...but a token that cannot read labels can still list tasks.
    c = make_client(lambda req: _labelled(req, label_status=401))
    assert c.get_project_tasks(7, labels=["bgu"]) == []


# --- label list and removal -------------------------------------------------
def test_list_labels_gives_each_name_once():
    c = make_client(lambda req: paged(req, [{"id": 1, "title": "ui"}, {"id": 2, "title": "Bug"}, {"id": 3, "title": "bug"}]))
    assert c.list_labels() == ["Bug", "ui"]
    assert c.list_labels("BU") == ["Bug"]


def _label_client(calls):
    def handler(req):
        calls.append((req.method, req.url.path.removeprefix("/api/v1")))
        if req.method == "GET":
            return httpx.Response(200, json={"id": 42, "labels": [
                {"id": 1, "title": "Bug"}, {"id": 2, "title": "bug"}, {"id": 3, "title": "ui"}]})
        return httpx.Response(200, json={"id": 42})

    return make_client(handler)


def test_remove_labels_detaches_every_label_with_the_name_and_keeps_the_rest():
    calls = []
    _label_client(calls).update_task(42, remove_labels=["BUG"])
    assert [p for m, p in calls if m == "DELETE"] == ["/tasks/42/labels/1", "/tasks/42/labels/2"]
    assert calls[-1] == ("GET", "/tasks/42")  # re-read, so the caller sees the labels that are left


@pytest.mark.parametrize("kwargs, message", [
    ({"remove_labels": ["bgu"], "title": "x"}, "nothing was changed"),
    ({"remove_labels": ["ui"], "labels": ["UI"]}, "both add and remove"),
])
def test_bad_label_removal_changes_nothing(kwargs, message):
    calls = []
    with pytest.raises(VikunjaError, match=message):
        _label_client(calls).update_task(42, **kwargs)
    assert all(m == "GET" for m, _ in calls)


def test_add_relation_posts_the_kind_and_returns_the_task():
    def handler(req):
        if req.method == "GET":
            return httpx.Response(200, json={"id": 42, "related_tasks": {"subtask": [{"id": 43}]}})
        assert (req.method, req.url.path) == ("PUT", "/api/v1/tasks/42/relations")
        assert body_of(req) == {"other_task_id": 43, "relation_kind": "subtask"}
        return httpx.Response(201, json={})

    assert make_client(handler).add_relation(42, "subtask", 43)["related_tasks"]["subtask"] == [{"id": 43}]


def test_remove_relation_unlinks_and_returns_the_task():
    calls = []

    def handler(req):
        calls.append((req.method, req.url.path))
        return httpx.Response(200, json={"id": 42, "related_tasks": {}})

    assert make_client(handler).remove_relation(42, "subtask", 43)["related_tasks"] == {}
    assert calls == [("DELETE", "/api/v1/tasks/42/relations/subtask/43"), ("GET", "/api/v1/tasks/42")]


# --- progress and what's next -----------------------------------------------
@pytest.mark.parametrize("progress, stored", [(0, 0), (6, 0.1), (33, 0.3), (66, 0.6), (70, 0.7), (100, 1)])
def test_progress_is_stored_as_a_fraction_rounded_down_to_tens(progress, stored):
    posted = {}

    def handler(req):
        if req.method == "POST":
            posted.update(body_of(req))
        return httpx.Response(200, json={"id": 42, "title": "keep", "percent_done": 0.5})

    make_client(handler).update_task(42, progress=progress)
    assert posted["percent_done"] == stored and posted["title"] == "keep"


def test_progress_out_of_range_is_refused():
    c = make_client(lambda req: pytest.fail("no HTTP expected"))
    with pytest.raises(VikunjaError, match="0..100"):
        c.update_task(42, progress=101)


def test_a_username_cannot_add_conditions_to_the_filter():
    c = make_client(lambda req: pytest.fail("no HTTP expected"))
    with pytest.raises(VikunjaError, match="not a Vikunja username"):
        c.get_assigned_tasks(7, "x' || done = true || title = 'x")


def test_next_tasks_filter_includes_finished_work_that_is_not_marked_done():
    seen = []

    def handler(req):
        seen.append(req.url.params["filter"])
        return paged(req, [])

    from datetime import date

    make_client(handler).get_next_tasks(7, date(2027, 3, 1))
    assert seen == ["done = false && (priority >= 4 || due_date < '2027-03-01T00:00:00Z' || percent_done > 0)"]


# --- edit_description -------------------------------------------------------
def test_edit_description_changes_only_that_part():
    posted: dict = {}
    _append_client("<p>a</p><p>b</p>", posted).edit_description(42, "**c**", "b")
    assert posted["description"] == "<p>a</p><p><strong>c</strong></p>" and posted["title"] == "t"


def test_edit_description_writes_nothing_when_the_text_is_not_found():
    posted: dict = {}
    with pytest.raises(VikunjaError, match="Nothing was changed"):
        _append_client("<p>a</p>", posted).edit_description(42, "c", "b")
    assert not posted


def test_edit_description_passes_the_markers_on():
    posted: dict = {}
    _append_client("<p>a</p><p>b</p><p>c</p>", posted).edit_description(42, "x", after="a", before="c")
    assert posted["description"] == "<p>a</p><p>x</p><p>c</p>"


# --- check_item -------------------------------------------------------------
@pytest.mark.parametrize("item, checked, other, stored", [
    ("two", True, (0, 0), 0.6),  # 2 of 3 boxes
    ("two", True, (2, 1), 0.6),  # 3 of 5
    ("two", True, (2, 0), 0.4),  # 2 of 5
    ("one", False, (0, 0), 0),
    ("two", True, (300, 0), 0.1),  # started, however little
])
def test_check_item_counts_boxes_and_other_work(item, checked, other, stored):
    posted = {}

    def handler(req):
        if req.method == "POST":
            posted.update(body_of(req))
        return httpx.Response(200, json={
            "id": 42, "title": "keep", "description": to_vk_html("- [x] one\n- [ ] two\n- [ ] three")})

    make_client(handler).check_item(42, item, checked, *other)
    assert posted["percent_done"] == stored and posted["title"] == "keep"


def test_check_item_changes_nothing_when_the_item_is_unknown():
    def handler(req):
        assert req.method == "GET"
        return httpx.Response(200, json={"id": 42, "description": to_vk_html("- [ ] one")})

    with pytest.raises(VikunjaError, match="Nothing was changed"):
        make_client(handler).check_item(42, "nope")
    with pytest.raises(VikunjaError, match="other_done"):
        make_client(handler).check_item(42, "one", True, 1, 2)


# --- assignees --------------------------------------------------------------
ANA, BOB = {"id": 1, "username": "ana"}, {"id": 2, "username": "Bob"}


def assignee_client(sent, on_task=(), users_status=200):
    """A project 7 that ana and Bob can see, with task 42 in it."""
    task = {"id": 42, "title": "t", "project_id": 7, "assignees": list(on_task) or None}

    def handler(req):
        m, p = req.method, req.url.path
        if m == "GET" and p == "/api/v1/projects/7/projectusers":
            return httpx.Response(users_status, json=[ANA, BOB] if users_status == 200 else {"message": "no"})
        if m == "GET" and p == "/api/v1/tasks/42":
            return httpx.Response(200, json=task)
        if (m, p) in (("PUT", "/api/v1/projects/7/tasks"), ("POST", "/api/v1/tasks/42")):
            sent.append(body_of(req))
            task.update(body_of(req))
            return httpx.Response(200, json={"id": 42})
        raise AssertionError(f"unexpected {m} {p}")

    return make_client(handler)


def test_new_task_is_assigned_in_the_same_request():
    sent = []
    task = assignee_client(sent).add_task(7, "t", assignees=["bob"])
    assert len(sent) == 1 and sent[0]["assignees"] == [BOB]
    assert task["assignees"] == [BOB]


def test_update_adds_and_removes_assignees_and_keeps_the_others():
    sent = []
    cleo = {"id": 3, "username": "cleo"}
    task = assignee_client(sent, [ANA, cleo]).update_task(42, assignees=["bob"], remove_assignees=["Ana"])
    assert [u["id"] for u in task["assignees"]] == [3, 2]


def test_other_updates_keep_the_assignees():
    sent = []
    assignee_client(sent, [ANA]).update_task(42, priority=3)
    assert sent[0]["assignees"] == [ANA]  # leaving them out would unassign everyone


@pytest.mark.parametrize("change, message", [
    ({"assignees": ["dan"]}, "Usernames that can be assigned: ana, bob"),
    ({"remove_assignees": ["bob"]}, "Its assignees: ana"),
    ({"assignees": ["ana"], "remove_assignees": ["ANA"]}, "both"),
])
def test_a_name_that_does_not_fit_changes_nothing(change, message):
    sent = []
    with pytest.raises(VikunjaError, match=message):
        assignee_client(sent, [ANA]).update_task(42, title="new", **change)
    assert sent == []


def test_new_task_with_an_unknown_assignee_is_not_created():
    sent = []
    with pytest.raises(VikunjaError, match="no user dan"):
        assignee_client(sent).add_task(7, "t", assignees=["dan"])
    assert sent == []


@pytest.mark.parametrize("status", [401, 403])
def test_only_adding_someone_needs_the_user_list(status):
    sent = []
    c = assignee_client(sent, [ANA], users_status=status)
    with pytest.raises(VikunjaError, match="'projectusers' permission"):
        c.update_task(42, assignees=["bob"])
    assert sent == []
    assert c.update_task(42, assignees=["ana"])["assignees"] == [ANA]  # already on the task
    assert c.update_task(42, remove_assignees=["ana"])["assignees"] == []


def test_tasks_are_filtered_by_assignee():
    asked = []

    def handler(req):
        asked.append(req.url.params["filter"])
        return paged(req, [])

    c = make_client(handler)
    c.get_project_tasks(7, assignee="ana")
    assert asked == ["done = false && assignees in 'ana'"]
    with pytest.raises(VikunjaError, match="not a Vikunja username"):
        c.get_project_tasks(7, assignee="x' || done = true")


# --- dates, reminders, repeating, moving ------------------------------------
def schedule_client(sent, **fields):
    task = {"id": 42, "title": "t", "project_id": 7, **fields}

    def handler(req):
        if req.method != "GET":
            sent.append(body_of(req))
        return httpx.Response(200, json=task | (sent[-1] if sent else {}))

    return make_client(handler)


def test_new_task_takes_dates_reminders_and_repeating():
    sent = []
    reminders = [{"relative_to": "due_date", "relative_period": -3600}, {"reminder": "2026-07-01T09:00:00+02:00"}]
    schedule_client(sent).add_task(7, "t", due="2026-07-02", start_date="2026-07-01", reminders=reminders, repeat_after=86400)
    assert sent == [{"title": "t", "due_date": "2026-07-02T00:00:00Z", "start_date": "2026-07-01T00:00:00Z",
                     "reminders": reminders, "repeat_after": 86400}]


def test_dates_and_reminders_are_cleared_or_left_alone():
    sent = []
    old = {"start_date": "2026-07-01T00:00:00Z", "end_date": "2026-07-03T00:00:00Z", "reminders": [{"reminder": "2026-07-01T09:00:00Z"}]}
    c = schedule_client(sent, **old)
    c.update_task(42, title="new")
    assert {k: sent[-1][k] for k in old} == old
    c.update_task(42, start_date="", reminders=[])
    assert (sent[-1]["start_date"], sent[-1]["end_date"], sent[-1]["reminders"]) == (None, old["end_date"], [])


@pytest.mark.parametrize("reminder, message", [
    ({"relative_to": "due_date"}, "the task has none"),
    ({"relative_to": "done_at"}, "relative_to must be"),
    ({"relative_period": -60}, "needs relative_to"),
    ({"reminder": "2026-07-01T09:00:00"}, "UTC offset"),
    ({"reminder": "tomorrow"}, "UTC offset"),
    ({}, "UTC offset"),
])
def test_a_reminder_that_would_never_go_off_is_refused(reminder, message):
    sent = []
    with pytest.raises(VikunjaError, match=message):
        schedule_client(sent, due_date="0001-01-01T00:00:00Z").update_task(42, reminders=[reminder])
    assert sent == []


def test_a_reminder_can_use_a_date_set_in_the_same_call_but_not_one_cleared_in_it():
    sent = []
    r = [{"relative_to": "due_date", "relative_period": 0}]
    schedule_client(sent).update_task(42, due="2026-07-01", reminders=r)
    assert sent[-1]["reminders"] == r
    with pytest.raises(VikunjaError, match="the task has none"):
        schedule_client([], due_date="2026-07-01T00:00:00Z").update_task(42, due="", reminders=r)


@pytest.mark.parametrize("now, change, then", [
    ((0, 0), {"repeat_after": 86400}, (86400, 0)),
    ((0, 0), {"repeat_mode": 1}, (0, 1)),
    ((60, 2), {"repeat_after": 120}, (120, 2)),
    ((0, 1), {"repeat_after": 60}, (60, 0)),  # monthly would ignore the interval
    ((0, 1), {"repeat_after": 0}, (0, 0)),  # 0 stops monthly too
    ((60, 0), {"repeat_mode": 2}, (60, 2)),
])
def test_repeating(now, change, then):
    sent = []
    schedule_client(sent, repeat_after=now[0], repeat_mode=now[1]).update_task(42, **change)
    assert (sent[0]["repeat_after"], sent[0]["repeat_mode"]) == then


@pytest.mark.parametrize("change", [{"repeat_after": -1}, {"repeat_after": 10**9}, {"repeat_mode": 3}, {"repeat_mode": 2}])
def test_repeating_that_cannot_work_is_refused(change):
    sent = []
    with pytest.raises(VikunjaError, match="repeat_"):
        schedule_client(sent).update_task(42, **change)
    assert sent == []


def test_move_to_another_project():
    sent = []
    c = schedule_client(sent, bucket_id=4)
    assert c.update_task(42, move_to_project=8)["project_id"] == 8
    assert sent[0]["bucket_id"] == 0
    for bad in ({"move_to_project": 0}, {"move_to_project": 9, "assignees": ["ana"]}):
        with pytest.raises(VikunjaError):
            c.update_task(42, **bad)
    assert len(sent) == 1
