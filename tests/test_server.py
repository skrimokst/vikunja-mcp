"""Tests for the tool layer — project resolution and readiness, which is where the multi-project
setup (no VIKUNJA_PROJECT_ID in the env, a project_id on every call) is easy to get wrong — plus
the payload shaping in _fmt_task.

The env is patched per test; no live server is needed.
"""

from __future__ import annotations

import asyncio
import json
import re

import httpx
import pytest
from mcp import Client
from mcp.extensions.skills.client import SkillsClientExtension

from vikunja_mcp import server
from vikunja_mcp.client import VikunjaClient
from vikunja_mcp.config import TOKEN_SETUP_HELP
from vikunja_mcp.server import _fmt_date, _fmt_related, _fmt_task

VIKUNJA_ENV = ("VIKUNJA_URL", "VIKUNJA_API_TOKEN", "VIKUNJA_PROJECT_ID", "VIKUNJA_PROJECT")

ZERO = "0001-01-01T00:00:00Z"  # Vikunja's "unset" for every date field


@pytest.fixture
def env(monkeypatch):
    """Start from a clean slate — the operator's own Vikunja env must not leak into the tests."""
    for name in VIKUNJA_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("VIKUNJA_URL", "https://vk.test")
    monkeypatch.setenv("VIKUNJA_API_TOKEN", "tok")
    return monkeypatch


def no_http(*args, **kwargs):
    raise AssertionError("no HTTP expected")


def test_check_connection_without_project_lists_available_projects(env, monkeypatch):
    """No project named: prove the token by listing projects and hand back the ids to choose from,
    instead of demanding one up front."""
    class FakeClient:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return None

        def list_projects(self):
            return [{"id": 11, "title": "Alpha"}, {"id": 7, "title": "Beta"}]

    monkeypatch.setattr(server, "_client", lambda cfg: FakeClient())

    out = server.check_connection()

    assert out["ready"] is True
    assert out["projects"] == [{"id": 11, "title": "Alpha"}, {"id": 7, "title": "Beta"}]
    assert "project" not in out  # the singular key is only for the with-a-project path


def test_check_connection_no_project_and_no_list_scope_points_at_project_id(env, monkeypatch):
    """A token scoped to specific projects gets 403 on GET /projects — that is not a broken setup,
    so say 'pass a project_id' rather than reporting the raw scope error."""
    from vikunja_mcp.client import VikunjaError

    class FakeClient:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return None

        def list_projects(self):
            raise VikunjaError("GET /projects -> HTTP 403 forbidden", status=403)

    monkeypatch.setattr(server, "_client", lambda cfg: FakeClient())

    out = server.check_connection()

    assert out["ready"] is False
    assert "pass a project_id" in " ".join(out["issues"])


def test_check_connection_probes_the_project_id_passed(env, monkeypatch):
    """An explicit project_id is what gets probed — a default is not required."""
    probed = []

    class FakeClient:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return None

        def probe(self, project):
            probed.append(project)
            return {"project_id": project}

    monkeypatch.setattr(server, "_client", lambda cfg: FakeClient())

    out = server.check_connection(project_id=7)

    assert probed == [7]
    assert out["ready"] is True
    assert out["project"] == 7


def test_check_connection_project_id_overrides_the_default(env, monkeypatch):
    env.setenv("VIKUNJA_PROJECT_ID", "3")
    probed = []

    class FakeClient:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return None

        def probe(self, project):
            probed.append(project)
            return {"project_id": project}

    monkeypatch.setattr(server, "_client", lambda cfg: FakeClient())

    assert server.check_connection(project_id=7)["project"] == 7
    assert server.check_connection()["project"] == 3  # falls back to the default when omitted
    assert probed == [7, 3]


def test_missing_token_is_reported_before_any_project_check(env, monkeypatch):
    env.delenv("VIKUNJA_API_TOKEN")
    monkeypatch.setattr(server, "_client", no_http)

    out = server.check_connection(project_id=7)

    assert out["ready"] is False
    assert any("VIKUNJA_API_TOKEN" in i for i in out["issues"])


def test_token_help_flag_prints_command_and_does_not_start_server(capsys, monkeypatch):
    """`vikunja-mcp --token-help` reprints the setup command and returns before mcp.run()."""
    monkeypatch.setattr(server.mcp, "run", lambda *a, **k: pytest.fail("server must not start"))

    server.main(["--token-help"])

    out = capsys.readouterr().out
    assert out.strip() == TOKEN_SETUP_HELP
    assert "PowerShell" in out and "VIKUNJA_API_TOKEN" in out


def test_get_task_returns_description_as_markdown(env, monkeypatch):
    """Vikunja stores the description as HTML; get_task converts it back so reads are markdown too."""
    class FakeClient:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return None

        def get_task(self, task_id):
            return _raw(id=task_id, description="<p>hello <strong>world</strong></p>")

    monkeypatch.setattr(server, "_client", lambda cfg: FakeClient())

    out = server.get_task(281)

    assert out["description"] == "hello **world**"


# --- payload shaping --------------------------------------------------------
# Fixtures below are trimmed copies of what a live Vikunja 2.3.0 actually returns.


def test_fmt_date_treats_the_zero_time_as_unset():
    assert _fmt_date(ZERO) == ""
    assert _fmt_date("0001-01-01T00:00:00+01:00") == ""
    assert _fmt_date(None) == ""
    assert _fmt_date("") == ""


def test_fmt_date_passes_real_dates_through():
    assert _fmt_date("2026-07-17T13:09:53+01:00") == "2026-07-17T13:09:53+01:00"
    assert _fmt_date("2026-07-17T13:09:53+01:00", date_only=True) == "2026-07-17"


def test_fmt_related_trims_nested_tasks_to_references(env):
    """Vikunja nests the WHOLE task under each kind. A 1MB description must not ride along."""
    raw = {
        "subtask": [
            {"id": 312, "identifier": "", "title": "child", "done": False,
             "description": "x" * 100_000, "related_tasks": {}, "labels": [{"title": "l"}]},
        ]
    }
    out = _fmt_related({"related_tasks": raw})
    assert out == {"subtask": [{"id": 312, "identifier": "", "url": "https://vk.test/tasks/312", "title": "child", "done": False}]}
    assert "description" not in out["subtask"][0]


def test_fmt_related_handles_no_relations():
    assert _fmt_related({}) == {}
    assert _fmt_related({"related_tasks": None}) == {}
    assert _fmt_related({"related_tasks": {"subtask": []}}) == {}  # empty kinds dropped


def _raw(**over) -> dict:
    base = {
        "id": 306, "index": 26, "identifier": "TEST-26", "project_id": 11,
        "title": "t", "done": False, "done_at": ZERO, "priority": 0,
        "due_date": ZERO, "start_date": ZERO, "end_date": ZERO,
        "labels": None, "assignees": None, "related_tasks": {}, "reminders": None,
        "repeat_after": 0, "repeat_mode": 0,
        "created": "2026-07-17T13:09:53+01:00", "updated": "2026-07-17T13:09:53+01:00",
        # noise that must NOT surface
        "bucket_id": 4, "position": 99, "cover_image_attachment_id": 0, "reactions": None,
    }
    base.update(over)
    return base


def test_fmt_task_exposes_project_id():
    """The task-id tools take no project, so this is the only way to know where a task lives."""
    assert _fmt_task(_raw())["project_id"] == 11


def test_fmt_task_blanks_unset_dates_rather_than_showing_year_one():
    out = _fmt_task(_raw())
    for field in ("due", "done_at", "start_date", "end_date"):
        assert out[field] == "", field


def test_fmt_task_keeps_real_dates():
    out = _fmt_task(_raw(due_date="2026-08-01T00:00:00Z", done_at="2026-07-17T13:00:00Z"))
    assert out["due"] == "2026-08-01"                 # date-only
    assert out["done_at"] == "2026-07-17T13:00:00Z"   # full timestamp


def test_fmt_task_assignees_are_usernames_not_ids():
    """The tools take usernames, so that is what reading gives."""
    out = _fmt_task(_raw(assignees=[{"id": 3, "name": "", "username": "service"}]))
    assert out["assignees"] == ["service"]


def test_fmt_task_assignee_falls_back_to_name_when_username_missing():
    out = _fmt_task(_raw(assignees=[{"id": 3, "name": "Real Name", "username": ""}]))
    assert out["assignees"] == ["Real Name"]


def test_fmt_task_keeps_all_three_reminder_fields():
    """Absolute vs relative reminders are only distinguishable if all three survive."""
    out = _fmt_task(_raw(reminders=[
        {"reminder": "2026-08-01T09:00:00Z", "relative_period": 0, "relative_to": ""},
        {"reminder": ZERO, "relative_period": -3600, "relative_to": "due_date"},
    ]))
    assert out["reminders"] == [
        {"reminder": "2026-08-01T09:00:00Z", "relative_to": "", "relative_period": 0},
        {"reminder": "", "relative_to": "due_date", "relative_period": -3600},
    ]


def test_fmt_task_drops_kanban_and_ui_noise():
    out = _fmt_task(_raw())
    for junk in ("bucket_id", "position", "cover_image_attachment_id", "reactions"):
        assert junk not in out, junk


def test_fmt_task_tolerates_nulls_everywhere():
    """Vikunja sends null (not []) for empty labels/assignees/reminders."""
    out = _fmt_task(_raw())
    assert out["labels"] == []
    assert out["assignees"] == []
    assert out["reminders"] == []
    assert out["related_tasks"] == {}


# --- over the protocol ------------------------------------------------------
# Calling the functions directly skips the SDK, which decides what the client really receives.


def _over_mcp(use, **client_kwargs):
    async def run():
        async with Client(server.mcp, **client_kwargs) as client:
            return await use(client)

    return asyncio.run(run())


def test_error_text_reaches_the_client(env):
    """mcp 2.x hides the text of any exception but ToolError; ours tells Claude what to do next."""
    result = _over_mcp(lambda c: c.call_tool("list_tasks", {}))

    assert result.is_error
    assert "Ask the user which project to use" in result.content[0].text


def test_missing_token_help_reaches_the_client(env):
    env.delenv("VIKUNJA_API_TOKEN")

    result = _over_mcp(lambda c: c.call_tool("get_task", {"task_id": 1}))

    assert result.is_error
    assert TOKEN_SETUP_HELP in result.content[0].text


def test_skills_are_served_and_name_only_real_tools():
    async def use(client):
        skills = client.extension(SkillsClientExtension)
        listed = (await skills.list_skills()).skills
        files = [await skills.read_file(skill) for skill in listed]  # also verifies the digest
        return listed, files, (await client.list_tools()).tools

    listed, files, tools = _over_mcp(use, extensions=[SkillsClientExtension()])

    assert "vikunja-tasks" in [s.frontmatter["name"] for s in listed]
    tool_names = {t.name for t in tools}
    for file in files:
        mentioned = set(re.findall(r"`((?!remove_labels)[a-z]+_(?:tasks?|connection|comments?|labels|relation))\b", file.content.decode()))
        assert mentioned and mentioned <= tool_names


def test_token_help_covers_desktop_and_code(env):
    """Desktop keeps the token in the extension's settings; shell commands alone would mislead."""
    env.delenv("VIKUNJA_API_TOKEN")

    text = _over_mcp(lambda c: c.call_tool("get_task", {"task_id": 1})).content[0].text

    assert "Claude Desktop: enter the token in this extension's settings" in text
    assert "Claude Code: set it in the shell" in text


def test_tools_say_whether_they_read_change_or_overwrite():
    tools = _over_mcp(lambda c: c.list_tools()).tools
    hints = {t.name: (t.annotations.read_only_hint, t.annotations.destructive_hint) for t in tools}

    assert hints == {
        "check_connection": (True, None),
        "list_tasks": (True, None),
        "next_tasks": (True, None),
        "get_task": (True, None),
        "add_task": (False, False),
        "update_task": (False, True),
        "complete_task": (False, False),
        "edit_description": (False, True),
        "check_item": (False, False),
        "reopen_task": (False, False),
        "list_labels": (True, None),
        "list_users": (True, None),
        "add_relation": (False, False),
        "remove_relation": (False, False),
        "list_comments": (True, None),
        "add_comment": (False, False),
        "edit_comment": (False, True),
    }


def test_unknown_relation_kind_is_refused_with_the_valid_ones(env):
    args = {"task_id": 1, "kind": "child", "other_task_id": 2}
    result = _over_mcp(lambda c: c.call_tool("add_relation", args))

    assert result.is_error
    assert "parenttask" in result.content[0].text


def test_list_tasks_limit_keeps_the_first_after_sorting(env, monkeypatch):
    class FakeClient:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return None

        def resolve_project_id(self, project):
            return project

        def get_project_tasks(self, pid, **kwargs):
            return [{"id": i, "priority": i} for i in range(1, 6)]

    monkeypatch.setattr(server, "_client", lambda cfg: FakeClient())

    assert [t["id"] for t in server.list_tasks(project_id=7, limit=2)] == [5, 4]
    assert len(server.list_tasks(project_id=7)) == 5
    assert server.list_tasks(project_id=7, limit=1) == [{"id": 5, "url": "https://vk.test/tasks/5", "priority": 5}]  # nothing unset
    with pytest.raises(server.VikunjaError, match="limit"):
        server.list_tasks(project_id=7, limit=0)


# --- next_tasks -------------------------------------------------------------
class NextClient:
    def __init__(self, found=(), assigned=(), comment_error=None):
        self.found, self.assigned, self.comment_error, self.asked = list(found), list(assigned), comment_error, []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def resolve_project_id(self, project):
        return project

    def get_next_tasks(self, pid, today):
        return self.found

    def get_assigned_tasks(self, pid, username):
        self.asked.append(username)
        return self.assigned

    def latest_comments(self, task_id, count):
        if self.comment_error:
            raise self.comment_error
        return [{"id": 1, "comment": "<p>" + "x" * 600 + "</p>", "author": {"username": "service"}}][:count]


@pytest.fixture
def next_client(env, monkeypatch):
    env.delenv("VIKUNJA_USERNAME", raising=False)

    def use(**kwargs):
        fake = NextClient(**kwargs)
        monkeypatch.setattr(server, "_client", lambda cfg: fake)
        return fake

    return use


def test_next_tasks_puts_started_work_first_then_overdue_then_urgent(next_client):
    next_client(found=[
        {"id": 1, "priority": 5},
        {"id": 2, "due_date": "2020-01-01T00:00:00Z"},
        {"id": 3, "percent_done": 0.3},
        {"id": 4, "due_date": "2020-01-01T00:00:00Z", "priority": 4},
        {"id": 5, "percent_done": 1},
    ])
    out = server.next_tasks(project_id=7)

    assert [(t["id"], t["reasons"]) for t in out["tasks"]] == [
        (3, ["in progress"]), (5, ["ready to complete"]), (4, ["overdue", "urgent"]), (2, ["overdue"]), (1, ["urgent"])]
    assert out["tasks"][0]["progress"] == 30 and "labels" not in out["tasks"][0]
    assert out["tasks"][0]["recent_comments"][0]["comment"].endswith("[cut; see list_comments]")
    assert "note" not in out


def test_next_tasks_returns_seven_and_the_real_total(next_client):
    next_client(found=[{"id": i, "priority": 4} for i in range(1, 21)])
    out = server.next_tasks(project_id=7)
    assert len(out["tasks"]) == 7 and out["total"] == 20


def test_next_tasks_falls_back_to_the_users_own_tasks(next_client, env):
    fake = next_client(assigned=[{"id": 9}])
    assert "ask for their Vikunja username" in server.next_tasks(project_id=7)["note"]
    assert fake.asked == []

    env.setenv("VIKUNJA_USERNAME", "ana")
    assert server.next_tasks(project_id=7)["tasks"][0]["reasons"] == ["assigned to ana"]
    server.next_tasks(project_id=7, username="bob")
    assert fake.asked == ["ana", "bob"]


def test_unset_desktop_setting_is_not_a_username(env):
    env.setenv("VIKUNJA_USERNAME", "${user_config.vikunja_username}")
    assert server.load_config().username is None


def test_next_tasks_survives_a_token_without_comments(next_client):
    next_client(found=[{"id": 1, "priority": 4}], comment_error=server.VikunjaError("no", status=401))
    out = server.next_tasks(project_id=7)
    assert out["total"] == 1 and "could not be read" in out["comments_note"]


def test_progress_written_by_others_is_capped():
    assert _fmt_task({"percent_done": 50})["progress"] == 100
    assert _fmt_task({"percent_done": 0.29})["progress"] == 29


# --- links ------------------------------------------------------------------
def test_every_task_has_a_link_built_from_its_global_id(env):
    env.setenv("VIKUNJA_URL", "https://vk.test/")
    assert _fmt_task({"id": 816, "index": 33, "identifier": "TEST-33"})["url"] == "https://vk.test/tasks/816"


def test_related_tasks_get_a_link_and_an_identifier_when_it_is_known(env):
    def related(other, **parent):
        t = {"id": 1, "index": 31, "identifier": "TEST-31", "project_id": 11, "related_tasks": {"subtask": [other]}}
        return _fmt_task(t | parent)["related_tasks"]["subtask"][0]

    same = related({"id": 312, "index": 32, "identifier": "", "project_id": 11})
    assert (same["identifier"], same["url"]) == ("TEST-32", "https://vk.test/tasks/312")
    assert related({"id": 5, "index": 32, "project_id": 11}, identifier="#31")["identifier"] == "#32"
    assert related({"id": 5, "index": 32, "project_id": 4})["identifier"] == ""  # another project


# --- assignees --------------------------------------------------------------
def test_me_stands_for_the_configured_username(env):
    env.delenv("VIKUNJA_USERNAME", raising=False)
    assert server._usernames(["bob"], server.load_config()) == ["bob"]
    assert server._usernames(None, server.load_config()) is None
    with pytest.raises(server.VikunjaError, match="Ask the user"):
        server._usernames(["me"], server.load_config())
    env.setenv("VIKUNJA_USERNAME", "ana")
    assert server._usernames(["Me", "bob"], server.load_config()) == ["ana", "bob"]


def test_list_users_gives_usernames_and_names_only(env, monkeypatch):
    def handler(req):
        assert req.url.path == "/api/v1/projects/7/projectusers"
        return httpx.Response(200, json=[{"id": 2, "username": "bob", "name": "", "created": "x"}, {"id": 1, "username": "ana", "name": "Ana B"}])

    monkeypatch.setattr(server, "_client", lambda cfg: VikunjaClient("https://vk.test", "tok", transport=httpx.MockTransport(handler)))
    assert server.list_users(7) == [{"username": "ana", "name": "Ana B"}, {"username": "bob", "name": ""}]


def test_schedule_fields_reach_vikunja_through_the_protocol(env, monkeypatch):
    sent = []

    def handler(req):
        if req.method == "POST":
            sent.append(json.loads(req.content))
        return httpx.Response(200, json=_raw(id=42) | (sent[-1] if sent else {}))

    monkeypatch.setattr(server, "_client", lambda cfg: VikunjaClient("https://vk.test", "tok", transport=httpx.MockTransport(handler)))
    # The reminders are in the form that reading gives.
    reminders = [{"reminder": "", "relative_to": "end_date", "relative_period": -60}]
    args = {"task_id": 42, "end_date": "2026-07-01", "reminders": reminders, "repeat_mode": 1, "move_to_project": 8}
    result = _over_mcp(lambda c: c.call_tool("update_task", args))

    assert not result.is_error, result.content
    assert sent[0]["end_date"] == "2026-07-01T00:00:00Z" and sent[0]["start_date"] == ZERO
    assert sent[0]["reminders"] == [{"relative_to": "end_date", "relative_period": -60}]
    assert (sent[0]["repeat_mode"], sent[0]["project_id"]) == (1, 8)
