---
name: vikunja-tasks
description: >
  Manage tasks in a Vikunja instance: list, view, add, update, complete and
  re-open them. Use whenever the user wants to see or change Vikunja tasks or
  their project backlog: "add a task", "what's next", "what's on my backlog",
  "list open tasks", "mark PROJ-42 done", "reopen PROJ-42", "comment on PROJ-42",
  "set task priority/due date", "add a todo", "file these follow-ups", "vikunja". Covers choosing the
  project, checking the connection, and the task conventions.
---

# Vikunja task management

Use the tools of the Vikunja MCP server (`vikunja-mcp`). **There is no delete, by design**: if the user wants a task deleted, say so and
point them to the Vikunja UI.

## When to use Vikunja

Only when the user asks for something that needs it: managing work ("what's next", "list open tasks",
"add a task", "mark PROJ-42 done") or setting it up ("initialize Vikunja"). Don't call any tool on your
own initiative, such as at the start of a session or because you finished work that isn't a Vikunja
task. Keeping a task up to date while you work on it is part of that request.

## Startup: once per session, at the first such request

Go in order and stop at the first blocker; don't retry blindly.

### 1. Resolve the project

`next_tasks`, `list_tasks` and `add_task` need a project. The other task tools take only a task id. Look in order:

1. A project the user named in this request.
2. `env.VIKUNJA_PROJECT_ID` (preferred) or `env.VIKUNJA_PROJECT` in the repo's
   `.claude/settings.json` or `.claude/settings.local.json`, if you can read files here.
3. The server's own default, which the tools use when you leave `project_id` out.

If there is none, **ask the user; never guess**. `check_connection` without a project lists the
choices when the token allows it. Otherwise ask for the numeric **ID**, the number in the project's
URL (`…/projects/7/…` is `7`).

**In Claude Code**, if you are working in a repo, offer to save the answer so it isn't asked
again. Merge it into `.claude/settings.json` (shared) or `.claude/settings.local.json` (not
committed), keeping the existing settings, and tell the user what you saved:

```json
{ "env": { "VIKUNJA_PROJECT_ID": "7" } }
```

The server reads its environment when it starts, so a saved value applies from the next launch. For
the rest of this conversation, pass `project_id` on every `list_tasks` and `add_task` call. Never
save a project at user level: one machine often spans several projects.

**In Claude Desktop** there are no repo settings: pass `project_id` on every `list_tasks` and
`add_task` call. If the user always works in one Vikunja project, suggest they add its ID to the
instructions of their Claude project.

If the user doesn't use Vikunja for this work, stop and don't raise it again.

### 2. Check readiness

Call `check_connection`, with the `project_id` if you have one.

- **`ready: true`**: continue. This proves reading only; writing is first tested by a real write.
- **Token missing or expired**: you can't fix this. Tell the user where to set it, then stop and
  wait. Never ask them to paste the token into the chat.
  - **Claude Desktop**: in the Vikunja extension's settings (Settings > Desktop app > Extensions >
    Manage, or Settings > Extensions), then restart the
    app. Desktop keeps it in the system's secret store, such as Windows Credential Manager or macOS
    Keychain.
  - **Claude Code**: in the `VIKUNJA_API_TOKEN` environment variable, in the shell that launches
    Claude, followed by a relaunch. Give them the setup command from the error exactly as written. If
    they keep the token in a secret store or password manager, they can set the variable from there
    instead. It should never be typed on a command line.
- **Anything else**: relay the message (URL, missing scope, or a project not shared
  with the service account) and stop.

### 3. Do what was asked

If the request was only to set Vikunja up, say that it is ready and stop. Don't list tasks.

## Showing tasks

When the user asks for tasks without being more specific ("what's next", "list open tasks"), start with
what is started, overdue or urgent:

1. Call `next_tasks`. It returns up to 7 tasks that are in progress, ready to complete, overdue or urgent,
   in that order, each with its latest 2 comments.
2. Show **at most 5**, in the order given: linked `identifier`, title, why it is listed, progress, priority and
   due date. Add a few words from the comments where they matter, above all a blocker.
   For one that is "ready to complete", ask whether to mark it done.
3. If `total` is higher than what you show, say how many more there are, and offer them.
4. If nothing matched, it returns the tasks assigned to the user. If it asks for their username, ask the
   user, and call it again with `username`. Offer to save it: in Claude Code as `VIKUNJA_USERNAME` under
   `env` in `~/.claude/settings.json`; in Claude Desktop they enter it in the extension's settings. It is
   the user's own username, not the token's account.
5. If there is still nothing, say so and offer the other open tasks.

When the user is more specific ("only security", "top 10", "include done"), use the filter and the count
they gave with `list_tasks`. Without a count, pass `limit=7` and show 5 in the same way. There the limit
hides the total, so say "there are more", not how many.

## Finding a task

Users refer to tasks by the number the Vikunja UI shows, such as `PROJ-42`, which is a task's
`identifier`. The tools take the global `id`, a **different number**. Call `list_tasks` with
`search="#42"` (and `include_done=true` if it may be done), check that the `identifier` matches, and
pass its `id`. If the user gives a bare number, match it to `index` in the project. Never pass a UI
number as `task_id`: it changes some other task.

For anything else, let `list_tasks` narrow the list with `search`, `labels`, `min_priority`,
`due_before` or `assignee` instead of reading the whole project. `search` matches an exact phrase, so use one
distinctive word, and try another before saying that a task doesn't exist.

## Conventions

The tools describe their own parameters. These are the choices they leave to you:

- **Urgent** means priority `4` (Urgent) or `5` (DO NOW). Set a priority or due date only if the user or
  the source gives one.
- **Labels**: check `list_labels` first and reuse what is there; a typo makes a new label for every
  project. Say so when you do create one. Deleting a label altogether is done in the UI.
- **Assignees** are usernames. "Assign it to me" is `assignees=["me"]`; if the server doesn't know the
  user's username it says so, and then ask. For anyone else, find the username with `list_users`. Assign
  someone only when the user asks. "Give it to Ana instead" also takes the current assignee off.
- **Reminders**: `reminders` replaces all of them, so repeat the ones to keep. If the user gives a time but
  you don't know their UTC offset, ask.
- **Moving** a task to another project (`move_to_project`) gives it a new `identifier`. Move only when the
  user asks, and name both projects in your report.
- **Comments** are where work is reported; the description states what the work is.
- **Relations**: if the direction isn't clear from the request, ask.
- **Completing** a task follows the project's own workflow. Mark it done only if the user says so, or if
  the project's instructions (`CLAUDE.md` in Claude Code, the project instructions in Claude Desktop)
  say when to. If neither is clear, ask the user to decide for this task, or to give a rule that you
  can offer to write down there.
- Never put passwords, tokens or keys in a task.

## Working on a task

When the user asks you to work on a Vikunja task, keep it up to date without asking:

1. Read it first with `get_task` and `list_comments`.
2. Count the separate items in it: checkboxes, bullet points, paragraphs, anything that is one piece of
   work. A single piece of work counts as one item.
3. Each time you finish an item, update the task:
   - **It has a checkbox:** `check_item`, which also sets the progress. The server counts the checkboxes
     itself. If the task has other work too, pass it every time as `other_items` and `other_done`.
   - **It has none:** `update_task` with `progress`, the share of all items done, checkboxes included: 1 of
     3 is 33. The server does the rounding.
4. Use `add_comment` for results, blockers and significant changes, with enough detail for someone who
   wasn't here. Don't comment on every small step.
5. Change the description only when the work itself changes, such as its scope, and say so in a comment.
   Then work out the progress again. See "Editing a description".

All items done is progress 100, which does not complete the task: the user still decides, see "Completing"
above. Until then `next_tasks` lists it as ready to complete.

## Editing a description

Change only the part that needs it, and leave the user's other text as it is:

- **Change, insert or remove a part:** `edit_description`. Call `get_task` first and copy `old_text` exactly
  from it. If it isn't found, the description may have changed: read it again. If it is found more than
  once, include more of the text around it. For several separate parts, make one call for each.
- **Replace a whole section, or "everything before/after" something:** `edit_description` with `before`
  and/or `after` instead of `old_text`. "Replace what is above the ------ line" is `before="---"`. One
  marker alone reaches to the start or end of the description, so check with `get_task` what that covers.
- **Add to the end:** `update_task` with `description_append`.
- **Tick a checklist item:** `check_item`.
- **Rewrite all of it:** `update_task` with `description`, only when the user wants a rewrite or nearly
  everything changes. Vikunja keeps no old copy.

Tables with merged cells, or with lists in a cell, can't be edited here: the user can do it in Vikunja.

## Adding several tasks at once

When filing follow-ups from a conversation, notes or a document, mistakes can't be deleted, so:

1. For each item, search for a task that already covers it: `list_tasks` with one distinctive word in
   `search`, `include_done=true` and `limit=7`. Try a second word if the first finds nothing.
2. Draft one task per outcome. Give each a title that starts with a verb and makes sense on its own,
   and a description with the context someone will need later.
3. Show the list, including any matches and new labels, and get a go-ahead before creating.

If `add_task` fails, check `list_tasks` before trying again: the task is created before its labels
are attached, so it may already exist.

## Naming tasks

**Every time** you name a task to the user, in lists, reports and running text, give its `identifier` as a
link to its `url`:

- Right: "[PROJ-42](https://vikunja.example.com/tasks/345) Renew the certificates is blocked."
- Wrong: "The certificates task is blocked", "PROJ-42 is blocked", "task 345 is blocked".

Use the `url` the tool returned. Don't build it: the number in it is the global `id`, not the `42`. If you
only know the identifier, find the task first. If `identifier` is empty, link the title. In places that
don't show links, such as a commit message, the identifier alone is enough.

After a write, name each task this way and say what changed, so the user can check it.
