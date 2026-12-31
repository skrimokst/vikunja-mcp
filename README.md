# vikunja-mcp

An **MCP server** that exposes tasks in a [Vikunja](https://vikunja.io) instance as typed tools —
list / get / add / update / complete / reopen, plus labels, relations and comments — for Claude Code, Claude Desktop, or any MCP client.
Runs locally over **stdio** (the client launches it as a subprocess). **Write-only — there is no
delete tool, by design.**

The API **token comes only from the session environment** (never a config file) and the **project
is mandatory** (a default via env, or passed per-call).

## Prerequisites

Installation is a couple of `uv` commands — no OS installer, no background service (the MCP client
launches the server on demand). You need three things:

1. **[uv](https://docs.astral.sh/uv/)** — the only hard dependency. It provisions a matching Python
   (`requires-python >=3.11`) and installs the deps (`mcp` 2.x, `httpx`, `truststore`, `markdown-it-py`)
   itself, so a system Python/pip is optional. Install it once:
   ```powershell
   winget install astral-sh.uv          # Windows  (or:  irm https://astral.sh/uv/install.ps1 | iex)
   ```
   ```bash
   curl -LsSf https://astral.sh/uv/install.sh | sh    # Linux / macOS
   ```
2. **An MCP client** to register the server with — Claude Code or Claude Desktop.
3. **A Vikunja `service`-account API token** (scoped minimally: task read/create/update,
   task read-all for listing, label read/create, adding and removing labels on tasks, relation create/delete, and for comments read-all/create/update; to assign users also projects `projectusers`) plus your instance URL. With a **project ID**
   the token needs no 'read all projects' scope. Share the target project with that account.

The first install (`uv tool install` or `uv sync`) needs network access — `uv` fetches a matching
Python and the packages; after that the server runs offline against your instance.

## Install

Two ways, by intent — *use* the server, or *work on* it.

### Use it: install as a standalone tool

`uv tool install` builds the package into an isolated, uv-managed environment and drops a
`vikunja-mcp` launcher on your tool bin dir (`%USERPROFILE%\.local\bin` on Windows, `~/.local/bin`
elsewhere). The source is disposable once installed — this is what keeps the server installed with
**no checkout on the machine**. Run `uv tool update-shell` **once** to add that bin dir to your
user `PATH` (a permanent, user-scope change), then relaunch your shell so it takes effect — after
that the `vikunja-mcp` launcher resolves by name, with no path needed anywhere.

Install from the git remote — `uv` clones to a temp dir, builds, and discards it, so the source
never lands on disk (note the url form is `host/path`, not the `host:path` an SSH remote prints):

```bash
uv tool install git+ssh://git@your-git-host/you/vikunja-mcp.git
uv tool upgrade vikunja-mcp                                        # update later (re-fetches the remote)
```

If your git host's ssh user is not `git` (Gitea may use `gitea`), leave the user out of the url and set
it in `~/.ssh/config`. `uv` appears to drop any other user from the address it saves, so the install
works but a later `uv tool upgrade` logs in with your local username and fails with
`Permission denied (publickey)`. A `Host` alias with `HostName`, `User` and `IdentityFile` does it:

```bash
uv tool install git+ssh://your-alias/you/vikunja-mcp.git
```

Two things to get right when installing/upgrading from the remote:

- **Push first.** The build uses the remote's *committed* state, so `git push` your work before you
  install or upgrade — a run before the push silently builds the *previous* version, not your latest.
- **Release the launcher first.** Before a reinstall/upgrade, make sure nothing is still running the
  server — **quit Claude Desktop** especially, since it keeps the `vikunja-mcp` executable open. A
  running launcher can't be overwritten, and a half-finished reinstall can leave the tool environment
  broken (recover by quitting the holders and re-running the install).

…or from a wheel you build yourself, if you'd rather not reach the remote to install or update:

```bash
uv run python scripts/build_packages.py                           # everything, into dist/ (or just the wheel: uv build)
uv tool install ./dist/vikunja_mcp-<ver>-py3-none-any.whl
uv tool install --reinstall ./dist/vikunja_mcp-<newver>-py3-none-any.whl   # update later
```

Remove it with `uv tool uninstall vikunja-mcp`. Upgrades keep the launcher path stable, so the MCP
registration below never has to change — just relaunch the client.

### Work on it: dev checkout

For hacking on the code, keep the checkout and run out of it — no install, edits take effect live:

```bash
cd vikunja-mcp
uv sync            # creates the venv, provisions Python if needed, installs deps
uv run pytest      # optional: run the client tests
```

## Configure (environment only)

| Setting | Env var | Notes |
| --- | --- | --- |
| Instance URL | `VIKUNJA_URL` | **required**; the http(s) base URL of your instance |
| Default project by **ID** | `VIKUNJA_PROJECT_ID` | optional, preferred; set it **per repo** (below); no `/projects` lookup → minimal token |
| Default project by name | `VIKUNJA_PROJECT` | optional; its name→ID lookup needs 'read all projects' |
| Your username | `VIKUNJA_USERNAME` | optional; whose tasks `next_tasks` falls back to. Unset, Claude asks when it needs it |
| Token | `VIKUNJA_API_TOKEN` | **secret — session env only**, see below |

- **Token — session env only, never persisted.** Set it in the shell/session you launch the MCP
  client from; the server the client spawns inherits it. **Do not put it in `.mcp.json`.** If it's
  missing, `check_connection` (and every write) reports the fix and stops.
  ```powershell
  $env:VIKUNJA_API_TOKEN = Read-Host -AsSecureString "Vikunja API token" | ConvertFrom-SecureString -AsPlainText   # PowerShell 7+
  ```
  ```bash
  read -rs -p "Vikunja API token: " VIKUNJA_API_TOKEN && export VIKUNJA_API_TOKEN   # bash
  read -rs "VIKUNJA_API_TOKEN?Vikunja API token: " && export VIKUNJA_API_TOKEN      # zsh (its -p means coprocess)
  ```
  Each prompts with echo off, so the token never reaches the command line or your shell history.
  A running client captured its environment at launch, so after setting it you must **relaunch** it.
- **Default project** is optional; a tool's `project_id` argument overrides it. Leave it unset if
  you work across **several projects** on this machine — then `check_connection`, `list_tasks` and
  `add_task` take the project per call, and **ask you which project to use** (prefer the numeric id)
  when you haven't said. Set a default only if one project dominates, to skip that prompt.
  The tools that take a `task_id` need no project at all: a task id is
  global and identifies the task on its own.

## Register with an MCP client

Each setting has **one** right home, because each changes at a different rate:

| Setting | Where | Why there |
| --- | --- | --- |
| `VIKUNJA_API_TOKEN` | the **shell** you launch from | secret; never in any file |
| `VIKUNJA_URL` | **user** scope — register the server once | one instance per machine |
| `VIKUNJA_USERNAME` | **user** scope — `~/.claude/settings.json` `env` | you are the same person in every repo |
| `VIKUNJA_PROJECT_ID` | **per repo** — `.claude/settings.json` `env` | differs for every repo |

Register the server once, at user scope, with only the URL. For a standalone-tool install, register
the launcher **by name** — this works because `uv tool update-shell` (above) put its bin dir on
`PATH`; relaunch first if you haven't since. A later `uv tool upgrade` keeps the launcher name, so
this registration never changes on update:

```bash
claude mcp add vikunja --scope user --env VIKUNJA_URL=https://your-vikunja-host -- vikunja-mcp
```

From a dev checkout instead, run it out of the tree — no install needed, but the checkout must stay:

```bash
claude mcp add vikunja --scope user --env VIKUNJA_URL=https://your-vikunja-host -- uv run --directory /abs/path/to/vikunja-mcp vikunja-mcp
```

Then, in **each repo** whose tasks live in a Vikunja project, name that project in
`.claude/settings.json` — Claude Code applies its `env` to the MCP servers it spawns, so this adds
the default *without* redefining the server:

```json
{ "env": { "VIKUNJA_PROJECT_ID": "11" } }
```

Do **not** put `VIKUNJA_PROJECT_ID` at user scope: one machine spans several projects, and a global
default silently sends every repo's tasks to whichever project you named first. Omit it entirely and
the tools ask which project to use — the intended fallback, not a failure. Use
`.claude/settings.local.json` instead if the id shouldn't be committed (it is gitignored).

Prefer a **project-scope [`.mcp.json`](.mcp.json.example)** only if a repo needs a wholly different
server (a second instance, say). Scopes do **not** merge — Claude Code takes the entire entry from
the highest-precedence scope (local → project → user), so a project-scope entry must restate
`command`, `args` and `VIKUNJA_URL`, or it will lose them. **The token is deliberately absent from
that file** — set it in your shell (above).

Then relaunch Claude and run `/mcp` (or `claude mcp list`) to confirm `vikunja` is connected.

### Claude Desktop / cowork — the `.mcpb` bundle

Claude **Desktop** (and **cowork** in *local* mode, which shares Desktop's config) doesn't use
`claude mcp add`; it installs an **MCP bundle**. A ready-to-build manifest lives in
[`packaging/mcpb/`](packaging/mcpb/) — see its README for the full build + install steps. In short:

- Build it with `uv run python scripts/build_packages.py`, which writes `dist/vikunja-mcp.mcpb` and the
  [skill](#skills) zip beside it. It needs Node for Anthropic's official packer.
- Drag it onto **Settings → Desktop app → Extensions → Manage** (**Settings → Extensions** in some versions). It prompts for the URL and token at install; the token
  field is `sensitive`, so Desktop keeps it in the **OS keychain** and injects it at launch. This is
  the one place the token model differs from the CLI — Desktop has no launching shell to inherit it
  from — and it still never touches a config file.
- **cowork remote** can reach neither a LAN instance nor your local launcher, so the bundle only
  works in **local** mode on the machine where the server is installed.

## Verify

Ask Claude to run `check_connection`. Name a project ("check the Vikunja connection for project 7")
and it returns `{ ready: true, url, project, ... }` once a task **read** succeeds — this verifies
exactly the scope `list_tasks`/`add_task` need, using only project-scoped permissions. Run it with
**no** project and it returns `{ ready: true, url, projects: [...] }`, listing the projects the token
can see — handy for discovering which id to pass. That no-project path uses `GET /projects`, so a
token scoped to specific projects gets a `403` there and the result says to pass a `project_id`
instead (not a broken setup). Either way, `{ ready: false, issues: [...] }` names the specific cause
(token / URL / 401 bad-token / 403 missing-scope). Then "list my open Vikunja tasks".

## Tools

| Tool | Does |
| --- | --- |
| `check_connection(project_id?)` | readiness probe. With a project: verifies a task read. Without: lists the projects the token can see (see below) |
| `list_tasks(project_id?, include_done=false, search?, labels?, min_priority?, due_before?, assignee?, limit?)` | open tasks (or all) that meet every condition, sorted open→priority→id, then cut to `limit`. `search="#12"` finds UI number 12 |
| `next_tasks(project_id?, username?)` | what to work on: in progress, then ready to complete (100% but not done), then overdue, then urgent; if none, the user's own tasks. Up to 7, with their latest 2 comments, and the total |
| `get_task(task_id)` | one task, including its description (returned as **markdown** — see below) |
| `add_task(title, project_id?, description?, priority?, due?, labels?, assignees?, start_date?, end_date?, reminders?, repeat_after?, repeat_mode?)` | create (priority 0..5; `due` = `yyyy-MM-dd`; `description` markdown; labels created-if-missing; `assignees` = usernames, or `me`) |
| `update_task(task_id, title?, description?, description_append?, priority?, due?, labels?, remove_labels?, progress?, assignees?, remove_assignees?, start_date?, end_date?, reminders?, repeat_after?, repeat_mode?, move_to_project?)` | change only the passed fields; `labels` adds, `remove_labels` takes off by name, and `assignees` / `remove_assignees` do the same with usernames (or `me`); `progress` is 0..100, rounded down to tens (at least 10 once started); `due=""`/`description=""` clear; `description_append` grows the description (see below); for the rest see "Dates, reminders, repeating" |
| `edit_description(task_id, new_text, old_text?, after?, before?)` | replace one part of the description, leaving the rest untouched (see below) |
| `check_item(task_id, item, checked=true, other_items=0, other_done=0)` | tick one checklist item, leaving the rest of the description untouched, and set the progress from the checkboxes plus any other work |
| `list_labels(search?)` | names of the existing labels, to reuse instead of creating near-duplicates |
| `list_users(project_id?)` | who can see the project, as `{username, name}`: the users its tasks can be assigned to |
| `complete_task(task_id)` / `reopen_task(task_id)` | mark done / not done |
| `add_relation(task_id, kind, other_task_id)` | relate two tasks: `subtask`, `parenttask`, `blocking`, `blocked`, `precedes`, `follows`, `duplicateof`, `duplicates`, `related`. Vikunja adds the inverse |
| `remove_relation(task_id, kind, other_task_id)` | unlink two tasks; both tasks stay |
| `list_comments(task_id)` | a task's comments, oldest first (markdown) |
| `add_comment(task_id, comment)` | add one (markdown), posted as the token's account |
| `edit_comment(task_id, comment_id, comment)` | replace the text of a comment the token's account wrote |

Tasks come back as structured JSON. `list_tasks` and `next_tasks` leave out unset fields. Priority is `0..5`: `0`=Unset `1`=Low `2`=Medium `3`=High
`4`=Urgent `5`=DO NOW.

| Field | Notes |
| --- | --- |
| `id` | **global**; this is what every `task_id` argument takes |
| `index`, `identifier` | the per-project number the UI shows (`26`, `TEST-26`) — display only |
| `url` | the task's page in Vikunja; Claude links to it whenever it names a task |
| `project_id` | which project the task is in; `move_to_project` changes it. The task-id tools take no project, so this is the only way to tell |
| `progress` | percent done, `0`..`100`; writable via `update_task` |
| `title`, `done`, `priority`, `labels` | writable via `add_task`/`update_task` |
| `due` | `yyyy-MM-dd`; `""` when unset |
| `start_date`, `end_date` | RFC3339; `""` when unset; writable, also as `yyyy-MM-dd` |
| `done_at`, `created`, `updated` | RFC3339; `""` when unset |
| `assignees` | **usernames**; writable via `add_task`/`update_task` (see below) |
| `related_tasks` | `{kind: [{id, identifier, url, title, done}]}` — references only; `identifier` is empty for a task in another project |
| `reminders` | `[{reminder, relative_to, relative_period}]`; writable in the same form |
| `repeat_after`, `repeat_mode` | seconds, and `0` from its dates, `1` monthly, `2` from the day it is done; both `0` = does not repeat; writable |
| `description` | `get_task` only — markdown (converted from Vikunja's stored HTML), see above |

Everything above rides in the payload Vikunja already sends, so none of it costs an extra request.
`bucket_id`, `position`, `cover_image_attachment_id` and `reactions` are dropped: kanban/UI state
with nothing in it for a caller. Unset dates arrive as `0001-01-01T00:00:00Z` and are normalized to
`""`, so nothing renders a year-1 timestamp as real.

Only `title`/`description`/`priority`/`due`/`labels`/`progress`/`assignees`, the dates, reminders and repeating, the
project, done and relations are **writable**; the rest are reported as-is.
`assignees` are usernames rather than ids, both ways. Vikunja takes an id, so assigning someone looks it up
in the list of users who can see the project (`GET /projects/{id}/projectusers`). That is the only call that needs
the token's `projectusers` permission: without it, everything else works, unassigning included. `me` stands
for `VIKUNJA_USERNAME`. `related_tasks` is trimmed to references on purpose: Vikunja nests
the *entire* related task, description included, which would put a task's whole body inside every
task linking to it.

**Descriptions: markdown both ways.** Vikunja's description field stores the HTML its WYSIWYG editor
produces — HTML *is* the storage format — but the tools present markdown at both ends.
`add_task`/`update_task` take markdown and convert it to HTML on the way in; `get_task` converts the
stored HTML back to markdown on the way out. So you read and write the same format, and
an agent can read a description, edit it and write it back. Checklists are `- [ ]` / `- [x]` both
ways and become real, tickable checklists in Vikunja. What markdown has no syntax for (user mentions,
underline, highlight, resized images) reads as an HTML tag and survives if left alone. Any other tag is
stored as visible text, so `<Company>` or `List<string>` is not lost; reading shows it as `&lt;Company>`. The known gap
is tables with merged cells or lists inside a cell: `edit_description` refuses to change those, and
it and `description_append` leave them as they are when the change is elsewhere.

**Dates, reminders, repeating.** `reminders` replaces the whole list. Each entry is a time with its UTC offset
(`{"reminder": "2026-07-01T09:00:00+02:00"}`) or relative to a date the task has
(`{"relative_to": "due_date", "relative_period": -3600}`, in seconds). Vikunja silently accepts a reminder that
can never go off, so the server refuses one whose date is missing. `repeat_after=0` stops all repeating, monthly
included. Completing a repeating task opens it again with its dates moved on.

**Moving a task: `move_to_project`** on `update_task`. The task keeps its `id` and gets a new `identifier`. The
token's account needs write access to the target project. Existing assignees stay, even those who can't see it.

**Changing part of a description: `edit_description`.** It finds `old_text` in the markdown that
`get_task` shows, where it must occur exactly once, and puts `new_text` in its place (`""` removes it).
Instead of the text itself, `after` and `before` can mark where it starts and ends; the markers stay, and one
alone reaches to the end or from the start. So `before="---"` replaces everything above the divider line.
Together with `old_text` they narrow down where to look.
Only the top-level blocks the text touches (a paragraph, a list, a table) are converted; every other
block keeps its **stored HTML** to the character.

**Long descriptions: `description_append`.** Neither this server nor Vikunja limits description
length in practice (~1MB round-trips fine). The real ceiling is the *calling agent's* output budget
for a single tool call: the description is text the model has to emit, and an over-long call is
truncated before it reaches this server — so the failure looks like the tool erroring, not Vikunja
rejecting anything. Writing the text to a file first does **not** help; that costs the same tokens.
Instead, send the first part, then grow it:

```text
add_task(title="Report", description="# Report\n\nOpening.")   -> id 42
update_task(42, description_append="## Findings\n\n...")
update_task(42, description_append="## Conclusion\n\n...")
```

Vikunja has no append endpoint, so this is a read-modify-write: the chunk is converted to HTML and
concatenated onto the stored HTML (which is never re-converted). Each call costs only its own chunk,
so a description can grow far past what one call could carry. **Split on block boundaries** — each
chunk is converted as standalone markdown, so a chunk cut mid-block (half a code fence, a split
table) converts wrongly and the next chunk cannot repair it.

**Updating Desktop later:**

| What changed | What to do |
| --- | --- |
| the server (tools, fixes) | quit Desktop, `uv tool upgrade vikunja-mcp`, start it again. The extension starts whatever is installed |
| the extension's own settings (`packaging/mcpb/manifest.json`) | install the new `.mcpb`. Rare |
| a skill | delete the uploaded copy and upload the new zip |

## Skills

The server also ships skills: workflow instructions that a client loads only when they are needed.

| Skill | Does |
| --- | --- |
| `vikunja-tasks` | the day-to-day workflow: picks (and offers to save) the repo's project, checks the connection, lists the backlog, and applies the conventions for finding, adding and updating tasks |

In Claude Code (2.1.331 or later) it appears as `vikunja:vikunja-tasks`; you can also just ask, e.g.
"what's on my backlog?". Claude Code reportedly loads skills only from servers
registered at **user or local scope**, not from a project `.mcp.json`. Clients without skills support
ignore them, and the tools work as before.

**Claude Desktop** runs the same server and tools, but does not appear to load skills from a locally
installed extension: Anthropic documents skills over stdio for Claude Code only, and for connectors in
the chat apps. Upload the skill yourself instead: build
`dist/vikunja-tasks-skill.zip` with `uv run python scripts/build_packages.py`, then in Desktop open **Customize → Skills** (or **Plugins**), select **Add → Upload skill** (or **Upload
plugin**), choose the zip and turn the skill on. Code execution must be enabled in **Settings →
Capabilities**. An uploaded copy doesn't update with the server: when the skill changes, delete it and
upload the new one.

To add one, create `vikunja_mcp/skills/<name>/SKILL.md` with `name` (matching the folder) and
`description` in its frontmatter.

---

This MCP server was built with [Claude Code](https://claude.com/claude-code).
