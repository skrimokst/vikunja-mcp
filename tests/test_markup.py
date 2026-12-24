"""Descriptions must survive an agent's read -> edit -> write: what a read drops, the write deletes."""

from __future__ import annotations

import re

import pytest

from vikunja_mcp.markup import from_vk_html, replace_text, set_checkbox, to_vk_html


def task_item(text: str, checked: bool, rest: str = "") -> str:
    """One checklist item the way Vikunja's editor stores it."""
    mark = ' checked="checked"' if checked else ""
    return (
        f'<li data-checked="{str(checked).lower()}" data-type="taskItem"><label><input type="checkbox"{mark}>'
        f"<span></span></label><div><p>{text}</p>{rest}</div></li>"
    )


def task_list(*items: str) -> str:
    return f'<ul data-type="taskList">{"".join(items)}</ul>'


def flat(html: str) -> str:
    return re.sub(r">\s+<", "><", html)


def test_checklist_state_is_visible_and_uses_the_editors_markup():
    html = task_list(task_item("done one", True), task_item("open one", False))

    assert from_vk_html(html) == "- [x] done one\n- [ ] open one"
    assert flat(to_vk_html("- [x] done one\n- [ ] open one")) == html


@pytest.mark.parametrize(
    "html",
    [
        task_list(task_item("a", True, task_list(task_item("nested", False))), task_item("b", False)),
        task_list(task_item("a <strong>bold</strong> b", True)),
        task_list(task_item("a", False)) + "<ul><li>plain</li></ul>",
        "<ul><li><p>a</p><ul><li>b</li><li>c</li></ul></li></ul>",
        "<ol><li><p>a</p><ul><li>b</li></ul></li></ol>",
        "<p>use &lt;script&gt; and a &lt; b &amp;amp; c</p>",
        "<p>- not a list</p><p>1. nor this</p><p># nor a heading</p><p>&gt; nor a quote</p>",
        "<p>a_b_c *x* [x] y</p>",
        '<pre><code class="language-py">x = 1\n  y &lt; 2\n</code></pre>',
        "<p><s>gone</s> <u>under</u> <mark>hi</mark> H<sub>2</sub>O</p>",
        '<p>ask <mention-user class="mention" data-id="bob" data-label="Bob &amp; Co"></mention-user> now</p>',
        '<p><img src="https://vk.test/1" alt="x"> <img src="https://vk.test/2" width="300"></p>',
        "<blockquote><p>q</p></blockquote>",
        "<p>typed</p><p>------------</p><p>a<br>\n---</p>",
        "<table><thead><tr><th>A</th></tr></thead><tbody><tr><td>1</td></tr></tbody></table>",
    ],
)
def test_editor_content_survives_read_then_write(html):
    def norm(h: str) -> str:
        return re.sub(r"\s*/>", ">", flat(h)).replace("\n</code>", "</code>")

    assert norm(to_vk_html(from_vk_html(html))) == norm(html)


@pytest.mark.parametrize("md", [
    "tools for <SMBs>.",
    "<Company name>",
    "<Company name>\n- item",
    "Task<List<string>> x",
    "Func<U> and </U>",
    "a <u> alone, </mark> too",
    "<script>alert(1)</script>",
    "<!-- note --> after",
    "<!-- note -->",
    "<div>\ntext\n</div>",
    "<b>x</b> <img>",
    "- [ ] use List<string>",
    "|A|\n|-|\n|List<string>|",
    "## About <Company>",
])
def test_text_in_angle_brackets_is_never_lost(md):
    html = to_vk_html(md)
    for tag in re.findall(r"<[^<>]+>", md):
        assert tag.replace("<", "&lt;").replace(">", "&gt;") in html
    assert to_vk_html(from_vk_html(html)) == html


def test_a_line_that_starts_with_a_tag_does_not_stop_the_markdown():
    assert to_vk_html("<Company name>\n- **item**").endswith("<li><strong>item</strong></li>\n</ul>")


@pytest.mark.parametrize("md, html", [
    ("<https://a.test/x>", '<p><a href="https://a.test/x">https://a.test/x</a></p>'),
    ("`List<string>`", "<p><code>List&lt;string&gt;</code></p>"),
    ("<u>a **b**</u> x<sup>2</sup>", "<p><u>a <strong>b</strong></u> x<sup>2</sup></p>"),
    ("<u>a <mark>b</u>", "<p><u>a &lt;mark&gt;b</u></p>"),
    ("a<br>b", "<p>a<br>b</p>"),
    ("![<SMBs>](https://a.test/i)", '<p><img src="https://a.test/i" alt="&lt;SMBs&gt;" /></p>'),
    ('<img src="https://a.test/i" width="300">', '<p><img src="https://a.test/i" width="300"></p>'),
])
def test_links_code_and_kept_tags_still_work(md, html):
    assert to_vk_html(md) == html


def test_items_and_passages_with_angle_brackets_can_be_found():
    html = to_vk_html("- [ ] use List<string>\n- [ ] use List<int>")
    assert set_checkbox(html, "use List<string>", True)[1] == 1
    assert "Set&lt;int&gt;" in replace_text(html, "Set<int>", "List&lt;int>")


def test_plain_item_added_to_a_checklist_becomes_an_open_item():
    assert to_vk_html("- [x] a\n- b").count("data-checked=") == 2


def test_everyday_markdown_lists():
    """Two-space nesting, and a list right after a paragraph: both common in what agents write."""
    assert to_vk_html("- a\n  - b").count("<ul>") == 2
    assert "<li>a</li>" in to_vk_html("intro\n- a")
    assert "data-checked" not in to_vk_html("- [x](https://a.test) link\n\n1. [x] ordered")


def test_empty_checkbox_item():
    assert 'data-checked="false"' in to_vk_html("- [ ]")


# --- ticking one item -------------------------------------------------------
STORED = (
    '<p>Do it:</p><ul data-type="taskList"><li data-checked="false" data-task-id="a" data-type="taskItem"><label>'
    '<input type="checkbox"><span></span></label><div><p>write <strong>docs</strong> &amp; tests</p>\n'
    '<ul data-type="taskList"><li data-checked="true" data-type="taskItem"><label><input type="checkbox" '
    'checked="checked"><span></span></label><div><p>run tests</p></div></li></ul></div></li></ul>'
    '<ul><li><p>write docs too</p></li></ul><table><tr><td colspan="2"><p>kept</p></td></tr></table>'
)


def test_ticking_changes_only_that_checkbox():
    html, done, total = set_checkbox(STORED, "write **docs** & tests", True)
    assert (done, total) == (2, 2)
    assert html == STORED.replace('data-checked="false" data-task-id="a"', 'data-checked="true" data-task-id="a"').replace(
        '<input type="checkbox"><span>', '<input type="checkbox" checked="checked"><span>', 1)
    assert set_checkbox(html, "- [x] Write docs & tests", False) == (STORED, 1, 2)  # and back again


def test_ticking_a_nested_item_by_part_of_its_text():
    html, done, total = set_checkbox(STORED, "run", False)
    assert (done, total) == (0, 2) and "checked=\"checked\"" not in html


@pytest.mark.parametrize("html, item, message", [
    (STORED, "tests", "2 checklist items match"),
    (STORED, "deploy", "no checklist items match .* The items are: write docs & tests; run tests"),
    (STORED, "", "2 checklist items match|no checklist items match"),
    ("<p>none</p>", "x", "no checklist"),
])
def test_unclear_item_is_an_error(html, item, message):
    with pytest.raises(ValueError, match=message):
        set_checkbox(html, item, True)


def test_ticking_works_on_what_we_store_ourselves():
    html, *_ = set_checkbox(to_vk_html("- [ ] one\n- [ ] use `a < b`"), "use `a < b`", True)
    assert from_vk_html(html) == "- [ ] one\n- [x] use `a < b`"


# --- replacing one part -----------------------------------------------------
MERGED = '<table><tbody><tr><td colspan="2"><p>merged</p></td></tr></tbody></table>'
LIST_IN_CELL = '<table><tbody><tr><td colspan="1"><ul><li><p>in cell</p></li></ul></td></tr></tbody></table>'


def test_replacing_converts_only_the_block_it_touches():
    before, after = '<p style="x">one  &amp; two</p>\n<p></p>' + MERGED, "<hr/>" + LIST_IN_CELL + STORED
    html = before + "<p>the <strong>old</strong> way</p>" + after
    assert replace_text(html, "*new* way", "**old** way") == before + "<p>the <em>new</em> way</p>" + after


@pytest.mark.parametrize("old, new, expected", [
    ("two", "2", "<p>one</p><p>2</p><p>three</p>"),
    ("one\n\ntwo", "both", "<p>both</p><p>three</p>"),
    ("one\n\n", "", "<p>two</p><p>three</p>"),
    ("\n\nthree", "", "<p>one</p><p>two</p>"),
    ("two", "", "<p>one</p><p>three</p>"),
    ("two", "two\n\n- [ ] do", None),
    ("one\n\ntwo\n\nthree", "", ""),
])
def test_replacing_across_blocks(old, new, expected):
    html = replace_text("<p>one</p><p>two</p><p>three</p>", new, old)
    if expected is None:
        assert from_vk_html(html) == "one\n\ntwo\n\n- [ ] do\n\nthree"
    else:
        assert flat(html) == expected


def test_inserting_a_checklist_item_keeps_the_ticks():
    html = replace_text(to_vk_html("intro\n\n- [x] a\n- [ ] b"), "- [x] a\n- [ ] new", "- [x] a")
    assert from_vk_html(html) == "intro\n\n- [x] a\n- [ ] new\n- [ ] b"


@pytest.mark.parametrize("html, old, message", [
    ("<p>a</p>", "b", "not in the description"),
    ("", "b", "not in the description"),
    ("<p>a b a</p>", "a", "more than once"),
    ("<p>a</p>", " \n", "empty"),
    (MERGED, "merged", "merged cells"),
    (LIST_IN_CELL, "in cell", "list or other block in a cell"),
])
def test_unclear_or_lossy_replacement_is_an_error(html, old, message):
    with pytest.raises(ValueError, match=message):
        replace_text(html, "x", old)


TABLE = to_vk_html("|A|\n|-|\n|1|")


@pytest.mark.parametrize("divider", ["<hr>", "<p>------------</p>"])
@pytest.mark.parametrize("marker", ["---", "------------"])
def test_replacing_before_or_after_a_divider(divider, marker):
    html = "<p>a</p><p>b</p>" + divider + TABLE  # the table shows "---" too
    assert replace_text(html, "new", before=marker) == "<p>new</p>" + divider + TABLE
    assert replace_text(html, "new", after=marker) == "<p>a</p><p>b</p>" + divider + "<p>new</p>"
    assert replace_text(html, "", before=marker) == divider + TABLE


def test_a_divider_typed_in_the_same_paragraph_stays():
    assert flat(replace_text("<p>old<br>------</p>", "new", before="------")).replace("\n", "") == "<p>new<br />------</p>"


def test_replacing_between_markers():
    html = "<h2>A</h2><p>x</p><h2>B</h2><p>Status: x</p>"
    assert replace_text(html, "y", after="## A", before="## B") == html.replace("<p>x</p>", "<p>y</p>")
    assert replace_text(html, "y", after="Status:") == html.replace("Status: x", "Status: y")
    assert replace_text(html, "y", "x", before="## B") == html.replace("<p>x</p>", "<p>y</p>")
    assert replace_text(html, "y", "x", after="## B") == html.replace("Status: x", "Status: y")


@pytest.mark.parametrize("where, message", [
    ({}, "say what to replace"),
    ({"before": ""}, "before is empty"),
    ({"before": "---"}, "before is there more than once"),
    ({"after": "nope"}, "after is not in the description"),
    ({"after": "b", "before": "a"}, "before is not in that part"),
    ({"before": "a"}, "no text there"),
    ({"old": "b", "before": "a"}, "old_text is not in"),
])
def test_unclear_markers_are_an_error(where, message):
    with pytest.raises(ValueError, match=message):
        replace_text("<p>a</p><hr><p>b</p><hr><p>c</p>", "x", **where)


def test_blocks_join_to_what_get_task_shows():
    """Any text copied from get_task must be found, also when it spans blocks of different kinds."""
    blocks = [to_vk_html(md) for md in (
        "- [ ] a\n- [x] b", "* p\n* q", "1. x\n2. y", "para", "## H", "```py\nx = 1\n\n\ny\n```", "|A|\n|-|\n|1|", "> q")]
    for a in [*blocks, "<hr>", "<p>x<br>y</p>"]:
        for b in blocks:
            assert replace_text(a + b, "z", from_vk_html(a + b)) == "<p>z</p>"
