"""One-off maintenance: merge labels that share a name. Not part of the server, and not for agents.

Versions before 0.3.0 read only the first page of labels, so they created a label again when it was
further down. Upgrade every machine first, or an old server goes on making copies.

    uv run python scripts/merge_duplicate_labels.py --url https://vikunja.example.com            # shows the plan
    uv run python scripts/merge_duplicate_labels.py --url https://vikunja.example.com --apply    # does it

Add --split-commas to also split names such as "infra,security", which are several labels saved as one:
every task that has it gets the separate labels, and then the combined one is deleted. If a part is a
variant of a label you already have, name the one to use: --use foundations=foundation

Without --apply it only reads. With it, for each name (ignoring case) it keeps the copy that most
tasks use, puts that one on every task that has another copy, checks that it is there, and only then
deletes the others. It first saves all labels and which tasks have them to a JSON file. It is safe to
run again after a failure.

The token comes from VIKUNJA_API_TOKEN and must see every project that uses the labels: a task it
cannot see would lose its label. It needs these permissions: projects read all; tasks read all and read
one; labels read all; and for --apply, labels delete and adding labels to tasks (labels create too, if
the plan for --split-commas shows a new label). The server's own token
should not have labels delete, so make a temporary one, from the same account: Vikunja lets only the
account that created a label delete it.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

import truststore

from vikunja_mcp.client import VikunjaClient, VikunjaError


def key(label: dict) -> str:
    return str(label.get("title") or "").strip().lower()


def read(c: VikunjaClient) -> tuple[list[dict], dict[int, dict]]:
    """All labels, and all tasks by id, from every project that the token can see."""
    tasks: dict[int, dict] = {}
    projects = c._get_all("/projects", is_archived="true")
    for p in projects:
        if p["id"] > 0:  # negative ids are saved filters
            found = c.get_project_tasks(p["id"], include_done=True)
            print(f"  project {p['id']} {p['title']}: {len(found)} tasks")
            tasks.update((t["id"], t) for t in found)
    return c._get_all("/labels"), tasks


def plan(labels: list[dict], tasks: dict[int, dict]) -> list[dict]:
    """One entry per repeated name: the label to keep, the ones to drop, and the tasks to move."""
    used: dict[int, set[int]] = defaultdict(set)
    for t in tasks.values():
        for x in t.get("labels") or []:
            used[x["id"]].add(t["id"])
    groups: dict[str, list[dict]] = defaultdict(list)
    for label in labels:
        if key(label):
            groups[key(label)].append(label)
    merges = []
    for name, copies in sorted(groups.items()):
        if len(copies) < 2:
            continue
        # Most used first, then one that someone gave a colour or description, then the oldest.
        copies.sort(key=lambda x: (-len(used[x["id"]]), not (x.get("hex_color") or x.get("description")), x["id"]))
        keep, drop = copies[0]["id"], [x["id"] for x in copies[1:]]
        move = set().union(*(used[i] for i in drop)) - used[keep]
        merges.append({"name": name, "keep": keep, "drop": drop, "move": sorted(move)})
    return merges


def plan_splits(
    labels: list[dict], tasks: dict[int, dict], merges: list[dict], use: dict[str, str] | None = None
) -> list[dict]:
    """One entry per label with a comma: its parts, with the id of the label to use, and its tasks."""
    ids = {key(x): x["id"] for x in labels} | {m["name"]: m["keep"] for m in merges}
    splits: dict[str, dict] = {}
    for label in labels:
        name = key(label)
        parts = list(dict.fromkeys((use or {}).get(p.strip(), p.strip()) for p in name.split(",") if p.strip()))
        if "," in name and parts:
            on = [t["id"] for t in tasks.values() if label["id"] in {x["id"] for x in t.get("labels") or []}]
            s = splits.setdefault(name, {"name": name, "parts": {p: ids.get(p) for p in parts}, "drop": [], "move": []})
            s["drop"].append(label["id"])
            s["move"] = sorted({*s["move"], *on})
    return [splits[name] for name in sorted(splits)]


def merge(c: VikunjaClient, m: dict) -> list[str]:
    return replace(c, m["name"], [m["keep"]], m["drop"], m["move"])


def split(c: VikunjaClient, s: dict, created: dict[str, int]) -> list[str]:
    """Carry out one split. ``created`` remembers new labels, so that two splits share them."""
    for name, label_id in s["parts"].items():
        if label_id is None and name not in created:
            created[name] = c._request("PUT", "/labels", json={"title": name})["id"]
    return replace(c, s["name"], [i or created[name] for name, i in s["parts"].items()], s["drop"], s["move"])


def replace(c: VikunjaClient, name: str, put: list[int], drop: list[int], tasks: list[int]) -> list[str]:
    """Put labels on the tasks, then delete others. Returns the problems; deletes nothing unless every
    task has the new labels."""
    lost = []
    for task_id in tasks:
        for label_id in put:
            try:
                c._request("PUT", f"/tasks/{task_id}/labels", json={"label_id": label_id})
            except VikunjaError as e:
                if e.status != 400:  # 400: the task already has it
                    raise
        if not set(put) <= {x["id"] for x in c.get_task(task_id).get("labels") or []}:
            lost.append(task_id)
    if lost:
        return [f"{name}: labels {put} are not all on tasks {lost}, so nothing was deleted"]
    problems = []
    for label_id in drop:
        try:
            c._request("DELETE", f"/labels/{label_id}")
        except VikunjaError as e:
            if e.status == 401:  # the permission is missing, so every other delete would fail too
                raise
            if e.status != 404:
                problems.append(f"{name}: label {label_id} was not deleted: {e}")
    return problems


def run(
    c: VikunjaClient,
    *,
    apply: bool,
    only: str | None = None,
    split_commas: bool = False,
    use: dict[str, str] | None = None,
    backup_dir: Path = Path("."),
) -> int:
    print("Reading projects, tasks and labels...")
    labels, tasks = read(c)
    every_merge = plan(labels, tasks)
    merges = [m for m in every_merge if not only or m["name"] == only.strip().lower()]
    splits = plan_splits(labels, tasks, every_merge, use)
    if split_commas:
        splits = [s for s in splits if not only or s["name"] == only.strip().lower()]
        merges = [m for m in merges if "," not in m["name"]]  # the split takes care of every copy

    print(f"\n{len(labels)} labels, {len(tasks)} tasks. Names to merge: {len(merges)}")
    for m in merges:
        print(f"  {m['name']}: keep {m['keep']}, delete {len(m['drop'])}, re-label {len(m['move'])} tasks")
    if splits and not split_commas:
        names = [s["name"] for s in splits]
        print(f"\nThese names contain a comma and are left alone; --split-commas splits them: {names}")
        splits = []
    if splits:
        print(f"\nNames to split: {len(splits)}")
    for s in splits:
        parts = ", ".join(f"{name} ({i or 'new label'})" for name, i in s["parts"].items())
        print(f"  {s['name']}: into {parts}, delete {len(s['drop'])}, re-label {len(s['move'])} tasks")
    if not merges and not splits:
        return 0
    if not apply:
        print("\nNothing was changed. Add --apply to do this.")
        return 0

    backup = backup_dir / f"label-backup-{datetime.now():%Y%m%d-%H%M%S}.json"
    on_tasks = {i: [x["id"] for x in t["labels"]] for i, t in tasks.items() if t.get("labels")}
    backup.write_text(json.dumps({"labels": labels, "task_labels": on_tasks}, indent=1), encoding="utf-8")
    print(f"\nSaved the current state to {backup.resolve()}")
    problems = []
    for m in merges:
        found = merge(c, m)
        problems += found
        print(f"  {m['name']}: {'has problems' if found else 'merged'}")
    created: dict[str, int] = {}
    for s in splits:
        found = split(c, s, created)
        problems += found
        print(f"  {s['name']}: {'has problems' if found else 'split'}")
    for p in problems:
        print(f"PROBLEM {p}")
    return 1 if problems else 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Merge Vikunja labels that share a name.")
    ap.add_argument("--url", default=os.environ.get("VIKUNJA_URL"), help="default: VIKUNJA_URL")
    ap.add_argument("--apply", action="store_true", help="make the changes; without it, only show them")
    ap.add_argument("--only", metavar="NAME", help="merge just this name, for example to try it out")
    ap.add_argument("--split-commas", action="store_true", help="also split names that contain a comma")
    ap.add_argument("--use", action="append", default=[], metavar="PART=LABEL", help="with --split-commas: use LABEL for PART")
    args = ap.parse_args()
    use = dict(x.lower().split("=", 1) for x in args.use if "=" in x)
    if len(use) != len(args.use) or (use and not args.split_commas):
        ap.error("--use takes PART=LABEL, once per part, and needs --split-commas")
    token = os.environ.get("VIKUNJA_API_TOKEN")
    if not args.url or not token:
        ap.error("needs --url (or VIKUNJA_URL), and VIKUNJA_API_TOKEN in the environment")
    truststore.inject_into_ssl()
    try:
        with VikunjaClient(args.url, token) as c:
            return run(c, apply=args.apply, only=args.only, split_commas=args.split_commas, use=use)
    except VikunjaError as e:
        print(f"STOPPED: {e}\nNo task has lost a label. Fix the cause and run it again.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
