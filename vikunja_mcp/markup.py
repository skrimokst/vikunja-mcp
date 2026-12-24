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


_TAG_RE = re.compile(r"<(/?)([a-z][a-z-]*)(?=[\s/>])")  # lowercase only: Func<U> is not an underline
_PAIRED_TAGS = frozenset({"u", "mark", "sub", "sup", "mention-user"})  # what _Converter keeps as tags


def _literal_tags(state: StateCore) -> None:
    """Make text of every tag that reading doesn't give back, such as ``<SMBs>`` or ``List<string>``.
    Stored as HTML it would be an unknown tag: invisible, and gone on the next read."""
    for token in state.tokens:
        if token.type == "inline":
            _tags_to_text(token.children or [])


def _tags_to_text(tokens: list[Token]) -> None:
    kept: set[int] = set()
    opened: list[tuple[str, int]] = []
    for i, token in enumerate(tokens):
        if token.type == "image":  # its children are the alt text
            _tags_to_text(token.children or [])
        tag = _TAG_RE.match(token.content) if token.type == "html_inline" else None
        if not tag:
            continue
        closing, name = tag.groups()
        if name == "br" or (name == "img" and re.search(r"\ssrc\s*=", token.content)):
            if not closing:
                kept.add(i)
        elif name in _PAIRED_TAGS and not closing:
            opened.append((name, i))
        elif closing and name in (n for n, _ in opened):
            while opened[-1][0] != name:
                opened.pop()  # never closed, so it stays text
            kept |= {opened.pop()[1], i}
    for i, token in enumerate(tokens):
        if token.type == "html_inline" and i not in kept:
            token.type = "text"


# Without html_block, a line that starts with a tag is a paragraph like any other.
_md = MarkdownIt("commonmark").enable(["table", "strikethrough"]).disable("html_block")
_md.core.ruler.push("vikunja_literal_tags", _literal_tags)
_md.core.ruler.push("vikunja_task_lists", _task_lists)


def to_vk_html(md: str | None) -> str:
    """Markdown -> HTML for Vikunja's WYSIWYG description field (empty stays empty).

    Tags are text, except the few that ``from_vk_html`` writes itself."""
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
        if not {"td", "th"} & set(parent_tags):  # typed dashes: a divider, or a heading out of the line above
            text = re.sub(r"(?m)^(\s*)([-=]+)(?=\s*$)", r"\1\\\2", text)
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


class _Locator(HTMLParser):
    """A parser that knows where in the HTML it is, so that one part can be changed without touching
    anything else."""

    def __init__(self, html: str):
        super().__init__()
        self._lines = [0]
        for line in html.split("\n"):
            self._lines.append(self._lines[-1] + len(line) + 1)

    def _offset(self) -> int:
        line, column = self.getpos()
        return self._lines[line - 1] + column


class _Checklist(_Locator):
    """Finds the checklist items in stored HTML, and where their tags are."""

    def __init__(self, html: str):
        super().__init__(html)
        self.items: list[dict] = []
        self._open: list[dict] = []  # the <li>s we are in; plain ones too, so their text stays theirs
        self.text = ""
        self.feed(html)
        self.close()

    def _tag(self) -> tuple[int, str]:
        return self._offset(), self.get_starttag_text() or ""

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


_VOID = frozenset("area base br col embed hr img input link meta source track wbr".split())
_INLINE = frozenset(
    "a abbr b br code del em i img input ins kbd label mark mention-user s small span strong sub sup u".split()
)


class _Blocks(_Locator):
    """Cuts stored HTML into its top-level blocks: ``blocks`` holds the (start, end) of each. Together
    they cover all of it, spacing included."""

    def __init__(self, html: str):
        super().__init__(html)
        self._html = html
        self._open: list[str] = []
        self._cuts = {0, len(html)}
        self.lossy: list[int] = []  # where something starts that markdown cannot hold
        self.feed(html)
        self.close()
        cuts = sorted(self._cuts)
        self.blocks = list(zip(cuts, cuts[1:]))

    def _cut_after_tag(self) -> None:
        self._cuts.add(self._html.index(">", self._offset()) + 1)

    def handle_starttag(self, tag, attrs):
        start = self._offset()
        in_cell = "td" in self._open or "th" in self._open
        merged = tag in ("td", "th") and any(k in ("colspan", "rowspan") and v != "1" for k, v in attrs)
        if merged or (in_cell and tag != "p" and tag not in _INLINE):
            self.lossy.append(start)
        if not self._open and tag not in _INLINE:
            self._cuts.add(start)
            if tag in _VOID:
                self._cuts.add(start + len(self.get_starttag_text() or ""))
        if tag not in _VOID:
            self._open.append(tag)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)  # as browsers do: "/>" closes nothing

    def handle_endtag(self, tag):
        if tag not in self._open:
            return
        while self._open.pop() != tag:
            pass
        if not self._open and tag not in _INLINE:
            self._cut_after_tag()


def _find_once(text: str, wanted: str, name: str, start: int = 0) -> tuple[int, int]:
    """Where ``wanted`` is in ``text`` from ``start`` on. ValueError unless it is there exactly once."""
    if not wanted.strip():
        raise ValueError(f"{name} is empty")
    at = text.find(wanted, start)
    if at < 0:
        raise ValueError(f"{name} is not in {'that part of ' if start else ''}the description. Copy it exactly as get_task shows it now, markdown included")
    if text.find(wanted, at + 1) >= 0:
        raise ValueError(f"{name} is there more than once. Include more of the text around it")
    return at, at + len(wanted)


def _find_marker(text: str, marker: str, name: str, start: int = 0) -> tuple[int, int]:
    """As ``_find_once``, but a whole line wins over a part of one: "---" is in every table too. A row of
    dashes stands for a divider of any length, since reading shows them all as "---"."""
    line = marker.strip()
    pattern = r"\\?-{3,}" if re.fullmatch(r"\\?-{3,}", line) else re.escape(line)
    found = [m for m in re.finditer(rf"(?m)^{pattern}$", text) if m.start() >= start] if line else []
    if len(found) > 1:
        raise ValueError(f"{name} is there more than once. Include the line next to it")
    return found[0].span() if found else _find_once(text, marker, name, start)


def _find_passage(text: str, old: str | None, after: str | None, before: str | None) -> tuple[int, int]:
    if old is None and after is None and before is None:
        raise ValueError("say what to replace: old_text, after or before")
    start, end = 0, len(text)
    if after is not None:
        start = _find_marker(text, after, "after")[1]
    if before is not None:
        end = _find_marker(text, before, "before", start)[0]
    if old is not None:
        return _find_once(text[:end], old, "old_text", start)
    between = text[start:end]
    if not between.strip():
        raise ValueError("there is no text there to replace. To insert, pass the marker as old_text and repeat it in new_text")
    # The spacing around the passage stays, so that it doesn't run into the markers.
    return start + len(between) - len(between.lstrip()), start + len(between.rstrip())


def replace_text(
    html: str | None, new: str, old: str | None = None, *, after: str | None = None, before: str | None = None
) -> str:
    """Replace one passage of a description, given as the markdown that ``from_vk_html`` shows.

    The passage is ``old``, or everything between the markers ``after`` and ``before``, which stay. One
    marker alone reaches to the end or from the start. With both ``old`` and a marker, ``old`` only has
    to be unique in the part that the markers leave.

    Only the top-level blocks (paragraph, list, table, ...) the passage touches are converted; all
    others keep their stored HTML to the character. Raises ValueError when a text is not found exactly
    once, or when a touched block holds something that converting would lose."""
    html = html or ""
    parsed = _Blocks(html)
    text = ""
    shown: list[tuple[int, int, int, int]] = []  # a block's place in the text, and in the HTML
    for start, end in parsed.blocks:
        md = from_vk_html(html[start:end])
        if md:
            text += "\n\n" if text else ""
            shown.append((len(text), len(text) + len(md), start, end))
            text += md
    at, stop = _find_passage(text, old, after, before)
    # A passage that includes the blank line next to a block touches that block too: it may join them.
    touched = [b for b in shown if at <= b[1] and stop >= b[0]]
    text_start, text_end = touched[0][0], touched[-1][1]
    start, end = touched[0][2], touched[-1][3]
    if any(start <= x < end for x in parsed.lossy):
        raise ValueError(
            "that part is in a table with merged cells, or with a list or other block in a cell, which would "
            "be lost. The user can edit it in Vikunja"
        )
    edited = text[text_start:at] + new + text[stop:text_end]
    return html[:start] + to_vk_html(edited) + html[end:]
