"""Descriptions must survive an agent's read -> edit -> write: what a read drops, the write deletes."""

from __future__ import annotations

import re

import pytest

from vikunja_mcp.markup import from_vk_html, set_checkbox, to_vk_html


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
        "<table><thead><tr><th>A</th></tr></thead><tbody><tr><td>1</td></tr></tbody></table>",
    ],
)
def test_editor_content_survives_read_then_write(html):
    def norm(h: str) -> str:
        return re.sub(r"\s*/>", ">", flat(h)).replace("\n</code>", "</code>")

    assert norm(to_vk_html(from_vk_html(html))) == norm(html)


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
