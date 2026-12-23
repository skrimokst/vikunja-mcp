"""Build everything that can be installed, into dist/ (gitignored).

    uv run python scripts/build_packages.py

- vikunja_mcp-<version>-py3-none-any.whl (and .tar.gz): the server
- vikunja-mcp.mcpb: the Claude Desktop extension, which starts the installed server
- <skill>-skill.zip: one per skill, to upload in Claude Desktop

Needs uv, and Node for Anthropic's packer (npx downloads it the first time).
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
BUNDLE = ROOT / "packaging" / "mcpb"
SKILLS = ROOT / "vikunja_mcp" / "skills"
MCPB = "@anthropic-ai/mcpb@2.1.2"  # pinned, so that a new release cannot change the build unnoticed


def run(*command: str) -> None:
    program = shutil.which(command[0])  # finds npx.cmd on Windows, which subprocess alone does not
    if not program:
        sys.exit(f"{command[0]} is not installed or not on PATH")
    done = subprocess.run([program, *command[1:]], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if done.returncode:
        sys.exit(f"{' '.join(command)} failed:\n{done.stdout}{done.stderr}")


def check_version() -> str:
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    bundled = json.loads((BUNDLE / "manifest.json").read_text(encoding="utf-8"))["version"]
    if version != bundled:
        sys.exit(f"pyproject.toml says {version}, but packaging/mcpb/manifest.json says {bundled}")
    return version


def build_server(version: str) -> list[Path]:
    run("uv", "build")
    return [DIST / f"vikunja_mcp-{version}-py3-none-any.whl", DIST / f"vikunja_mcp-{version}.tar.gz"]


def build_bundle() -> Path:
    out = DIST / "vikunja-mcp.mcpb"
    # Always the official packer, never a zip made by hand: it checks the manifest first.
    run("npx", "-y", MCPB, "validate", str(BUNDLE / "manifest.json"))
    run("npx", "-y", MCPB, "pack", str(BUNDLE), str(out))
    return out


def build_skill(folder: Path, dist: Path = DIST) -> Path:
    """Zip a skill with its folder at the top level, as Claude's upload requires."""
    out = dist / f"{folder.name}-skill.zip"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for file in sorted(folder.rglob("*")):
            if file.is_file():
                z.write(file, file.relative_to(folder.parent).as_posix())
    return out


def main() -> None:
    version = check_version()
    DIST.mkdir(exist_ok=True)
    built = [*build_server(version), build_bundle()]
    built += [build_skill(f.parent) for f in sorted(SKILLS.glob("*/SKILL.md"))]
    print(f"Built {version}:")
    for path in built:
        print(f"  {path.relative_to(ROOT)}  ({path.stat().st_size / 1024:.1f} KB)")


if __name__ == "__main__":
    main()
