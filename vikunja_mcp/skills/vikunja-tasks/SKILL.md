---
name: vikunja-tasks
description: >
  Manage tasks in a Vikunja instance: list, view, add, update, complete and
  re-open them. Use whenever the user wants to see or change Vikunja tasks or
  their project backlog: "add a task", "what's on my backlog", "list open
  tasks", "mark HL-42 done", "reopen HL-42", "set task priority/due date", "add
  a todo", "file these follow-ups", "vikunja". Covers choosing and saving the
  repo's project, checking the connection, and the task conventions.
---

# Vikunja task management

Use this server's tools: `check_connection`, `list_tasks`, `get_task`, `add_task`, `update_task`,
`complete_task`, `reopen_task`. They are **write-only: there is no delete, by design**. If the user
wants a task deleted, say so and point them to the Vikunja UI.

## Startup: run this once per session, before anything else

Go in order and stop at the first blocker; don't retry blindly.

### 1. Resolve the project

`list_tasks` and `add_task` need a project. The other task tools take only a task id. Look in order:

1. A project the user named in this request.
2. `env.VIKUNJA_PROJECT_ID` (preferred) or `env.VIKUNJA_PROJECT` in the repo's
   `.claude/settings.json` or `.claude/settings.local.json`, if you can read files here.
3. The server's own default, which the tools use when you leave `project_id` out.

If there is none, **ask the user; never guess**. `check_connection` without a project lists the
choices when the token allows it. Otherwise ask for the numeric **ID**, the number in the project's
URL (`…/projects/7/…` is `7`).

If you are working in a repo, offer to save the answer so it isn't asked again. Merge it into
`.claude/settings.json` (shared) or `.claude/settings.local.json` (not committed), keeping the
existing settings, and tell the user what you saved:

```json
{ "env": { "VIKUNJA_PROJECT_ID": "7" } }
```

The server reads its environment when it starts, so a saved value applies from the next launch. For
the rest of this session, pass `project_id` on every `list_tasks` and `add_task` call. Never save a
project at user level: one machine often spans several projects.

If the user doesn't use Vikunja in this repo, stop and don't raise it again.

### 2. Check readiness

Call `check_connection`, with the `project_id` if you have one.

- **`ready: true`**: continue. This proves reading only; writing is first tested by a real write.
- **Token missing**: you can't fix this. The server reads the token from the `VIKUNJA_API_TOKEN`
  environment variable when it starts. Give the user the setup command from the error exactly as
  written. If they keep the token in a secret store, such as Windows Credential Manager, macOS
  Keychain or a password manager, they can set the variable from there instead. Either way it has to
  be set in the shell that launches Claude, followed by a relaunch. Never ask them to paste the token
  into the chat or type it on a command line. Then stop and wait.
- **Anything else**: relay the message (URL, expired token, missing scope, or a project not shared
  with the service account) and stop.

### 3. Do what was asked

If the user came with a specific request, do it. Otherwise show the open tasks from `list_tasks` as
the starting view, then follow their direction on count, sorting and filters ("top 5 by priority",
"include done", "only security-labelled").

## Finding a task

Users refer to tasks by the number the Vikunja UI shows, such as `HL-42`, which is a task's
`identifier`. The tools take the global `id`, a **different number**. Find the task in `list_tasks`
by `identifier` (with `include_done=true` to re-open one) and pass its `id`. If the user gives a bare
number, match it to `index` in the project. Never pass a UI number as `task_id`: it changes some
other task.

## Conventions

- **Priority** is `0..5`: `0` Unset, `1` Low, `2` Medium, `3` High, `4` Urgent, `5` DO NOW. In
  Eisenhower terms, `4` and above is "urgent".
- **Due dates** are `yyyy-MM-dd`. `due=""` clears one.
- **Labels** are shared by all projects and created if missing, so a typo makes a new label. Reuse
  the spelling already on the project's tasks. Updates only add labels; removing one is done in the
  UI.
- **Descriptions** are markdown both ways. `list_tasks` leaves them out, so use `get_task` to read
  one. To add to one, use `description_append`; `description` replaces all of it.
- **Updates** change only the fields you pass.
- Never put passwords, tokens or keys in a task.

## Adding several tasks at once

When filing follow-ups from a conversation, notes or a document, mistakes can't be deleted, so:

1. Read the project with `include_done=true` and look for tasks that already cover each item.
2. Draft one task per outcome. Give each a title that starts with a verb and makes sense on its own,
   and a description with the context someone will need later. Set a priority or due date only if the
   source gives one.
3. Show the list, including any matches and new labels, and get a go-ahead before creating.

If `add_task` fails, check `list_tasks` before trying again: the task is created before its labels
are attached, so it may already exist.

## Reporting back

After a write, name each task by `identifier` and title and say what changed, so the user can
confirm it. Use the `id` only if `identifier` is empty.
