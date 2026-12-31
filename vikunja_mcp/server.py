"""MCPServer stdio server exposing Vikunja task tools and skills. Write-only — no delete tool by design.

Config comes from the environment (see ``config.py``); the API token is read from the process
env only. TLS verification uses the machine's OS trust store (``truststore``), so an internal CA
that is already installed on the machine just works — the server manages no cert material.
"""

from __future__ import annotations

import sys
from datetime import date, datetime, time, timezone
from importlib.metadata import version
from pathlib import Path
from typing import Literal

import truststore
from mcp.extensions.skills.server import Skills
from mcp.server.mcpserver import MCPServer
from mcp_types import ToolAnnotations
from typing_extensions import TypedDict

from .client import VikunjaClient, VikunjaError
from .config import TOKEN_SETUP_HELP, Config, config_issues, load_config
from .markup import from_vk_html

INSTRUCTIONS = """Manage tasks in a Vikunja instance: list, get, add, update, complete, reopen, comment,
relate. Write-only — there is NO delete tool, by design. Configuration comes from the environment
(VIKUNJA_URL, VIKUNJA_API_TOKEN, and OPTIONALLY a default project via VIKUNJA_PROJECT_ID or
VIKUNJA_PROJECT). If a tool reports the token is missing, the operator must supply it, then relaunch.
In Claude Desktop it goes in this extension's settings. In Claude Code it goes in the shell they
launch Claude from, never in config: relay the prompt-for-it command in that error verbatim — never
tell them to type the token inline, which would leak it to shell history.

Call these tools only when the user asks for something that needs them: managing work ("what's next",
"list open tasks", "add a task") or setting Vikunja up. Never on your own initiative, such as at the
start of a session. Before the first use in a session, run check_connection once.

Mark a task done only when the user says so, or when the project's instructions say when to. If
neither is clear, ask the user to decide for this task or to give a rule for the project.

While you work on a Vikunja task that the user gave you, keep it up to date without asking: tick
checklist items with check_item, set the progress with update_task, and report results, blockers and significant changes with add_comment.

A default project is often deliberately NOT set, because one machine works across several projects.
So next_tasks, list_tasks and add_task take a project_id, which overrides any default. If a tool says it needs a
project, ASK the user which Vikunja project to use (prefer the numeric project id) and pass it as
project_id — do not guess, and do not carry a project id over from an earlier, unrelated request.
check_connection takes an OPTIONAL project_id: call it with no project to list the projects the token
can see (a good way to discover which id to pass), or with one to verify a task read against it.
list_users takes a project_id in the same way.
Every other tool takes a task_id and no project: a task id is global, and identifies the task on
its own.

ALWAYS name a task to the user by its `identifier` (the per-project ref the Vikunja UI shows, e.g.
"PROJ-12"), as a link to its `url`: [PROJ-12](https://…/tasks/345). Add the title when it helps, but never
give the title alone. Take the `url` from the tool result; do not build it, because the number in it is
the global `id`, not the one in the identifier. That `id` is a tool handle: pass it as task_id, but keep
it out of your prose. If identifier is empty, link the title instead.

Descriptions and comments are markdown in BOTH directions. You write markdown (add_task/update_task convert it to
the HTML Vikunja stores) and you read markdown (get_task converts the stored HTML back). So do NOT
hand-write HTML tags into them. To change part of a description, use edit_description, not a rewrite
with update_task. Checklists are "- [ ] open" and "- [x] done" both ways. A
few things markdown cannot express (a user mention, underline, a resized image) read as HTML tags:
keep those exactly as they are when you rewrite a description, or they are lost. Tables with merged
cells or lists inside a cell do not survive a rewrite: edit_description and description_append leave
them alone."""

mcp = MCPServer(
    "vikunja",
    instructions=INSTRUCTIONS,
    version=version("vikunja-mcp"),
    # Every skills/<name>/SKILL.md is served; clients without skills support just ignore them.
    extensions=[Skills(Path(__file__).parent / "skills")],
)


# Hints clients can use to decide what needs the user's approval. update_task counts as destructive
# because it replaces titles and descriptions, and Vikunja keeps no old copy.
READ = ToolAnnotations(read_only_hint=True)
CHANGE = ToolAnnotations(read_only_hint=False, destructive_hint=False)
OVERWRITE = ToolAnnotations(read_only_hint=False, destructive_hint=True)


class Reminder(TypedDict, total=False):
    """Either `reminder` (a time), or `relative_to` with `relative_period` (seconds, negative = before)."""

    reminder: str
    relative_to: Literal["", "due_date", "start_date", "end_date"]
    relative_period: int


def _client(cfg: Config) -> VikunjaClient:
    return VikunjaClient(cfg.base_url, cfg.token)


def _require_ready(cfg: Config) -> None:
    issues = config_issues(cfg)
    if issues:
        raise VikunjaError("not configured: " + " ".join(issues))


def _resolve_project(c: VikunjaClient, project_id: int | None, cfg: Config) -> int:
    """Resolve the project to act on. When neither an explicit project_id nor a configured
    default exists, raise a message that directs Claude to ASK the user rather than guess —
    the client surfaces the tool error, and Claude acts on it."""
    target = project_id if project_id else cfg.default_project
    if not target:
        raise VikunjaError(
            "No Vikunja project was given and none is configured (VIKUNJA_PROJECT_ID / "
            "VIKUNJA_PROJECT are unset). Ask the user which project to use — prefer the numeric "
            "project id — then call this tool again with project_id set. Do not guess a project."
        )
    return c.resolve_project_id(target)


def _usernames(names: list[str] | None, cfg: Config) -> list[str] | None:
    """Put the user's own username in place of "me"."""
    if not any(n.strip().lower() == "me" for n in names or []):
        return names
    if not cfg.username:
        raise VikunjaError(
            "\"me\" needs the user's Vikunja username, which is not configured. Ask the user for it and pass "
            "it instead. To be asked only once, they can set VIKUNJA_USERNAME (in Claude Desktop: this "
            "extension's settings)."
        )
    return [cfg.username if n.strip().lower() == "me" else n for n in names]


def _schedule(start_date, end_date, reminders, repeat_after, repeat_mode) -> dict:
    """The schedule fields that were passed; the client tells "not passed" from "clear it"."""
    given = {"start_date": start_date, "end_date": end_date, "reminders": reminders,
             "repeat_after": repeat_after, "repeat_mode": repeat_mode}
    return {k: v for k, v in given.items() if v is not None}


def _fmt_date(value: object, *, date_only: bool = False) -> str:
    """Vikunja spells "unset" as the zero time ``0001-01-01T00:00:00Z``. Return "" for that, so
    nothing downstream renders a year-1 timestamp as a real date. Otherwise pass the RFC3339
    string through, or trim it to ``yyyy-MM-dd`` for the fields we keep date-only."""
    s = str(value or "")
    if not s or s.startswith("0001"):
        return ""
    return s[:10] if date_only else s


def _drop_empty(task: dict) -> dict:
    """Leave out unset fields. In a list they are most of the text, and they say nothing."""
    return {k: v for k, v in task.items() if v not in ("", 0, None, False, [], {})}


def _progress(t: dict) -> int:
    """Percent done. Vikunja stores a fraction, but accepts anything, so cap what others wrote."""
    return min(100, round((t.get("percent_done") or 0) * 100))


def _task_url(task_id: object) -> str:
    """The task's page in the Vikunja UI, for the user to click."""
    return f"{load_config().base_url}/tasks/{task_id}"


def _related_identifier(rt: dict, parent: dict) -> str:
    """Vikunja leaves ``identifier`` empty on nested tasks. In the same project it is the parent's
    with another number; for another project the prefix is unknown, so leave it empty."""
    if rt.get("identifier"):
        return rt["identifier"]
    own, index = parent.get("identifier") or "", str(parent.get("index") or "")
    if rt.get("index") and index and own.endswith(index) and rt.get("project_id") == parent.get("project_id"):
        return own[: -len(index)] + str(rt["index"])
    return ""


def _fmt_related(parent: dict) -> dict:
    """Trim ``related_tasks`` to references.

    Vikunja nests a WHOLE task under each relation kind — description included, and its own
    ``related_tasks`` besides. Passing that through would put a task's full body (and, here,
    megabyte descriptions) inside every other task that links to it. Keep only enough to name
    the task, link to it and fetch it with get_task."""
    out: dict[str, list[dict]] = {}
    for kind, tasks in (parent.get("related_tasks") or {}).items():
        refs = [
            {
                "id": rt.get("id"),
                "identifier": _related_identifier(rt, parent),
                "url": _task_url(rt.get("id")),
                "title": rt.get("title"),
                "done": bool(rt.get("done")),
            }
            for rt in (tasks or [])
        ]
        if refs:  # drop empty kinds; Vikunja sends {} when there are no relations at all
            out[str(kind)] = refs
    return out


def _fmt_task(t: dict) -> dict:
    """Trim a raw Vikunja task to the fields worth returning.

    ``id`` is global and is what every tool's ``task_id`` takes. ``index``/``identifier`` are the
    per-project number the UI shows (e.g. 12 / "PROJ-12") — display only; they are NOT interchangeable
    with ``id`` and passing one as ``task_id`` silently addresses a different task.

    Everything here is already in the payload Vikunja sends, so none of it costs an extra request.
    The raw task's remaining fields are deliberately dropped: bucket_id/position/
    cover_image_attachment_id/reactions are kanban and UI state with nothing in them for a caller."""
    return {
        "id": t.get("id"),
        "index": t.get("index"),
        "identifier": t.get("identifier"),
        "url": _task_url(t.get("id")),
        "project_id": t.get("project_id"),
        "title": t.get("title"),
        "done": bool(t.get("done")),
        "done_at": _fmt_date(t.get("done_at")),
        "priority": t.get("priority") or 0,
        "progress": _progress(t),
        "due": _fmt_date(t.get("due_date"), date_only=True),
        "start_date": _fmt_date(t.get("start_date")),
        "end_date": _fmt_date(t.get("end_date")),
        "labels": [lbl.get("title") for lbl in (t.get("labels") or [])],
        # Usernames, not ids: the tools take usernames, so an id would only be noise. username is always set; name is often "".
        "assignees": [a.get("username") or a.get("name") or "" for a in (t.get("assignees") or [])],
        "related_tasks": _fmt_related(t),
        # A reminder is EITHER absolute (reminder set, relative_to "") or relative to another date
        # field (relative_to + relative_period seconds, and reminder left at the zero time until
        # Vikunja resolves it). Keep all three or the difference is invisible.
        "reminders": [
            {
                "reminder": _fmt_date(r.get("reminder")),
                "relative_to": r.get("relative_to") or "",
                "relative_period": r.get("relative_period") or 0,
            }
            for r in (t.get("reminders") or [])
        ],
        "repeat_after": t.get("repeat_after") or 0,
        "repeat_mode": t.get("repeat_mode") or 0,
        "created": _fmt_date(t.get("created")),
        "updated": _fmt_date(t.get("updated")),
    }


@mcp.tool(annotations=READ)
def check_connection(project_id: int | None = None) -> dict:
    """Verify the server can reach Vikunja with the configured URL + token.

    project_id (which overrides any configured default) picks HOW the token is proven:
      - WITH a project — task READ against it, using only project-scoped permissions. Prefer this;
        it verifies exactly the scope list_tasks/add_task need.
      - WITHOUT a project — lists the projects the token can see (GET /projects). This proves the
        token AND returns the projects to choose from, so this is what to run when the user has not
        named a project yet. It needs the 'read all projects' scope; a token scoped to specific
        projects gets a 403 here, reported as 'pass a project_id instead' — not a failure of setup.

    Returns {ready: true, url, project|projects, ...} on success, else {ready: false, issues: [...]}
    with the specific fix (token/URL/scope). Run this first if anything seems off."""
    cfg = load_config()
    issues = config_issues(cfg)
    if issues:
        return {"ready": False, "issues": issues}
    target = project_id if project_id else cfg.default_project
    try:
        with _client(cfg) as c:
            if target:
                info = c.probe(target)
                return {
                    "ready": True,
                    "url": cfg.base_url,
                    "project": info["project_id"],
                    "note": "task READ verified; WRITE scope (add/update/complete) is only exercised on an actual write.",
                }
            projects = c.list_projects()
            return {
                "ready": True,
                "url": cfg.base_url,
                "projects": projects,
                "note": "token verified by listing projects; no default is configured, so pass one of "
                "these ids as project_id to list_tasks/add_task.",
            }
    except VikunjaError as e:
        hint = ""
        if e.status == 401:
            hint = " (token invalid or expired — replace it, then relaunch: in Claude Desktop in this extension's settings, in Claude Code via VIKUNJA_API_TOKEN in the launching shell)"
        elif e.status == 403 and target:
            hint = " (token lacks scope for this route; with a project id you do NOT need 'read all projects')"
        elif e.status == 403:
            hint = " (token cannot 'read all projects' — pass a project_id to verify against one project instead)"
        return {"ready": False, "issues": [str(e) + hint]}


@mcp.tool(annotations=READ)
def list_tasks(
    project_id: int | None = None,
    include_done: bool = False,
    search: str | None = None,
    labels: list[str] | None = None,
    min_priority: int | None = None,
    due_before: str | None = None,
    assignee: str | None = None,
    limit: int | None = None,
) -> list[dict]:
    """List tasks in a Vikunja project (open only unless include_done=true). For an open question such
    as "what's next", use next_tasks.

    Narrow the list with any of these; a task must meet all of them:
      - search: text in the title or description, ignoring case. It matches the exact phrase, so
        prefer one distinctive word. "#12" finds the task with UI number 12 (e.g. PROJ-12); check
        the `identifier` of what comes back.
      - labels: label names, ignoring case. The task must have every one.
      - min_priority: 1..5, that priority or higher.
      - due_before: `yyyy-MM-dd`, due earlier than that day; today's date gives overdue tasks.
        Tasks without a due date are left out.
      - assignee: a username, or "me" for the user. An unknown name finds nothing; see list_users.

    limit returns only the first so many after sorting. The result does not say that it was cut, so
    ask for more than you will show: getting them means that there are more.

    Uses VIKUNJA_PROJECT_ID/VIKUNJA_PROJECT when project_id is omitted. Sorted open-first,
    then priority (high first), then id. Returns the same fields as get_task EXCEPT
    `description`, and leaves out any field that is unset, 0 or false (no `done` means open) — list a project to find tasks, then get_task the one you want to read."""
    if limit is not None and limit < 1:
        raise VikunjaError("limit must be 1 or more")
    cfg = load_config()
    _require_ready(cfg)
    who = _usernames([assignee.strip()], cfg)[0] if assignee and assignee.strip() else None
    with _client(cfg) as c:
        pid = _resolve_project(c, project_id, cfg)
        tasks = c.get_project_tasks(
            pid,
            include_done=include_done,
            search=search,
            labels=labels,
            min_priority=min_priority,
            due_before=due_before,
            assignee=who,
        )
    if not include_done:
        tasks = [t for t in tasks if not t.get("done")]
    tasks.sort(key=lambda t: (bool(t.get("done")), -(t.get("priority") or 0), t.get("id") or 0))
    return [_drop_empty(_fmt_task(t)) for t in tasks[:limit]]


NEXT_LIMIT = 7
COMMENT_CHARS = 500


def _next_reasons(t: dict, today: date) -> list[str]:
    reasons = []
    if _progress(t):
        reasons.append("in progress" if _progress(t) < 100 else "ready to complete")
    due = _fmt_date(t.get("due_date"))
    if due and datetime.fromisoformat(due) < datetime.combine(today, time(), timezone.utc):
        reasons.append("overdue")
    if (t.get("priority") or 0) >= 4:
        reasons.append("urgent")
    return reasons


def _next_rank(t: dict, today: date) -> tuple:
    reasons = _next_reasons(t, today)
    order = [r not in reasons for r in ("in progress", "ready to complete", "overdue", "urgent")]
    return (*order, -(t.get("priority") or 0), _fmt_date(t.get("due_date")) or "9999", t.get("id") or 0)


def _short_comment(x: dict) -> dict:
    out = _fmt_comment(x)
    if len(out["comment"]) > COMMENT_CHARS:
        out["comment"] = out["comment"][:COMMENT_CHARS] + " [cut; see list_comments]"
    return out


@mcp.tool(annotations=READ)
def next_tasks(project_id: int | None = None, username: str | None = None) -> dict:
    """What to work on next in a project. Start here when the user asks for tasks without being more
    specific ("what's next", "list open tasks").

    Finds open tasks that are in progress, ready to complete (progress 100 but not marked done), overdue,
    or urgent (priority 4 or 5), in that order. If there are none, it finds the open tasks assigned to the user:
    `username`, or VIKUNJA_USERNAME from the configuration. If neither is known, `note` says so.

    Returns {total, tasks, note?}. `tasks` holds the first 7, without empty fields, each with `reasons`
    and `recent_comments`: its latest 2 comments, newest first. Show at most 5, and if `total` is
    higher than what you show, say that there are more."""
    cfg = load_config()
    _require_ready(cfg)
    today = date.today()
    out: dict = {}
    with _client(cfg) as c:
        pid = _resolve_project(c, project_id, cfg)
        found = c.get_next_tasks(pid, today)
        reasons = {t["id"]: _next_reasons(t, today) for t in found}
        if not found:
            who = (username or cfg.username or "").strip()
            if who:
                found = c.get_assigned_tasks(pid, who)
                reasons = {t["id"]: [f"assigned to {who}"] for t in found}
                out["note"] = f"Nothing is started, overdue or urgent. These are the open tasks assigned to {who}."
            else:
                out["note"] = (
                    "Nothing is started, overdue or urgent. To see the tasks assigned to the user, ask for "
                    "their Vikunja username and call this again with username set. To be asked only once, they "
                    "can set VIKUNJA_USERNAME (in Claude Desktop: this extension's settings)."
                )
        found.sort(key=lambda t: _next_rank(t, today))
        tasks = []
        for t in found[:NEXT_LIMIT]:
            item = _drop_empty(_fmt_task(t))
            item["reasons"] = reasons[t["id"]]
            try:
                item["recent_comments"] = [_short_comment(x) for x in c.latest_comments(t["id"], 2)]
            except VikunjaError as e:
                if e.status not in (401, 403):  # the list is still useful without the comments permission
                    raise
                out["comments_note"] = "Comments could not be read: the token may lack the permission for them."
            tasks.append(item)
    return {"total": len(found), "tasks": tasks, **out}


@mcp.tool(annotations=READ)
def get_task(task_id: int) -> dict:
    """Get a single task by its global id, including its description.

    `description` comes back as **markdown**: Vikunja stores it as HTML (its editor is WYSIWYG) and
    this converts it back for you, so writes and reads are both markdown. To edit it, send markdown
    to edit_description (one part) or update_task (all of it). Checklists read as "- [ ]" / "- [x]". Tags such as <mention-user> or <u> stand
    for things markdown has no syntax for: keep them as they are when you write the text back.

    task_id is the `id` field, NOT the `index`/`identifier` shown in the UI. To act on a task the
    user named by its UI number (e.g. "PROJ-12"), call list_tasks with search="#12" (and include_done=true if
    it may be done), match on identifier, then pass that task's `id` here.

    Fields that are READ-ONLY here — no tool writes them, so report them, do not promise to change
    them: `done_at`, `created`/`updated`.

    `project_id` says which project the task is in — useful because this tool takes no project, so
    it is otherwise unknowable from a task id alone. `related_tasks` maps a relation kind
    ("subtask", "parenttask", "related", ...) to task REFERENCES; use each `id` with get_task to
    read one. Their `identifier` is empty when the task is in another project. add_relation and remove_relation change it. A `reminder` with `relative_to` set fires
    relative to that field (`relative_period` seconds, negative = before) and its `reminder` may be
    "" until Vikunja resolves it; an absolute reminder has `reminder` set and `relative_to` "".
    `repeat_after` is seconds, and `repeat_mode` 1 means monthly (both 0 = does not repeat). Empty string means unset for every date."""
    cfg = load_config()
    _require_ready(cfg)
    with _client(cfg) as c:
        t = c.get_task(task_id)
    out = _fmt_task(t)
    out["description"] = from_vk_html(t.get("description"))
    return out


@mcp.tool(annotations=CHANGE)
def add_task(
    title: str,
    project_id: int | None = None,
    description: str | None = None,
    priority: int | None = None,
    due: str | None = None,
    labels: list[str] | None = None,
    assignees: list[str] | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    reminders: list[Reminder] | None = None,
    repeat_after: int | None = None,
    repeat_mode: Literal[0, 1, 2] | None = None,
) -> dict:
    """Create a task in a Vikunja project. Returns the created task, labels included.

    priority is 0..5 (0=Unset 1=Low 2=Medium 3=High 4=Urgent 5=DO NOW). due is `yyyy-MM-dd`.

    start_date, end_date, reminders, repeat_after and repeat_mode work as in update_task.

    `assignees` are usernames, or "me" for the user. Each must be able to see the project (list_users shows
    who can); if one can't, no task is created. Assign someone only if the user asks for it.

    `labels` are plain names, matched case-insensitively against existing labels and CREATED if
    missing, then attached (list_labels shows the existing ones) — so a typo silently makes a new label rather than failing. Vikunja
    ignores labels on create, so they are attached in a second step and the task is re-read: the
    labels you get back are what is really on the task. The task is created BEFORE the labels are
    attached, so if label attachment errors the task still exists — do not retry the whole create,
    or you will get a duplicate task; use update_task(labels=[...]) to finish the job.

    Pass `description` as **markdown** — it is converted to the HTML Vikunja's description field
    stores. Do not hand-write HTML tags: you would be writing them into a markdown input. Reads
    (get_task) convert the stored HTML back to markdown, so descriptions are markdown both ways.

    Description length: neither this server nor Vikunja imposes a practical limit (~1MB is fine).
    The real ceiling is YOUR OWN output budget for one tool call — the description is text you have
    to emit, and an over-long call is truncated before it ever reaches this server, so the failure
    looks like the tool erroring rather than a task being rejected. Writing the text to a file first
    does not help: that costs the same tokens. If you have a lot of material, summarize it and link
    to the source rather than pasting it in wholesale."""
    cfg = load_config()
    _require_ready(cfg)
    with _client(cfg) as c:
        pid = _resolve_project(c, project_id, cfg)
        t = c.add_task(pid, title, description=description, priority=priority, due=due, labels=labels,
                       assignees=_usernames(assignees, cfg),
                       **_schedule(start_date, end_date, reminders, repeat_after, repeat_mode))
    return _fmt_task(t)


@mcp.tool(annotations=OVERWRITE)
def update_task(
    task_id: int,
    title: str | None = None,
    description: str | None = None,
    description_append: str | None = None,
    priority: int | None = None,
    due: str | None = None,
    labels: list[str] | None = None,
    remove_labels: list[str] | None = None,
    progress: int | None = None,
    assignees: list[str] | None = None,
    remove_assignees: list[str] | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    reminders: list[Reminder] | None = None,
    repeat_after: int | None = None,
    repeat_mode: Literal[0, 1, 2] | None = None,
    move_to_project: int | None = None,
) -> dict:
    """Update a task; only the fields you pass change (read-modify-write). Pass due="" to clear
    the due date, description="" to clear the description. Returns the updated task.

    Pass `description` as **markdown** — it is converted to the HTML Vikunja stores. This replaces
    the WHOLE description and Vikunja keeps no old copy, so to change part of one use
    edit_description. For a full rewrite, start from what get_task returned and keep any HTML tags in it.
    To tick a checklist item, use check_item. Descriptions are markdown both ways.

    `progress` is the percent done, 0..100, rounded down to a multiple of 10, but
    at least 10 once anything is done. Work it out from the
    separate items in the task (checkboxes, bullets, paragraphs, whatever counts as one piece of
    work): 1 of 3 done is 33, stored as 30. 100 does not complete the task. Report what happened with
    add_comment, not in the description.

    `description_append` adds markdown to the END of the description instead of replacing it, and
    is how you write a description too long to fit in one tool call: send the first part via
    add_task/update_task, then append the rest across as many calls as you need. Each call only
    costs the chunk you send, so the description can grow far past what you could emit at once.
    Passing both `description` and `description_append` is an error — pick replace or grow.

    Split chunks on BLOCK boundaries (between paragraphs, list items, whole code fences). Each
    chunk is converted as standalone markdown, so a chunk cut mid-block — half a fenced code
    block, a table split across two calls — converts wrongly and cannot be repaired by the next
    chunk.

    `labels` are added to the ones the task has, and created if missing, so check list_labels for the
    spelling in use. `remove_labels` takes labels off this task by name, ignoring case; the label
    itself stays available. If the task lacks one of them, nothing is changed at all.

    `assignees` are added to the ones the task has, and `remove_assignees` are taken off. Both are
    usernames, or "me" for the user. To hand a task over, pass both. A new assignee must be able to see
    the project (list_users shows who can). If any name doesn't fit, nothing is changed at all.

    `start_date` and `end_date` are `yyyy-MM-dd`, or a full time with its UTC offset; "" clears them.

    `reminders` replaces ALL the task's reminders ([] removes them), so to add one, repeat those that
    get_task shows. Each is either {"reminder": "2026-07-01T09:00:00+02:00"}, always with the UTC
    offset, or {"relative_to": "due_date", "relative_period": -3600}, in seconds, negative for before;
    relative_to can also be start_date or end_date, and the task must have that date. A due date is stored
    as midnight UTC, so count from there.

    `repeat_after` makes the task repeat every so many seconds (86400 = a day); 0 stops all repeating.
    `repeat_mode`: 0 = counted from the task's own dates, 1 = every month (ignores repeat_after), 2 = counted
    from when it is done. Completing a repeating task opens it again with its dates moved on.

    `move_to_project` is the id of the project to move the task to; the token's account needs write access
    there. The task gets a new `identifier`, so name it by the new one, and keeps its `id`. Its assignees stay,
    also those who can't see the new project. Move only when the user asks. To assign someone too, move first."""
    cfg = load_config()
    _require_ready(cfg)
    changed: dict = {}
    if title is not None:
        changed["title"] = title
    if description is not None:
        changed["description"] = description
    if description_append is not None:
        changed["description_append"] = description_append
    if due is not None:
        changed["due"] = due
    with _client(cfg) as c:
        t = c.update_task(task_id, priority=priority, labels=labels, remove_labels=remove_labels, progress=progress,
                          assignees=_usernames(assignees, cfg), remove_assignees=_usernames(remove_assignees, cfg),
                          move_to_project=move_to_project,
                          **_schedule(start_date, end_date, reminders, repeat_after, repeat_mode), **changed)
    return _fmt_task(t)


@mcp.tool(annotations=OVERWRITE)
def edit_description(
    task_id: int, new_text: str, old_text: str | None = None, after: str | None = None, before: str | None = None
) -> dict:
    """Change one part of a task's description: put `new_text` in its place. Returns the updated task.

    Prefer this to update_task(description=...) for anything short of a full rewrite: you send only the
    part that changes, and the other paragraphs, lists and tables stay exactly as they are stored.

    Say which part in one of these ways. All of it is **markdown**, copied exactly from what get_task
    shows, line breaks, escapes and HTML tags included:
      - `old_text`: the text itself, a few words or several paragraphs.
      - `before` and/or `after`: markers around the part, so that you need not repeat a long text. The
        markers stay. `before` alone replaces EVERYTHING from the start of the description up to it, and
        `after` alone everything from it to the END, so pass both to change one section:
        after="## Status", before="## Notes". "---" means a divider line, however long the user says it is.
      - `old_text` with a marker: looks for the text only in the part the markers leave.
    Each must occur exactly once, else nothing is changed; include more of the text around it. `before` is
    looked for after `after`. With markers, read the part with get_task first: all of it is replaced.

    To insert, repeat `old_text` in `new_text` with the addition before or after it. To remove, pass
    new_text="". Vikunja keeps no old copy.

    To add to the end use update_task(description_append=...), and to tick a checklist item check_item."""
    cfg = load_config()
    _require_ready(cfg)
    with _client(cfg) as c:
        return _fmt_task(c.edit_description(task_id, new_text, old_text, after, before))


@mcp.tool(annotations=CHANGE)
def check_item(
    task_id: int, item: str, checked: bool = True, other_items: int = 0, other_done: int = 0
) -> dict:
    """Tick a checklist item in a task's description (checked=false unticks it) and update the progress.
    Returns the updated task, plus `checklist`: {done, total}.

    Use this rather than update_task to tick items: it changes only that checkbox and leaves the rest of
    the description exactly as it is.

    `item` is the item's text as get_task shows it, or a part that no other item has.

    Progress covers ALL the work in the task, and the server counts only the checkboxes. If the task also
    has work without a checkbox (a bullet, a paragraph), pass how many such pieces there are as
    `other_items` and how many of them are finished as `other_done`, on every call: nothing remembers
    them. Example: 1 of 3 boxes ticked, plus 2 paragraphs of which 1 is finished, is 2 of 5, so 40%.
    When you finish a piece that has no checkbox, set the progress with update_task instead."""
    cfg = load_config()
    _require_ready(cfg)
    with _client(cfg) as c:
        task, ticked, boxes = c.check_item(task_id, item, checked, other_items, other_done)
    return {**_fmt_task(task), "checklist": {"done": ticked, "total": boxes}}


@mcp.tool(annotations=READ)
def list_labels(search: str | None = None) -> list[str]:
    """List the names of existing labels, optionally only those containing `search`.

    Labels are shared by all projects. Check here before adding a label, because a name that does
    not exist yet is created: reuse "bug" rather than making "bugs"."""
    cfg = load_config()
    _require_ready(cfg)
    with _client(cfg) as c:
        return c.list_labels(search)


@mcp.tool(annotations=READ)
def list_users(project_id: int | None = None) -> list[dict]:
    """List the users who can see a project, as {username, name}: the ones a task in it can be assigned to.

    Use it to find the username of someone the user names in another way. If more than one fits, ask.
    Uses VIKUNJA_PROJECT_ID/VIKUNJA_PROJECT when project_id is omitted. Giving someone access to a
    project is done in the Vikunja UI."""
    cfg = load_config()
    _require_ready(cfg)
    with _client(cfg) as c:
        users = c.list_users(_resolve_project(c, project_id, cfg))
    return sorted(({"username": u.get("username") or "", "name": u.get("name") or ""} for u in users), key=lambda u: u["username"])


@mcp.tool(annotations=CHANGE)
def complete_task(task_id: int) -> dict:
    """Mark a task done. Returns the updated task.

    A repeating task (`repeat_after` set, or `repeat_mode` 1) opens again at once with its dates moved on, so
    `done` stays false: that is not a failure, and calling again would skip a turn. Tell the user the next date.

    Only when the user asks for it, or the project's own instructions say when to. Otherwise ask."""
    cfg = load_config()
    _require_ready(cfg)
    with _client(cfg) as c:
        return _fmt_task(c.set_done(task_id, True))


@mcp.tool(annotations=CHANGE)
def reopen_task(task_id: int) -> dict:
    """Reopen a completed task (mark not done). Returns the updated task."""
    cfg = load_config()
    _require_ready(cfg)
    with _client(cfg) as c:
        return _fmt_task(c.set_done(task_id, False))


# Vikunja also has copiedfrom/copiedto, which its own duplicate function sets.
RelationKind = Literal[
    "subtask", "parenttask", "blocking", "blocked", "precedes", "follows", "duplicateof", "duplicates", "related"
]


@mcp.tool(annotations=CHANGE)
def add_relation(task_id: int, kind: RelationKind, other_task_id: int) -> dict:
    """Relate two existing tasks. Returns the task `task_id`, with its related_tasks.

    Mind the direction:
      - subtask: the OTHER task becomes a subtask of task_id. parenttask: the other is its parent.
      - blocking: task_id blocks the other. blocked: task_id is blocked by the other.
      - precedes / follows: task_id comes before / after the other.
      - duplicateof: task_id is a duplicate of the other. duplicates: the other way round.
      - related: no direction.
    Vikunja adds the inverse to the other task itself, so make one call per pair. Both ids are global
    `id`s, not UI numbers. remove_relation undoes it."""
    cfg = load_config()
    _require_ready(cfg)
    with _client(cfg) as c:
        return _fmt_task(c.add_relation(task_id, kind, other_task_id))


@mcp.tool(annotations=CHANGE)
def remove_relation(task_id: int, kind: RelationKind, other_task_id: int) -> dict:
    """Unlink two tasks; both tasks stay. Returns the task `task_id`, with the relations it has left.

    `kind` is the one get_task shows under related_tasks for task_id, and `other_task_id` is the `id`
    listed there. Vikunja removes the inverse from the other task itself."""
    cfg = load_config()
    _require_ready(cfg)
    with _client(cfg) as c:
        return _fmt_task(c.remove_relation(task_id, kind, other_task_id))


def _fmt_comment(x: dict) -> dict:
    author = x.get("author") or {}
    return {
        "id": x.get("id"),
        "author": author.get("username") or author.get("name") or "",
        "comment": from_vk_html(x.get("comment")),
        "created": _fmt_date(x.get("created")),
        "updated": _fmt_date(x.get("updated")),
    }


@mcp.tool(annotations=READ)
def list_comments(task_id: int) -> list[dict]:
    """List a task's comments, oldest first, as {id, author, comment, created, updated}.

    get_task does not include comments, so read them here when you need a task's history.
    `comment` is **markdown**. `author` is the username that wrote it."""
    cfg = load_config()
    _require_ready(cfg)
    with _client(cfg) as c:
        return [_fmt_comment(x) for x in c.list_comments(task_id)]


@mcp.tool(annotations=CHANGE)
def add_comment(task_id: int, comment: str) -> dict:
    """Add a comment to a task. Returns the created comment, with its id.

    The place for progress notes, findings and questions: unlike a description edit it overwrites
    nothing. `comment` is **markdown**, as descriptions are. It is posted under the server's own
    Vikunja account, not the user's. There is no tool to delete one."""
    cfg = load_config()
    _require_ready(cfg)
    with _client(cfg) as c:
        return _fmt_comment(c.add_comment(task_id, comment))


@mcp.tool(annotations=OVERWRITE)
def edit_comment(task_id: int, comment_id: int, comment: str) -> dict:
    """Replace the WHOLE text of a comment; Vikunja keeps no old copy. Returns the edited comment.

    Use it to correct a comment. For news, add another comment instead. Take `comment_id` and the
    current text from list_comments, and keep any HTML tags in it as they are. Vikunja only allows
    editing comments written by the server's own account, not other people's."""
    cfg = load_config()
    _require_ready(cfg)
    with _client(cfg) as c:
        return _fmt_comment(c.edit_comment(task_id, comment_id, comment))


def main(argv: list[str] | None = None) -> None:
    args = sys.argv[1:] if argv is None else argv
    if "--token-help" in args:
        # Reprint the setup command without starting the server — a stable way for a session-start
        # reminder to fetch the exact command. Prints to stdout, so it must run BEFORE mcp.run(),
        # which would otherwise claim stdout for the stdio protocol. Force UTF-8 first: the message
        # has em-dashes that a Windows console code page would mangle for a capturing agent.
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
        print(TOKEN_SETUP_HELP)
        return
    truststore.inject_into_ssl()  # verify TLS against the OS trust store (internal CA lives there)
    mcp.run()  # stdio transport by default


if __name__ == "__main__":
    main()
