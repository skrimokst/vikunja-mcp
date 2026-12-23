"""Description conversion between markdown (what the tools speak) and Vikunja's stored HTML.

Agents read a description, edit it and write it back, so whatever reading drops is lost for good on
the next write. Anything the editor can produce should therefore survive ``to_vk_html(from_vk_html(x))``.
Where markdown has no syntax for something (a mention, underline), reading keeps the HTML tag.
"""

from __future__ import annotations

import re
from html import escape as _escape_html

from markdown_it import MarkdownIt
from markdown_it.rules_core import StateCore
from markdown_it.token import Token
from markdownify import MarkdownConverter

_CHECKBOX_RE = re.compile(r"\[([ xX])\](?:\s+|$)")


def _task_lists(state: StateCore) -> None:
    """Turn bullet lists with ``[ ]``/``[x]`` items into the markup of Vikunja's editor.

    The editor and the UI's "2 of 5" counter both key on ``data-checked``. One checkbox makes the
    whole list a checklist, because the editor cannot mix the two kinds of item."""
    out: list[Token] = []
    lists: list[bool] = []  # for each open list: is it a checklist?
    tokens = state.tokens
    for i, token in enumerate(tokens):
        if token.type in ("bullet_list_open", "ordered_list_open"):
            is_task = token.type == "bullet_list_open" and _has_checkbox(tokens, i)
            lists.append(is_task)
            if is_task:
                token.attrSet("data-type", "taskList")
        elif token.type in ("bullet_list_close", "ordered_list_close"):
            lists.pop()
        elif token.type == "list_item_open" and lists[-1]:
            box = _checkbox(tokens, i)
            checked = bool(box) and box[1] != " "
            if box:
                inline = tokens[i + 2]
                inline.content = inline.content[box.end():]
                inline.children[0].content = inline.children[0].content[box.end():]
            if tokens[i + 1].type == "paragraph_open":  # hidden in a tight list; the editor wants it
                tokens[i + 1].hidden = False
                next(t for t in tokens[i:] if t.type == "paragraph_close").hidden = False
            token.attrSet("data-checked", "true" if checked else "false")
            token.attrSet("data-type", "taskItem")
            mark = ' checked="checked"' if checked else ""
            out += [token, _html(f'<label><input type="checkbox"{mark}><span></span></label><div>')]
            continue
        elif token.type == "list_item_close" and lists[-1]:
            out.append(_html("</div>"))
        out.append(token)
    state.tokens = out


def _html(content: str) -> Token:
    return Token("html_block", "", 0, content=content)


def _checkbox(tokens: list[Token], item: int) -> re.Match[str] | None:
    """Match the checkbox that starts the list item opening at ``tokens[item]``, if there is one."""
    if tokens[item + 1].type != "paragraph_open":
        return None
    children = tokens[item + 2].children
    return _CHECKBOX_RE.match(children[0].content) if children and children[0].type == "text" else None


def _has_checkbox(tokens: list[Token], start: int) -> bool:
    level = tokens[start].level
    for i in range(start + 1, len(tokens)):
        if tokens[i].level == level:  # this list's own closing token
            return False
        if tokens[i].type == "list_item_open" and tokens[i].level == level + 1 and _checkbox(tokens, i):
            return True
    return False


_md = MarkdownIt("commonmark").enable(["table", "strikethrough"])
_md.core.ruler.push("vikunja_task_lists", _task_lists)


def to_vk_html(md: str | None) -> str:
    """Markdown -> HTML for Vikunja's WYSIWYG description field (empty stays empty)."""
    return _md.render(md).strip() if md else ""


def _code_language(pre) -> str:
    code = pre.find("code")
    classes = (code.get("class") if code else None) or []
    return next((c.removeprefix("language-") for c in classes if c.startswith("language-")), "")


class _Converter(MarkdownConverter):
    def escape(self, text, parent_tags):
        # Text that merely looks like a tag or an entity would turn into one on the way back.
        text = re.sub(r"&(?=#?\w+;)", "&amp;", text or "")
        text = re.sub(r"<(?=[A-Za-z/!?])", "&lt;", text)
        return super().escape(text, parent_tags)

    def convert_p(self, el, text, parent_tags):
        # A paragraph that merely starts like a list, heading or quote must stay a paragraph.
        text = re.sub(r"(?m)^(\s*)([-+](?=\s)|#{1,6}(?=\s)|>)", r"\1\\\2", text)
        text = re.sub(r"(?m)^(\s*\d{1,9})([.)])(?=\s)", r"\1\\\2", text)
        return super().convert_p(el, text, parent_tags)

    def convert_li(self, el, text, parent_tags):
        checked = el.get("data-checked")
        if checked is None:
            return super().convert_li(el, text, parent_tags)
        box = "[x] " if checked == "true" else "[ ] "
        # "-" here and "*" for plain bullets, so that adjacent lists of each kind don't merge.
        return "-" + super().convert_li(el, box + (text or "").strip(), parent_tags)[1:]

    def _keep_tag(self, el, text, parent_tags):
        attrs = "".join(
            f' {k}="{_escape_html(" ".join(v) if isinstance(v, list) else v)}"' for k, v in el.attrs.items()
        )
        return f"<{el.name}{attrs}>{text}</{el.name}>"

    convert_u = convert_mark = convert_sub = convert_sup = convert_mention_user = _keep_tag

    def convert_img(self, el, text, parent_tags):
        if el.attrs.keys() <= {"src", "alt", "title"}:
            return super().convert_img(el, text, parent_tags)
        return str(el)  # e.g. a resized image: markdown cannot hold the size


def from_vk_html(html: str | None) -> str:
    """HTML (how Vikunja stores a description) -> markdown, for reads (empty stays empty).

    The inverse of ``to_vk_html``. Complex tables (merged cells, lists inside a cell) are the known
    exception: markdown tables cannot hold them."""
    if not html:
        return ""
    return _Converter(heading_style="ATX", bullets="*", code_language_callback=_code_language).convert(html).strip()
