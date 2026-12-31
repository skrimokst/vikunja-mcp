"""Thin Vikunja REST client — only the endpoints the task tools need.

Write-only by design: no delete (taking off a label or a relation keeps the label and both tasks). The quirks this handles, each forced by Vikunja's API:
paginated fetch, label create-then-attach, read-modify-write updates, date
coercion, and converting descriptions to the HTML Vikunja stores (see ``markup.py``).
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any

import httpx
from mcp.server.mcpserver.exceptions import ToolError

from .markup import replace_text, set_checkbox, to_vk_html

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_USERNAME_RE = re.compile(r"^[^\s'\"&|()\\]+$")  # keeps a name from adding conditions to a filter
MAX_REPEAT_SECONDS = 10 * 365 * 24 * 3600  # Vikunja's own limit
_UNSET: Any = object()  # sentinel: "argument not provided" vs. an explicit "" (which clears)


class VikunjaError(ToolError):
    """A Vikunja API/transport failure. ``status`` is the HTTP code when there was a response.

    It must stay a ``ToolError``: mcp 2.x sends the caller the text of those only, and reduces any
    other exception to "Error executing tool X". Our messages tell Claude what to do next."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def to_vk_date(d: str | None) -> str | None:
    """Bare ``yyyy-MM-dd`` -> RFC3339 midnight UTC; passthrough otherwise; None/'' -> None."""
    if not d:
        return None
    if _DATE_RE.match(d):
        return f"{d}T00:00:00Z"
    return d


def check_priority(priority: int | None) -> None:
    if priority is not None and not (0 <= priority <= 5):
        raise VikunjaError(
            "priority must be 0..5 (0=Unset 1=Low 2=Medium 3=High 4=Urgent 5=DO NOW)"
        )


def _label_key(title: str | None) -> str:
    return str(title or "").strip().lower()


def _assigned_to(username: str) -> str:
    """The filter condition for the tasks of one user."""
    if not _USERNAME_RE.match(username):
        raise VikunjaError(f"not a Vikunja username: {username!r}")
    return f"assignees in '{username}'"


def _user_key(user: dict) -> str:
    return str(user.get("username") or "").lower()


def _name_keys(names: list[str] | None) -> set[str]:
    return {n.strip().lower() for n in names or [] if n.strip()}


def _comment_html(text: str) -> str:
    if not text.strip():
        raise VikunjaError("a comment needs some text; comments cannot be deleted here, so blanking one is refused too.")
    return to_vk_html(text)


def check_progress(progress: int | None) -> None:
    if progress is not None and not (0 <= progress <= 100):
        raise VikunjaError("progress must be 0..100 (percent)")


def _is_set(value: Any) -> bool:
    """Whether a date field holds a date. Vikunja spells "unset" as a date in year 1."""
    return bool(value) and not str(value).startswith("0001")


def _reminder_body(r: dict, task: dict) -> dict:
    """One reminder as Vikunja takes it, checked first: Vikunja accepts one that can never go off."""
    field, period, at = r.get("relative_to") or "", r.get("relative_period") or 0, r.get("reminder") or ""
    if field:
        if field not in ("due_date", "start_date", "end_date"):
            raise VikunjaError(f"relative_to must be due_date, start_date or end_date, not {field!r}")
        if not _is_set(task.get(field)):
            raise VikunjaError(f"a reminder relative to {field} needs that date, and the task has none; nothing was changed.")
        return {"relative_to": field, "relative_period": period}
    if period:
        raise VikunjaError("relative_period needs relative_to: due_date, start_date or end_date")
    try:
        has_offset = datetime.fromisoformat(at).tzinfo is not None
    except ValueError:
        has_offset = False
    if not has_offset:
        raise VikunjaError(
            f"not a reminder time: {at!r}. Give a date and time with its UTC offset, such as "
            "2026-07-01T09:00:00+02:00, or relative_to and relative_period."
        )
    return {"reminder": at}


def _set_repeat(task: dict, after: int | None, mode: int | None) -> None:
    if after is None and mode is None:
        return
    if after is not None:
        if not 0 <= after <= MAX_REPEAT_SECONDS:
            raise VikunjaError(f"repeat_after must be 0..{MAX_REPEAT_SECONDS} seconds (10 years)")
        task["repeat_after"] = after
        if mode is None and (after == 0 or task.get("repeat_mode") == 1):
            mode = 0  # monthly ignores the interval, so it would hide the new one, or keep repeating
    if mode is not None:
        if mode not in (0, 1, 2):
            raise VikunjaError("repeat_mode must be 0 (from the task's dates), 1 (monthly) or 2 (from the day it is done)")
        if mode == 2 and not task.get("repeat_after"):
            raise VikunjaError("repeat_mode 2 needs repeat_after, the interval in seconds")
        task["repeat_mode"] = mode


def _set_schedule(
    task: dict,
    start_date: Any = _UNSET,
    end_date: Any = _UNSET,
    reminders: list[dict] | None = None,
    repeat_after: int | None = None,
    repeat_mode: int | None = None,
) -> None:
    """Put the given fields into a task body, whose due date is already the new one."""
    if start_date is not _UNSET:
        task["start_date"] = to_vk_date(start_date)
    if end_date is not _UNSET:
        task["end_date"] = to_vk_date(end_date)
    if reminders is not None:
        task["reminders"] = [_reminder_body(r, task) for r in reminders]
    _set_repeat(task, repeat_after, repeat_mode)


def _percent_done(progress: int) -> float:
    """Percent -> Vikunja's own steps, rounded down; but anything started shows as started."""
    return max(progress // 10, 1 if progress else 0) / 10


class VikunjaClient:
    """Minimal REST wrapper. Construct with a base URL + token; inject a transport in tests."""

    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 30.0,
    ):
        # Build full URLs ourselves (base + /api/v1 + path) rather than httpx base_url joining,
        # which would drop the /api/v1 prefix for leading-slash paths (RFC 3986 merge).
        self._base = base_url.rstrip("/")
        self._http = httpx.Client(
            headers={"Authorization": f"Bearer {token}"},
            timeout=timeout,
            transport=transport,
        )

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "VikunjaClient":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # --- low-level -----------------------------------------------------------
    def _send(self, method: str, path: str, *, params: dict | None = None, json: Any | None = None) -> httpx.Response:
        url = f"{self._base}/api/v1{path}"
        try:
            r = self._http.request(method, url, params=params, json=json)
        except httpx.HTTPError as e:
            raise VikunjaError(f"{method} {path} failed: {e}") from e
        if r.status_code >= 400:
            detail = ""
            try:
                detail = str(r.json().get("message", "")).strip()
            except Exception:
                detail = r.text[:200].strip()
            if r.status_code == 401:
                # Vikunja blames the token itself, even when it only lacks this one permission.
                detail += " (a valid token that lacks the permission for this call gets the same answer)"
            raise VikunjaError(f"{method} {path} -> HTTP {r.status_code} {detail}".rstrip(), status=r.status_code)
        return r

    def _request(self, method: str, path: str, *, params: dict | None = None, json: Any | None = None) -> Any:
        r = self._send(method, path, params=params, json=json)
        return r.json() if r.content else None

    def _get_all(self, path: str, **params: Any) -> list[dict]:
        """GET every page of a list, without duplicates.

        Vikunja silently caps ``per_page`` at a server setting (50 by default), so a "short" page
        does not mean the last one. The page count comes from the response header; without it, stop
        at the first page that brings nothing new."""
        found: dict[Any, dict] = {}
        page = 1
        while True:
            r = self._send("GET", path, params={**params, "page": page, "per_page": 50})
            new = [x for x in (r.json() if r.content else None) or [] if x and x.get("id") not in found]
            found.update((x.get("id"), x) for x in new)
            total = r.headers.get("x-pagination-total-pages", "")
            if not new or (total.isdigit() and page >= int(total)):
                return list(found.values())
            page += 1

    # --- projects ------------------------------------------------------------
    def list_projects(self) -> list[dict]:
        """Return ``[{id, title}]`` for every project this token can see.

        Needs the 'read all projects' scope — the SAME scope the name->id lookup in
        ``resolve_project_id`` already relies on. The task tools never call this; it exists for
        ``check_connection``'s no-project discovery path (prove the token + list what to pass as
        project_id), so a token scoped only to specific projects still works everywhere else and
        simply gets a 403 here, which ``check_connection`` turns into 'pass a project_id instead'."""
        projects = self._get_all("/projects")
        return [{"id": int(p["id"]), "title": str(p.get("title", ""))} for p in projects if p.get("id")]

    def resolve_project_id(self, project: int | str | None) -> int:
        """Return a numeric project id. An int is used directly (no /projects lookup, so the
        token needs no 'read all projects' scope); a name triggers the lookup."""
        if isinstance(project, int) and project > 0:
            return project
        if isinstance(project, str) and project.strip():
            projects = self._get_all("/projects")
            for p in projects:
                if str(p.get("title", "")).lower() == project.strip().lower():
                    return int(p["id"])
            names = ", ".join(str(p.get("title", "")) for p in projects)
            raise VikunjaError(
                f"project '{project}' not found. Available: {names}. Share it with the service account."
            )
        raise VikunjaError(
            "no project given — pass project_id/project or set VIKUNJA_PROJECT_ID / VIKUNJA_PROJECT."
        )

    # --- tasks: read ---------------------------------------------------------
    def _project_tasks(self, project_id: int, fetch, **params: Any) -> Any:
        """Read ``/projects/{id}/tasks``: the one route no view is involved in. (A view's own filter
        always applies, so going through one can leave tasks out without a word.)"""
        try:
            return fetch(f"/projects/{project_id}/tasks", **params)
        except VikunjaError as e:
            if e.status not in (401, 403):
                raise
            raise VikunjaError(
                f"{e}. Either the token is invalid or expired, or it lacks the 'read all' permission for "
                f"tasks, or project {project_id} is not shared with the token's account.",
                status=e.status,
            ) from e

    def get_project_tasks(
        self,
        project_id: int,
        include_done: bool = False,
        *,
        search: str | None = None,
        labels: list[str] | None = None,
        min_priority: int | None = None,
        due_before: str | None = None,
        assignee: str | None = None,
    ) -> list[dict]:
        """Every task of a project that meets all the conditions given. Sorted by id, so that the
        order cannot shift between pages."""
        check_priority(min_priority)
        if due_before and not _DATE_RE.match(due_before):
            raise VikunjaError("due_before must be yyyy-MM-dd")
        conditions = [] if include_done else ["done = false"]
        if min_priority:
            conditions.append(f"priority >= {min_priority}")
        if due_before:
            conditions.append(f"due_date < '{to_vk_date(due_before)}'")
        if assignee:
            conditions.append(_assigned_to(assignee))
        params = {"sort_by": "id", "order_by": "asc"}
        if conditions:
            params["filter"] = " && ".join(conditions)
        if search and search.strip():
            params["s"] = search.strip()
        tasks = self._project_tasks(project_id, self._get_all, **params)

        # By name and on our side: Vikunja filters by label id, and several labels can share a name.
        wanted = {_label_key(n) for n in labels or [] if n.strip()}
        if not wanted:
            return tasks
        found = [t for t in tasks if wanted <= {_label_key(x.get("title")) for x in t.get("labels") or []}]
        if not found:
            self._check_labels_exist(wanted)
        return found

    def _check_labels_exist(self, wanted: set[str]) -> None:
        """Tell a misspelt label from one that no task has."""
        try:
            unknown = wanted - {_label_key(x.get("title")) for x in self._get_all("/labels")}
        except VikunjaError as e:
            if e.status in (401, 403):  # listing tasks must not depend on the label permission
                return
            raise
        if unknown:
            raise VikunjaError(f"no such label: {', '.join(sorted(unknown))}. See list_labels for the names in use.")

    def get_next_tasks(self, project_id: int, today: date) -> list[dict]:
        """Open tasks that have progress (100% included), are overdue on ``today`` or are urgent."""
        return self._open_tasks(
            project_id,
            f"(priority >= 4 || due_date < '{to_vk_date(today.isoformat())}'"
            " || percent_done > 0)",
        )

    def get_assigned_tasks(self, project_id: int, username: str) -> list[dict]:
        return self._open_tasks(project_id, _assigned_to(username))

    def _open_tasks(self, project_id: int, condition: str) -> list[dict]:
        params = {"sort_by": "id", "order_by": "asc", "filter": f"done = false && {condition}"}
        return self._project_tasks(project_id, self._get_all, **params)

    def get_task(self, task_id: int) -> dict:
        return self._request("GET", f"/tasks/{task_id}")

    # --- labels (global; create-if-missing, then attach) ---------------------
    def list_labels(self, search: str | None = None) -> list[str]:
        """Label names, sorted. Several labels can share a name; each name is given once."""
        names: dict[str, str] = {}
        for label in self._get_all("/labels"):
            names.setdefault(_label_key(label.get("title")), str(label.get("title") or "").strip())
        return [names[k] for k in sorted(names) if k and _label_key(search) in k]

    def _labels_to_detach(self, task: dict, names: list[str]) -> list[int]:
        """Ids of the task's labels with these names, every label that shares a name included."""
        on_task = [(_label_key(x.get("title")), int(x["id"])) for x in task.get("labels") or []]
        wanted = {_label_key(n) for n in names if n.strip()}
        missing = wanted - {key for key, _ in on_task}
        if missing:
            has = ", ".join(sorted({key for key, _ in on_task})) or "none"
            raise VikunjaError(f"the task has no label {', '.join(sorted(missing))}; nothing was changed. Its labels: {has}.")
        return [label_id for key, label_id in on_task if key in wanted]

    def _attach_labels(self, task_id: int, labels: list[str]) -> None:
        names = [n.strip() for n in labels if n.strip()]
        if not names:
            return
        ids: dict[str, int] = {}
        for label in self._get_all("/labels"):
            ids.setdefault(str(label.get("title", "")).lower(), int(label["id"]))
        for name in names:
            if name.lower() not in ids:
                ids[name.lower()] = int(self._request("PUT", "/labels", json={"title": name})["id"])
            try:
                self._request("PUT", f"/tasks/{task_id}/labels", json={"label_id": ids[name.lower()]})
            except VikunjaError as e:
                # 400 is Vikunja's "This label already exists on the task." — the one benign
                # outcome, since attaching is idempotent from the caller's point of view.
                # Everything else (403 missing label scope, 404, 5xx) is a REAL failure: let it
                # out. Swallowing those made a broken attach look identical to a working one.
                if e.status != 400:
                    raise

    # --- users ---------------------------------------------------------------
    def list_users(self, project_id: int) -> list[dict]:
        """Everyone who can see the project, however it was shared with them. Not paginated."""
        try:
            return self._request("GET", f"/projects/{project_id}/projectusers") or []
        except VikunjaError as e:
            if e.status not in (401, 403):
                raise
            raise VikunjaError(
                f"{e}. To look up users, the token needs the 'projectusers' permission for projects, and "
                f"project {project_id} must be shared with the token's account.",
                status=e.status,
            ) from e

    def _find_users(self, project_id: int, names: list[str]) -> list[dict]:
        """The users with these usernames. Vikunja takes an assignee by id, and only if they can see the project."""
        wanted = _name_keys(names)
        if not wanted:
            return []
        users = {_user_key(u): u for u in self.list_users(project_id)}
        if missing := wanted - users.keys():
            raise VikunjaError(
                f"no user {', '.join(sorted(missing))} in project {project_id}; nothing was changed. "
                f"Usernames that can be assigned: {', '.join(sorted(k for k in users if k)) or 'none'}. "
                "For someone else, the project must be shared with them first, in the Vikunja UI."
            )
        return [{"id": users[k]["id"], "username": users[k]["username"]} for k in sorted(wanted)]

    def _change_assignees(self, task: dict, add: list[str] | None, remove: list[str] | None) -> list[dict]:
        """The task's assignees after the change. Writes nothing."""
        now = task.get("assignees") or []
        on_task = {_user_key(u) for u in now}
        adding, removing = _name_keys(add), _name_keys(remove)
        if both := adding & removing:
            raise VikunjaError(f"cannot both assign and unassign: {', '.join(sorted(both))}")
        if missing := removing - on_task:
            raise VikunjaError(
                f"the task is not assigned to {', '.join(sorted(missing))}; nothing was changed. "
                f"Its assignees: {', '.join(sorted(on_task)) or 'none'}."
            )
        new = self._find_users(int(task["project_id"]), sorted(adding - on_task))
        return [u for u in now if _user_key(u) not in removing] + new

    # --- tasks: write --------------------------------------------------------
    def add_task(
        self,
        project_id: int,
        title: str,
        *,
        description: str | None = None,
        priority: int | None = None,
        due: str | None = None,
        labels: list[str] | None = None,
        assignees: list[str] | None = None,
        **schedule: Any,
    ) -> dict:
        """``schedule`` takes the fields of ``_set_schedule``."""
        check_priority(priority)
        body: dict[str, Any] = {"title": title}
        if description:
            body["description"] = to_vk_html(description)
        if priority is not None:
            body["priority"] = priority
        due_rfc = to_vk_date(due)
        if due_rfc:
            body["due_date"] = due_rfc
        _set_schedule(body, **schedule)
        if users := self._find_users(project_id, assignees or []):
            body["assignees"] = users
        # Vikunja IGNORES `labels` in the create body, so they must be attached afterwards —
        # which means the create response predates them and always shows labels: []. Re-read
        # once so the caller sees what is actually on the task.
        task = self._request("PUT", f"/projects/{project_id}/tasks", json=body)
        if labels:
            self._attach_labels(int(task["id"]), labels)
        if labels or users or body.get("reminders"):  # Vikunja works out the time of a relative reminder
            task = self.get_task(int(task["id"]))
        return task

    def update_task(
        self,
        task_id: int,
        *,
        title: Any = _UNSET,
        description: Any = _UNSET,
        description_append: Any = _UNSET,
        priority: int | None = None,
        due: Any = _UNSET,
        labels: list[str] | None = None,
        remove_labels: list[str] | None = None,
        progress: int | None = None,
        assignees: list[str] | None = None,
        remove_assignees: list[str] | None = None,
        move_to_project: int | None = None,
        **schedule: Any,
    ) -> dict:
        """Read-modify-write: only provided fields change. ``description=""`` clears the
        description; ``due=""`` clears the due date. ``schedule`` takes the fields of ``_set_schedule``.

        ``description_append`` grows the description instead of replacing it. Vikunja has no
        append endpoint, so this is the same read-modify-write: the chunk is converted to HTML
        and concatenated onto the stored HTML, which is left as-is (never re-converted). It
        exists so a caller can build a description too large to send in one call — each chunk
        costs only its own size, even though the whole description is re-sent to Vikunja."""
        check_priority(priority)
        check_progress(progress)
        if description is not _UNSET and description_append is not _UNSET:
            raise VikunjaError(
                "pass description or description_append, not both — the first replaces the "
                "description, the second grows it, and together they are ambiguous."
            )
        both = {_label_key(n) for n in labels or []} & {_label_key(n) for n in remove_labels or []}
        if both - {""}:
            raise VikunjaError(f"cannot both add and remove a label: {', '.join(sorted(both))}")
        if move_to_project is not None and move_to_project < 1:
            raise VikunjaError("move_to_project must be a project id")
        if move_to_project and assignees:
            # Vikunja checks a new assignee against the project the task is leaving.
            raise VikunjaError("move the task first, then assign it in a second call; nothing was changed.")
        task = self.get_task(task_id)
        detach = self._labels_to_detach(task, remove_labels or [])  # before any write, so a typo changes nothing
        if assignees or remove_assignees:
            # Vikunja replaces the task's assignees with the ones in the body, as for any other field.
            task["assignees"] = self._change_assignees(task, assignees, remove_assignees)
        if title is not _UNSET:
            task["title"] = title
        if description is not _UNSET:
            task["description"] = to_vk_html(description) if description else ""
        if description_append is not _UNSET and description_append:
            # Concatenate HTML+HTML. The stored side is already HTML and must NOT be re-converted
            # (harmless but pointless); only the incoming markdown chunk is converted.
            task["description"] = (task.get("description") or "") + to_vk_html(description_append)
        if priority is not None:
            task["priority"] = priority
        if progress is not None:
            task["percent_done"] = _percent_done(progress)
        if due is not _UNSET:
            task["due_date"] = to_vk_date(due)  # "" -> None -> clears
        _set_schedule(task, **schedule)
        if move_to_project:
            task["project_id"] = move_to_project
            task["bucket_id"] = 0  # a kanban column of the old project
        result = self._request("POST", f"/tasks/{task_id}", json=task)
        for label_id in detach:
            self._request("DELETE", f"/tasks/{task_id}/labels/{label_id}")
        if labels:
            self._attach_labels(task_id, labels)
        if labels or detach or assignees or remove_assignees or move_to_project or schedule.get("reminders"):
            result = self.get_task(task_id)  # same reason as add_task: the POST predates the attach
        return result

    def edit_description(
        self, task_id: int, new_text: str, old_text: str | None = None, after: str | None = None, before: str | None = None
    ) -> dict:
        """Replace one passage of the description, which is read right before it is written."""
        task = self.get_task(task_id)
        try:
            task["description"] = replace_text(
                task.get("description"), new_text, old_text, after=after, before=before
            )
        except ValueError as e:
            raise VikunjaError(f"{e}. Nothing was changed.") from e
        return self._request("POST", f"/tasks/{task_id}", json=task)

    def check_item(
        self, task_id: int, item: str, checked: bool = True, other_items: int = 0, other_done: int = 0
    ) -> tuple[dict, int, int]:
        """Tick one checklist item and set the progress from all the work in the task: its checkboxes,
        plus ``other_items`` that have none. Returns the task, and the ticked and total checkboxes.

        The description is read right before it is written, and only the one checkbox changes."""
        if not 0 <= other_done <= other_items:
            raise VikunjaError("other_done must be between 0 and other_items")
        task = self.get_task(task_id)
        try:
            task["description"], ticked, boxes = set_checkbox(task.get("description"), item, checked)
        except ValueError as e:
            raise VikunjaError(f"{e}. Nothing was changed.") from e
        progress = 100 * (ticked + other_done) // (boxes + other_items)
        task["percent_done"] = _percent_done(progress) if progress or not ticked + other_done else 0.1
        return self._request("POST", f"/tasks/{task_id}", json=task), ticked, boxes

    def set_done(self, task_id: int, done: bool) -> dict:
        task = self.get_task(task_id)
        task["done"] = done
        return self._request("POST", f"/tasks/{task_id}", json=task)

    # --- relations -----------------------------------------------------------
    def add_relation(self, task_id: int, kind: str, other_task_id: int) -> dict:
        """Relate two tasks and return the first. Vikunja adds the inverse to the other task."""
        body = {"other_task_id": other_task_id, "relation_kind": kind}
        self._request("PUT", f"/tasks/{task_id}/relations", json=body)
        return self.get_task(task_id)

    def remove_relation(self, task_id: int, kind: str, other_task_id: int) -> dict:
        """Unlink two tasks and return the first. Vikunja removes the inverse too."""
        self._request("DELETE", f"/tasks/{task_id}/relations/{kind}/{other_task_id}")
        return self.get_task(task_id)

    # --- comments ------------------------------------------------------------
    def list_comments(self, task_id: int) -> list[dict]:
        """Every comment on a task, oldest first."""
        return sorted(self._get_all(f"/tasks/{task_id}/comments"), key=lambda x: x["id"])

    def latest_comments(self, task_id: int, count: int) -> list[dict]:
        """The newest comments, newest first."""
        params = {"order_by": "desc", "per_page": count, "page": 1}
        return self._request("GET", f"/tasks/{task_id}/comments", params=params) or []

    def add_comment(self, task_id: int, text: str) -> dict:
        return self._request("PUT", f"/tasks/{task_id}/comments", json={"comment": _comment_html(text)})

    def edit_comment(self, task_id: int, comment_id: int, text: str) -> dict:
        """Replace a comment. Vikunja allows this only for the token's own account."""
        path = f"/tasks/{task_id}/comments"
        self._request("POST", f"{path}/{comment_id}", json={"comment": _comment_html(text)})
        # The answer has no author or creation date. Re-read through the list, which needs no
        # permission beyond the one list_comments uses.
        return next(x for x in self._get_all(path) if x["id"] == comment_id)

    # --- readiness probe -----------------------------------------------------
    def probe(self, project: int | str | None) -> dict:
        """Resolve the project and do a task READ (same calls `list` makes) to prove access."""
        pid = self.resolve_project_id(project)
        self._project_tasks(pid, lambda path: self._request("GET", path, params={"per_page": 1}))
        return {"project_id": pid}
