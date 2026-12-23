"""Thin Vikunja REST client — only the endpoints the task tools need.

Write-only by design: no delete. The quirks this handles, each forced by Vikunja's API:
view-based paginated fetch, label create-then-attach, read-modify-write updates, date
coercion, and converting descriptions to the HTML Vikunja stores (see ``markup.py``).
"""

from __future__ import annotations

import re
from typing import Any

import httpx
from mcp.server.mcpserver.exceptions import ToolError

from .markup import to_vk_html

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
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


def _pick_view(views: list[dict], project_id: int, include_done: bool) -> int:
    """Choose a view that shows every task asked for.

    A view's own filter always applies and cannot be switched off, so a filtered view would leave
    tasks out without a word. Vikunja's default List view has the filter ``done = false``, which is
    just right for open tasks. Kanban views return columns, not tasks."""

    def rank(view: dict) -> int | None:
        spec = view.get("filter") or {}
        if isinstance(spec, str):  # older Vikunja versions
            spec = {"filter": spec}
        query = re.sub(r"\s", "", str(spec.get("filter") or ""))
        if view.get("view_kind") == "kanban" or spec.get("s") or query not in ("", "done=false"):
            return None
        if query:
            return None if include_done else 0
        # Unfiltered. If the server reports no filters at all, List is the one that may hide done tasks.
        return 2 if (view.get("view_kind") == "list") == include_done else 1

    usable = [(r, i) for i, v in enumerate(views) if (r := rank(v)) is not None]
    if not usable:
        raise VikunjaError(
            f"project {project_id} has no view that shows all its {'' if include_done else 'open '}tasks: every "
            "list, table and gantt view has a filter, so the result would silently miss some. Ask the user to "
            "add a Table view without a filter to that project in Vikunja."
        )
    return int(views[min(usable)[1]]["id"])


def check_priority(priority: int | None) -> None:
    if priority is not None and not (0 <= priority <= 5):
        raise VikunjaError(
            "priority must be 0..5 (0=Unset 1=Low 2=Medium 3=High 4=Urgent 5=DO NOW)"
        )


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
            raise VikunjaError(f"{method} {path} -> HTTP {r.status_code} {detail}".rstrip(), status=r.status_code)
        return r

    def _request(self, method: str, path: str, *, params: dict | None = None, json: Any | None = None) -> Any:
        r = self._send(method, path, params=params, json=json)
        return r.json() if r.content else None

    def _get_all(self, path: str) -> list[dict]:
        """GET every page of a list, without duplicates.

        Vikunja silently caps ``per_page`` at a server setting (50 by default), so a "short" page
        does not mean the last one. The page count comes from the response header; without it, stop
        at the first page that brings nothing new."""
        found: dict[Any, dict] = {}
        page = 1
        while True:
            r = self._send("GET", path, params={"page": page, "per_page": 50})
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
    def get_project_tasks(self, project_id: int, include_done: bool = False) -> list[dict]:
        """Every task of a project, via one of its VIEW endpoints (the legacy /projects/{id}/tasks
        is unreliable in Vikunja 2.x). Without include_done, done tasks may or may not be included."""
        views = self._request("GET", f"/projects/{project_id}/views") or []
        view_id = _pick_view(views, project_id, include_done)
        return self._get_all(f"/projects/{project_id}/views/{view_id}/tasks")

    def get_task(self, task_id: int) -> dict:
        return self._request("GET", f"/tasks/{task_id}")

    # --- labels (global; create-if-missing, then attach) ---------------------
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
    ) -> dict:
        check_priority(priority)
        body: dict[str, Any] = {"title": title}
        if description:
            body["description"] = to_vk_html(description)
        if priority is not None:
            body["priority"] = priority
        due_rfc = to_vk_date(due)
        if due_rfc:
            body["due_date"] = due_rfc
        # Vikunja IGNORES `labels` in the create body, so they must be attached afterwards —
        # which means the create response predates them and always shows labels: []. Re-read
        # once so the caller sees what is actually on the task.
        task = self._request("PUT", f"/projects/{project_id}/tasks", json=body)
        if labels:
            tid = int(task["id"])
            self._attach_labels(tid, labels)
            task = self.get_task(tid)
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
    ) -> dict:
        """Read-modify-write: only provided fields change. ``description=""`` clears the
        description; ``due=""`` clears the due date.

        ``description_append`` grows the description instead of replacing it. Vikunja has no
        append endpoint, so this is the same read-modify-write: the chunk is converted to HTML
        and concatenated onto the stored HTML, which is left as-is (never re-converted). It
        exists so a caller can build a description too large to send in one call — each chunk
        costs only its own size, even though the whole description is re-sent to Vikunja."""
        check_priority(priority)
        if description is not _UNSET and description_append is not _UNSET:
            raise VikunjaError(
                "pass description or description_append, not both — the first replaces the "
                "description, the second grows it, and together they are ambiguous."
            )
        task = self.get_task(task_id)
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
        if due is not _UNSET:
            task["due_date"] = to_vk_date(due)  # "" -> None -> clears
        result = self._request("POST", f"/tasks/{task_id}", json=task)
        if labels:
            self._attach_labels(task_id, labels)
            result = self.get_task(task_id)  # same reason as add_task: the POST predates the attach
        return result

    def set_done(self, task_id: int, done: bool) -> dict:
        task = self.get_task(task_id)
        task["done"] = done
        return self._request("POST", f"/tasks/{task_id}", json=task)

    # --- readiness probe -----------------------------------------------------
    def probe(self, project: int | str | None) -> dict:
        """Resolve the project and do a task READ (same calls `list` makes) to prove access."""
        pid = self.resolve_project_id(project)
        views = self._request("GET", f"/projects/{pid}/views") or []
        if views:
            vid = views[0].get("id")
            if vid is not None:
                self._request(
                    "GET",
                    f"/projects/{pid}/views/{vid}/tasks",
                    params={"page": 1, "per_page": 1},
                )
        return {"project_id": pid}
