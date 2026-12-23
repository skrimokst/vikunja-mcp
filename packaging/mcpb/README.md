# Vikunja MCP — Claude Desktop / cowork bundle

`manifest.json` here builds an **[MCP bundle](https://github.com/modelcontextprotocol/mcpb)**
(`.mcpb`) — the one-file install format Claude **Desktop** and **cowork** (local mode) use in place
of the CLI's `claude mcp add`. It is a *thin* wrapper: it launches the `vikunja-mcp` server you
already installed as a standalone tool (`uv tool install …`, see the [top-level README](../../README.md))
and collects the instance URL and API token from the user at install time.

**Why a bundle at all:** Claude Desktop has no launching shell to inherit `VIKUNJA_API_TOKEN` from,
the way the CLI does. The `vikunja_api_token` field is marked `"sensitive": true`, so Desktop stores
it in the OS keychain (Windows Credential Manager / macOS Keychain / libsecret) and injects it into
the server's environment only at launch. The token never lands in a config file — keeping to this
project's token rule on a client that can't use the shell-env approach.

## Build

Prereqs: the `vikunja-mcp` launcher on `PATH` (`uv tool install …`, then `uv tool update-shell`, then
relaunch) and Node, for the official packer.

From the repo root:

```bash
uv run python scripts/build_packages.py     # -> dist/vikunja-mcp.mcpb, next to the wheel and the skill zip
```

`dist/` is gitignored, so nothing built is ever committed. The script runs Anthropic's official
`@anthropic-ai/mcpb` CLI through `npx`: `validate`, then `pack`. **Never zip the bundle by hand**: an
`.mcpb` is just a zip, but the CLI checks the manifest first, so a bad one fails here instead of
installing broken. `.mcpbignore` keeps this directory's `README.md` out of the bundle.

## Install

In Claude Desktop, open **Settings → Desktop app** and select **Manage** next to **Extensions** (some versions
have **Settings → Extensions** instead). Drag the `.mcpb` onto that page (or *Advanced → Install
from file*; unsigned personal bundles are allowed). Enter the URL and token when prompted, then
enable it. **cowork** picks it up in **local** mode, since it shares Desktop's config.

**If nothing happens on Windows:** some Desktop versions ignore the drop, or attach the file to the chat, and
double-clicking a `.mcpb` does not open Desktop. Update Desktop first. If it still fails, open the file
with Desktop's own program, which is reported to bring up the install dialog:

```powershell
$app = (Get-AppxPackage *Claude*).InstallLocation
& "$app\app\claude.exe" (Resolve-Path dist\vikunja-mcp.mcpb).Path   # from the repo root
```

The server also ships a skill; see [Skills](../../README.md#skills) for getting it into Desktop.

Project selection is per call, as everywhere else in this server: name the project in the request
("add this to Vikunja project 11"). No default is baked into the bundle, on purpose — one machine
spans several projects, and a bundle-level default would be a single global one.

## Notes / gotchas

- **`command` is the bare name `vikunja-mcp`**, which resolves only if the tool bin dir is on `PATH`
  (what `uv tool update-shell` sets up). A GUI-launched Desktop inherits the user `PATH`, so this
  works *after* update-shell + a relaunch. If it can't find the launcher, replace `command` with the
  absolute path the installer printed (e.g. `C:\Users\<you>\.local\bin\vikunja-mcp.exe`) before
  packing — but keep the *committed* manifest on the bare name, since an absolute path is
  machine-specific.
- **`server.type` is `binary`** pointing at an external launcher rather than a file inside the bundle.
  This passes `mcpb validate`. If a future Desktop runtime insists a `binary` bundle's `entry_point`
  be bundled, switch to a self-contained Python bundle (vendor the source + deps) — more work, and
  Desktop ships no Python runtime, so it would rely on a system/uv Python being present.
- **cowork remote can't use this.** Remote sessions run in an Anthropic sandbox with neither your
  launcher nor a route to a LAN Vikunja URL. Local mode only; packaging does not change networking.
- Keep `version` in step with `pyproject.toml`.
