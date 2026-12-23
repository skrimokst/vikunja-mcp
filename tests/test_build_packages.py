"""The parts of the package build that need neither uv nor Node."""

from __future__ import annotations

import importlib.util
import zipfile
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "build_packages", Path(__file__).parents[1] / "scripts" / "build_packages.py"
)
build = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build)


def test_bundle_and_package_have_the_same_version():
    assert build.check_version()


def test_skill_zip_has_the_skill_folder_at_the_top(tmp_path):
    folder = build.SKILLS / "vikunja-tasks"
    with zipfile.ZipFile(build.build_skill(folder, tmp_path)) as z:
        assert "vikunja-tasks/SKILL.md" in z.namelist()
        assert z.read("vikunja-tasks/SKILL.md") == (folder / "SKILL.md").read_bytes()
