"""The one-off label merge, against a small in-memory Vikunja."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import httpx
import pytest

from vikunja_mcp.client import VikunjaClient, VikunjaError

_spec = importlib.util.spec_from_file_location(
    "merge_labels", Path(__file__).parents[1] / "scripts" / "merge_duplicate_labels.py"
)
script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(script)


class Fake:
    def __init__(self, *, ignore_attach=False, delete_status=200):
        self.labels = {1: "Bug", 2: "bug", 3: "bug", 4: "ui", 5: "a,b"}
        self.tasks = {10: {1}, 11: {2, 4}, 12: {2}, 13: {3, 2}, 14: {3}}
        self.ignore_attach, self.delete_status, self.writes = ignore_attach, delete_status, []

    def task(self, i):
        return {"id": i, "labels": [{"id": x, "title": self.labels[x]} for x in sorted(self.tasks[i])]}

    def __call__(self, req):
        parts = req.url.path.removeprefix("/api/v1/").split("/")
        if req.method != "GET":
            self.writes.append((req.method, *parts))
        if req.method == "PUT":
            if parts == ["labels"]:
                new = max(self.labels) + 1
                self.labels[new] = json.loads(req.content)["title"]
                return httpx.Response(201, json={"id": new})
            if not self.ignore_attach:
                self.tasks[int(parts[1])].add(json.loads(req.content)["label_id"])
            return httpx.Response(201, json={})
        if req.method == "DELETE":
            if self.delete_status == 200:
                del self.labels[int(parts[1])]
                for has in self.tasks.values():
                    has.discard(int(parts[1]))
            return httpx.Response(self.delete_status, json={})
        if parts == ["projects"]:
            body = [{"id": 7, "title": "p"}, {"id": -2, "title": "saved filter"}]
        elif parts == ["labels"]:
            body = [{"id": i, "title": t} for i, t in self.labels.items()]
        elif parts[0] == "projects":
            assert parts[1] == "7"
            body = [self.task(i) for i in self.tasks]
        else:
            return httpx.Response(200, json=self.task(int(parts[1])))
        return httpx.Response(200, json=body, headers={"x-pagination-total-pages": "1"})


def go(fake, tmp_path, **kwargs):
    c = VikunjaClient("https://vk.test", "tok", transport=httpx.MockTransport(fake))
    return script.run(c, backup_dir=tmp_path, **kwargs)


def test_without_apply_nothing_is_written(tmp_path, capsys):
    fake = Fake()
    assert go(fake, tmp_path, apply=False) == 0
    assert fake.writes == [] and list(tmp_path.iterdir()) == []
    assert "bug: keep 2, delete 2, re-label 2 tasks" in capsys.readouterr().out


def test_merge_leaves_every_task_with_the_same_label_names(tmp_path):
    fake = Fake()
    assert go(fake, tmp_path, apply=True) == 0
    assert fake.labels == {2: "bug", 4: "ui", 5: "a,b"}
    assert fake.tasks == {10: {2}, 11: {2, 4}, 12: {2}, 13: {2}, 14: {2}}
    saved = json.loads(next(tmp_path.iterdir()).read_text(encoding="utf-8"))
    assert len(saved["labels"]) == 5 and saved["task_labels"]["10"] == [1]
    assert go(fake, tmp_path, apply=True) == 0  # nothing left to do


def test_nothing_is_deleted_when_a_task_did_not_get_the_label(tmp_path):
    fake = Fake(ignore_attach=True)
    assert go(fake, tmp_path, apply=True) == 1
    assert not [w for w in fake.writes if w[0] == "DELETE"]


def test_missing_delete_permission_stops_with_every_label_in_place(tmp_path):
    fake = Fake(delete_status=401)
    with pytest.raises(VikunjaError):
        go(fake, tmp_path, apply=True)
    assert len([w for w in fake.writes if w[0] == "DELETE"]) == 1
    assert len(fake.labels) == 5 and all({1, 2, 3} & has for has in fake.tasks.values())


def test_only_limits_it_to_one_name(tmp_path):
    fake = Fake()
    assert go(fake, tmp_path, apply=True, only="ui") == 0
    assert fake.writes == []


def names(fake):
    return {i: sorted(fake.labels[x].lower() for x in has) for i, has in fake.tasks.items()}


def test_split_uses_the_kept_label_and_creates_a_missing_one_once(tmp_path):
    fake = Fake()
    fake.labels |= {5: "bug,infra", 6: "infra, ui"}
    fake.tasks |= {14: {3, 5}, 15: {5}, 16: {6}}
    assert go(fake, tmp_path, apply=True, split_commas=True) == 0
    assert sorted(fake.labels.values()) == ["bug", "infra", "ui"]
    assert names(fake)[14] == names(fake)[15] == ["bug", "infra"] and names(fake)[16] == ["infra", "ui"]


def test_split_after_the_merge_has_already_run(tmp_path):
    fake = Fake()
    fake.tasks[14] = {5}
    assert go(fake, tmp_path, apply=True) == 0
    assert "a,b" in fake.labels.values()  # left alone without the option
    assert go(fake, tmp_path, apply=True, split_commas=True) == 0
    assert names(fake)[14] == ["a", "b"] and "a,b" not in fake.labels.values()


def test_split_deletes_nothing_when_a_label_did_not_stick(tmp_path):
    fake = Fake(ignore_attach=True)
    fake.tasks = {14: {5}}
    fake.labels = {4: "a", 5: "a,b", 6: "b"}
    assert go(fake, tmp_path, apply=True, split_commas=True) == 1
    assert fake.labels[5] == "a,b"


def test_split_can_use_an_existing_label_for_a_variant(tmp_path):
    fake = Fake()
    fake.labels[5] = "bugs,ui"
    fake.tasks[14] = {5}
    assert go(fake, tmp_path, apply=True, split_commas=True, use={"bugs": "bug"}) == 0
    assert names(fake)[14] == ["bug", "ui"] and sorted(fake.labels.values()) == ["bug", "ui"]
