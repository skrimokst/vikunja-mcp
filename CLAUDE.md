# CLAUDE.md

Guidance for Claude Code working in this repo.

## What this is

`vikunja-mcp` — a local **stdio MCP server** (Python, `mcp` 2.x `MCPServer`) that exposes Vikunja
task operations as typed tools: list / get / add / update / complete / reopen, labels, assignees,
relations and comments, plus `check_connection`. It also serves skills.
**Write-only — there is no delete tool, by design.** This server is the only supported way to reach
Vikunja from Claude.

## Layout

- `vikunja_mcp/config.py` — environment parsing; the API token is read from the process env only.
- `vikunja_mcp/client.py` — `VikunjaClient`: the REST logic (paginated fetch, label
  create-then-attach, read-modify-write updates, date coercion).
- `vikunja_mcp/markup.py` — description conversion: `to_vk_html` markdown→HTML on the way in,
  `from_vk_html` HTML→markdown on the way out, `replace_text` and `set_checkbox` for partial edits.
- `vikunja_mcp/server.py` — `MCPServer` instance, the `@mcp.tool` definitions, `main()`.
- `vikunja_mcp/skills/<name>/SKILL.md` — skills served over MCP (SEP-2640) by the SDK's `Skills`
  extension. `name` in the frontmatter must match the folder; an invalid skill stops the server from
  starting. Rules that must always apply belong in `INSTRUCTIONS`, since a skill loads on demand.
- `tests/` — no live server needed. `test_client.py` (pure functions + `httpx.MockTransport`),
  `test_config.py` (env parsing), `test_server.py` (tool layer + `_fmt_task` shaping).
- `scripts/merge_duplicate_labels.py` — one-off cleanup the operator runs. It deletes labels, so it stays
  outside the server; without `--apply` it only reads.
- `scripts/build_packages.py` — builds the wheel, the `.mcpb` and the skill zips into `dist/`. Run it after a
  version bump; the version is in both `pyproject.toml` and `packaging/mcpb/manifest.json`.
- `packaging/mcpb/` — the Claude Desktop / cowork **MCP bundle** manifest (`.mcpb`). The script builds it with
  Anthropic's official `@anthropic-ai/mcpb` CLI (`mcpb validate` + `mcpb pack`), never a hand-zipped
  archive — `pack` schema-checks the manifest first. The token rides a `sensitive` `user_config`
  field (→ OS keychain), the one client where the shell-env token model doesn't apply.

## Working on it

Provision and run with **uv** (it fetches a matching Python and the deps):

```bash
uv sync
uv run pytest
```

After changing the tools, confirm they still register with valid schemas:

```bash
uv run python -c "import asyncio; from vikunja_mcp import server; print([t.name for t in asyncio.run(server.mcp.list_tools())])"
```

## Conventions

- **Token: session env only** (`VIKUNJA_API_TOKEN`) — never a file, never `.mcp.json`. The server
  reads it from the process environment inherited from the shell that launched the MCP client.
- **Config via env**: `VIKUNJA_URL` (required http(s) base URL), and an *optional* default project
  via `VIKUNJA_PROJECT_ID` (preferred) or `VIKUNJA_PROJECT`. Assume there is **no default** — one
  machine often spans several projects — so `next_tasks`, `list_tasks` and `add_task` take a `project_id` that
  overrides the default, and error asking the user to name a project when neither exists.
  `check_connection`'s `project_id` is **optional**: with one it does a task read against it; with
  none it lists the projects the token can see (see minimal-scope below). The task-id tools
  (`get`/`update`/`complete`/`reopen`) hit `/tasks/{id}`, which is global: they take no project to find the
  task, and must not grow one. `update_task`'s `move_to_project` is where the task goes, not where it is.
- **Minimal token scope**: the *task* tools must all work with a project-scoped token. Never add a
  code path in `list_tasks`/`add_task`/the task-id tools that needs 'read all projects'
  (`GET /projects`). There are exactly **two** sanctioned uses of that scope, both outside the task
  tools: the name→id lookup in `resolve_project_id` (why `VIKUNJA_PROJECT_ID` is preferred over the
  name), and `check_connection`'s no-project discovery path (`list_projects`). Both degrade
  gracefully — a token without the scope gets a 403 there and `check_connection` says "pass a
  project_id instead", so the minimal-token setup still works everywhere that matters.
- **Descriptions: markdown in BOTH directions.** Vikunja's `description` field stores the HTML its
  WYSIWYG editor produces — that is the storage format — but the tools present markdown at the
  boundary in both directions: `to_vk_html` converts markdown→HTML on writes, `from_vk_html`
  converts the stored HTML→markdown on reads (`get_task`). The docstrings must keep saying "markdown
  both ways". **Whatever reading drops, the next write deletes**, so anything the editor can produce
  must survive `to_vk_html(from_vk_html(x))`: add a case to `tests/test_markup.py` for new markup.
  Checklists use the editor's own `data-checked` markup. The known gap is tables with merged cells or
  lists in a cell. Keep `update_task`'s append on the **raw stored HTML** (never re-read through
  `from_vk_html`), so appends stay exact regardless of read-side conversion.
- **Tags in markdown are text**, except the ones `from_vk_html` writes itself (`_literal_tags` in `markup.py`):
  anything else, such as `<SMBs>` or `List<string>`, would be stored as an unknown tag and lost. When reading
  starts to keep another tag, add it there too.
- **`check_item` edits the raw stored HTML** (`set_checkbox` in `markup.py`), never a converted copy: every
  character outside that one checkbox must stay as it was.
- **`edit_description` converts only the top-level blocks it touches** (`replace_text` in `markup.py`); the
  others keep their raw stored HTML. It matches on the blocks' markdown joined by blank lines, which must equal
  what `get_task` shows: `test_blocks_join_to_what_get_task_shows` guards that.
- **Never list tasks through a view.** A view's own filter always applies, so tasks go missing silently.
  `/projects/{id}/tasks` was once avoided as returning a partial subset; checked on 2.9.1, it is complete.
- **The Vikunja test project is always id 11**: live checks may create and change anything there. Never use any
  other Vikunja project, not even to read or as the target of a move; what needs a second project is not tested live.
- **Only when asked**: nothing calls Vikunja on its own initiative, but a task the user asked to work on is
  kept up to date without asking (progress, comments). Completing needs the user's word or a project rule.
- **Nothing personal in the repo**: it is mirrored to GitHub as a public project, so every push publishes. No names of the operator's other repos, projects, hosts, labels or paths,
  in files or commit messages. Use made-up examples (`PROJ-42`, `vikunja.example.com`).
- **Write-only**: never add a delete tool. The only approved `DELETE` calls unlink: a label from a task
  (`update_task`'s `remove_labels`) and two tasks from each other (`remove_relation`).
- **Assignees go in the task's body**, on create and update: Vikunja replaces the whole list with it, so no
  `DELETE` and no `tasks_assignees` permission are needed. Only looking up a new user needs `projectusers`.
- **Match labels by name, never by id.** Vikunja allows several labels with the same name (versions
  before 0.3.0 created them by mistake), so an id finds only one of the copies.
- **Claude Code and Claude Desktop both count**: skills, `INSTRUCTIONS` and error text must work in
  each. Desktop has no launching shell and no repo settings, so say which app a step is for.
- **Every tool gets `annotations`** (`READ`, `CHANGE` or `OVERWRITE` in `server.py`), so clients can tell
  safe reads from writes.
- **Errors meant for Claude must be `ToolError`s** (`VikunjaError` is one). `mcp` 2.x hides the text of
  any other exception, so "ask the user which project" would never arrive. Direct function calls
  don't show this; test it through `Client`.
- **`mcp` is capped at the minor version** because its skills API is provisional and `uv tool install`
  ignores `uv.lock`. Raise the cap deliberately, after running the tests.
- **Python stays LF** (pinned in `.gitattributes`). Commit `uv.lock` for reproducible installs.

## Git

- **Commit automatically** once a piece of work is complete — no need to ask. Do **not** add a
  `Co-Authored-By` / "Generated with Claude Code" trailer.
- **Anything that reaches the remote is operator-only** — not just push/pull, but `fetch`, `clone`,
  `ls-remote`, and anything that contacts `origin` *indirectly*: `uvx --from git+ssh://…`,
  `uv tool install` from a git URL, any command that clones behind your back. Ask;
  never initiate. Local git (status, log, diff, commit, rebase) is unrestricted.
