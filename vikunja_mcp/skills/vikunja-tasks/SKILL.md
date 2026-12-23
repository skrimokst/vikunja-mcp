---
name: vikunja-tasks
description: >
  Manage tasks in a Vikunja instance: list, view, add, update, complete and
  re-open them. Use whenever the user wants to see or change Vikunja tasks or
  their project backlog: "add a task", "what's next", "what's on my backlog",
  "list open tasks", "mark HL-42 done", "reopen HL-42", "comment on HL-42",
  "set task priority/due date", "add a todo", "file these follow-ups", "vikunja". Covers choosing the
  project, checking the connection, and the task conventions.
---

# Vikunja task management

Use this server's tools: `check_connection`, `next_tasks`, `list_tasks`, `get_task`, `add_task`, `update_task`,
`complete_task`, `reopen_task`, `list_labels`, `add_relation`, `remove_relation`, `list_comments`, `add_comment`, `edit_comment`. They are **write-only: there is no delete, by design**. If the user
wants a task deleted, say so and point them to the Vikunja UI.

## When to use Vikunja

Only when the user asks for something that needs it: managing work ("what's next", "list open tasks",
"add a task", "mark HL-42 done") or setting it up ("initialize Vikunja"). Don't call any tool on your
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
  - **Claude Desktop**: in the Vikunja extension's settings (Settings > Extensions), then restart the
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
what is in progress, overdue or urgent:

1. Call `next_tasks`. It returns up to 7 tasks that are in progress, overdue or urgent, in that order,
   each with its latest 2 comments.
2. Show **at most 5**, in the order given: `identifier`, title, why it is listed, progress, priority and
   due date. Add a few words from the comments where they matter, above all a blocker.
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

Users refer to tasks by the number the Vikunja UI shows, such as `HL-42`, which is a task's
`identifier`. The tools take the global `id`, a **different number**. Call `list_tasks` with
`search="#42"` (and `include_done=true` if it may be done), check that the `identifier` matches, and
pass its `id`. If the user gives a bare number, match it to `index` in the project. Never pass a UI
number as `task_id`: it changes some other task.

For anything else, let `list_tasks` narrow the list with `search`, `labels`, `min_priority` or
`due_before` instead of reading the whole project. `search` matches an exact phrase, so use one
distinctive word, and try another before saying that a task doesn't exist.

## Conventions

- **Priority** is `0..5`: `0` Unset, `1` Low, `2` Medium, `3` High, `4` Urgent, `5` DO NOW. In
  Eisenhower terms, `4` and above is "urgent".
- **Due dates** are `yyyy-MM-dd`. `due=""` clears one.
- **Labels** are shared by all projects and created if missing, so a typo makes a new label. Check
  `list_labels` and reuse what is there; say so when you do create one. On `update_task`, `labels`
  adds and `remove_labels` takes a label off that task. Deleting a label altogether is done in the
  UI.
- **Descriptions** are markdown both ways. `list_tasks` leaves them out, so use `get_task` to read
  one. To add to one, use `description_append`; `description` replaces all of it.
  Checklists are `- [ ]` and `- [x]`. If a description contains HTML tags, such as a mention, keep
  them as they are when rewriting it.
- **Comments** are where work is reported; the description states what the work is. `get_task` leaves
  them out, so use `list_comments`. `edit_comment` is for correcting one, and works only on comments
  from the server's own account.
- **Relations** (`add_relation`) link existing tasks. With `subtask`, the *other* task becomes the
  subtask; with `blocking`, the first task blocks the other. If the
  direction isn't clear from the request, ask. `remove_relation` unlinks them again.
- **Completing** a task follows the project's own workflow. Mark it done only if the user says so, or if
  the project's instructions (`CLAUDE.md` in Claude Code, the project instructions in Claude Desktop)
  say when to. If neither is clear, ask the user to decide for this task, or to give a rule that you
  can offer to write down there.
- **Updates** change only the fields you pass.
- Never put passwords, tokens or keys in a task.

## Working on a task

When the user asks you to work on a Vikunja task, keep it up to date without asking:

1. Read it first with `get_task` and `list_comments`.
2. Count the separate items in it: checkboxes, bullet points, paragraphs, anything that is one piece of
   work. A single piece of work counts as one item.
3. Each time you finish an item, call `update_task`: tick its checkbox if it has one, and set `progress`
   to the share of items done. 1 of 3 is 33, which is stored as 30.
4. Use `add_comment` for results, blockers and significant changes, with enough detail for someone who
   wasn't here. Don't comment on every small step.
5. Change the description only when the work itself changes, such as its scope, and say so in a comment.
   Then work out the progress again.

All items done is progress 100, which does not complete the task; see "Completing" above.

## Adding several tasks at once

When filing follow-ups from a conversation, notes or a document, mistakes can't be deleted, so:

1. For each item, search for a task that already covers it: `list_tasks` with one distinctive word in
   `search`, `include_done=true` and `limit=7`. Try a second word if the first finds nothing.
2. Draft one task per outcome. Give each a title that starts with a verb and makes sense on its own,
   and a description with the context someone will need later. Set a priority or due date only if the
   source gives one.
3. Show the list, including any matches and new labels, and get a go-ahead before creating.

If `add_task` fails, check `list_tasks` before trying again: the task is created before its labels
are attached, so it may already exist.

## Reporting back

After a write, name each task by `identifier` and title and say what changed, so the user can
confirm it. Use the `id` only if `identifier` is empty.
