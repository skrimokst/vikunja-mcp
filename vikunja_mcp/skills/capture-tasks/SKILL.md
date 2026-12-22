---
name: capture-tasks
description: Turn a conversation, meeting notes, a document or a brain dump into well-formed Vikunja tasks, checking for duplicates and confirming the list before creating anything. Use when the user wants several tasks captured, or asks to file follow-ups or action items in Vikunja. Not needed for adding one task the user has already spelled out.
---

# Capture tasks into Vikunja

There is no delete tool: a task created by mistake can only be completed or cleaned up by hand in the
Vikunja UI. So settle the list first and create second.

## 1. Settle the project and read what is there

Call `list_tasks` with `include_done=true`, passing `project_id` if the user named a project. If it
says it needs a project, ask which one. `check_connection` with no project lists the choices when the
token allows it. Use the same project for every `add_task` below.

Note the titles, the labels in use, and how existing tasks are phrased.

## 2. Draft the tasks

- Take only work that someone still has to do. Leave out decisions, background and anything finished.
- One outcome per task. Split items that could be finished separately; merge ones that could not.
- **Title**: starts with a verb and makes sense in a list, without the conversation around it.
- **Description** (markdown): the context someone would need weeks from now, such as why it matters,
  what done looks like, and links or file paths. Leave it out if the title says everything.
- **Priority and due date**: set them only when the source states or clearly implies them. Turn
  relative dates into `yyyy-MM-dd`. Otherwise leave them unset; do not invent urgency.
- **Labels**: reuse labels already in the project, spelled the same. An unknown name silently creates
  a new label, so point out any new one in the draft.

Never copy passwords, tokens or keys from the source into a task.

## 3. Check for duplicates

Compare each draft with the existing tasks by meaning, not just wording. `list_tasks` leaves out
descriptions, so use `get_task` when a title looks close.

- **Open match**: propose adding the new details with `update_task(description_append=...)`, or
  skipping it if there is nothing to add.
- **Completed match**: ask whether to reopen it or create a new task.

## 4. Confirm

Show one numbered list of what will be created, updated, reopened and skipped, with any priority, due
date and labels. Name existing tasks by `identifier`. Ask for a go-ahead, and wait for it unless the
user has already said to create the tasks without checking.

## 5. Create

Call `add_task` once per task. If a call fails, do not simply repeat it: the task is created before
its labels are attached, so it may already exist. Check with `list_tasks`, and if it is there, finish
it with `update_task(labels=[...])`.

For a description too long for one call, create the task with the first part and add the rest with
`update_task(description_append=...)`, splitting between paragraphs and never inside a list, table or
code block.

## 6. Report

List each task by `identifier` and title, grouped as created, updated, reopened and skipped. Say
plainly if anything failed.
