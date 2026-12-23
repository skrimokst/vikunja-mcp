"""Description conversion between markdown (what the tools speak) and Vikunja's stored HTML.

Agents read a description, edit it and write it back, so whatever reading drops is lost for good on
the next write. Anything the editor can produce should therefore survive ``to_vk_html(from_vk_html(x))``.
Where markdown has no syntax for something (a mention, underline), reading keeps the HTML tag.
"""

from __future__ import annotations

import re
from html import escape as _escape_html
from html.parser import HTMLParser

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


class _Checklist(HTMLParser):
    """Finds the checklist items in stored HTML, and where their tags are, so that one can be changed
    without touching anything else."""

    def __init__(self, html: str):
        super().__init__()
        self._lines = [0]
        for line in html.split("\n"):
            self._lines.append(self._lines[-1] + len(line) + 1)
        self.items: list[dict] = []
        self._open: list[dict] = []  # the <li>s we are in; plain ones too, so their text stays theirs
        self.text = ""
        self.feed(html)
        self.close()

    def _tag(self) -> tuple[int, str]:
        line, column = self.getpos()
        return self._lines[line - 1] + column, self.get_starttag_text() or ""

    def handle_starttag(self, tag, attrs):
        if tag == "li":
            checked = dict(attrs).get("data-checked")
            item = {"text": "", "checked": checked == "true", "tags": [self._tag()]}
            self._open.append(item)
            if checked is not None:
                self.items.append(item)
        elif tag == "input" and self._open and dict(attrs).get("type") == "checkbox":
            self._open[-1]["tags"].append(self._tag())

    def handle_endtag(self, tag):
        if tag == "li" and self._open:
            self._open.pop()

    def handle_data(self, data):
        self.text += data
        if self._open:
            self._open[-1]["text"] += data


def _same(text: str) -> str:
    """What has to match when an item is looked up: the text, but not its spacing or case."""
    return "".join(text.split()).casefold()


def set_checkbox(html: str | None, item: str, checked: bool) -> tuple[str, int, int]:
    """Tick or untick one checklist item in stored HTML and leave every other character as it is.

    ``item`` is its markdown text, or a part that only one item has. Returns the new HTML, the number
    of ticked boxes and the number of boxes. Raises ValueError when it is not clear which one is meant."""
    html = html or ""
    items = _Checklist(html).items
    if not items:
        raise ValueError("the description has no checklist")
    wanted = _same(_Checklist(to_vk_html(re.sub(r"^\s*[-*+]\s+(\[[ xX]\]\s*)?", "", item))).text)
    found = [x for x in items if _same(x["text"]) == wanted]
    if not found and wanted:
        found = [x for x in items if wanted in _same(x["text"])]
    if len(found) != 1:
        names = "; ".join(" ".join(x["text"].split()) for x in items)
        raise ValueError(f"{len(found) or 'no'} checklist items match {item!r}. The items are: {names}")
    target = found[0]
    for start, tag in sorted(target["tags"], reverse=True):  # from the end, so offsets stay right
        if tag.lower().startswith("<li"):
            new = re.sub(r"""data-checked=("[^"]*"|'[^']*'|[^\s>]+)""", f'data-checked="{str(checked).lower()}"', tag)
        else:
            new = re.sub(r"""\s+checked(=("[^"]*"|'[^']*'|[^\s>]+))?(?=[\s/>])""", "", tag)
            if checked:
                new = re.sub(r"\s*/?>$", ' checked="checked">', new)
        html = html[:start] + new + html[start + len(tag):]
    target["checked"] = checked
    return html, sum(x["checked"] for x in items), len(items)
