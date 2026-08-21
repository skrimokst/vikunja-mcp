# Authentication & token delivery

How the server authenticates to Vikunja, every supported way to get the credential
to it, and what a future OIDC path would require. Companion to the token rules in
[`../CLAUDE.md`](../CLAUDE.md) and the `.mcpb` notes in
[`../packaging/mcpb/README.md`](../packaging/mcpb/README.md).

## The one credential

There is exactly **one** credential type: a **Vikunja API token**, sent as
`Authorization: Bearer <token>` (`vikunja_mcp/client.py`). The client is a plain bearer
wrapper — it does not care what *kind* of bearer token the string is, only that it has one.
So everything below is either **a different way to get that string into the process**, or
(under Future) **a different kind of bearer token to put in it**.

The server reads the token from the process environment (`VIKUNJA_API_TOKEN`) and **nowhere
else** (`vikunja_mcp/config.py`). This is a deliberate invariant — never a file, never
`.mcp.json`, never a CLI flag. Everything here keeps that invariant: something *upstream* is
responsible for populating the env var securely; the server stays a dumb env reader.

## Transport note (why there's no MCP-level auth)

This is a **stdio** server (`mcp.run()` in `vikunja_mcp/server.py`): the client launches it as
a local child process and talks over stdin/stdout. MCP's own OAuth 2.1 auth layer applies only
to **HTTP** transports, so here there is no protocol-level handshake — "authentication" means
nothing more than getting the token into the local process env. (This is also why a
locally-spawned subprocess can't drive a browser OAuth/OIDC flow — see Future.)

## Supported delivery paths (shipped)

| Path | Client | Where the token lives |
|---|---|---|
| **Shell env** (default) | Claude Code CLI | `VIKUNJA_API_TOKEN` exported in the launching shell, inherited by the process |
| **OS keychain via `.mcpb`** | Claude Desktop / cowork-local | `sensitive` `user_config` field → Windows Credential Manager / macOS Keychain / libsecret, injected into `env` at launch |

Both funnel into the same `VIKUNJA_API_TOKEN`. The keychain path is a *delivery mechanism*, not
a second credential. For the shell-env path, prompt for the token rather than typing it inline
(keeps it out of history) — the exact per-shell command is in `TOKEN_SETUP_HELP`
(`vikunja_mcp/config.py`) and reprinted by `vikunja-mcp --token-help`.

## CLI delivery options (work today; no server change)

Any mechanism that lands the value in `VIKUNJA_API_TOKEN` before launch works — the server is
untouched. Ordered best-first for a local dev token.

### 1. Proton Pass CLI — `pass-cli run` (recommended)

Keeps a single source of truth in Proton Pass, and scopes the plaintext to just the Claude
process tree — the parent shell only ever holds a `pass://` **reference**, never the secret.

One-time login (holds a local session; not a per-shell prompt):

    pass-cli login

Then either inline:

    $env:VIKUNJA_URL       = "https://vikunja.example.com"
    $env:VIKUNJA_API_TOKEN = "pass://MyVault/Vikunja/api-token"   # a REFERENCE, not the secret
    pass-cli run -- claude

or via an env-file so nothing is typed each time:

    # vikunja.env
    VIKUNJA_URL=https://vikunja.example.com
    VIKUNJA_API_TOKEN=pass://MyVault/Vikunja/api-token

    pass-cli run --env-file vikunja.env -- claude

`run` resolves the `pass://` references and injects the real values into the **child**
(`claude`) env only; `claude` spawns `vikunja-mcp`, which inherits it. `field-name` in the
reference is case-sensitive. Docs: https://protonpass.github.io/pass-cli/

### 2. Windows Credential Manager (silent, no prompt)

Decrypts via DPAPI as your logged-in user — no interactive gate. Same OS store Claude Desktop
uses via the `.mcpb`, so one consistent store across both clients.

    $env:VIKUNJA_API_TOKEN = (Get-StoredCredential -Target Vikunja).GetNetworkCredential().Password

### 3. PowerShell SecretManagement + SecretStore

    Set-Secret -Name VikunjaToken -Secret (Read-Host -AsSecureString 'Vikunja API token')  # once
    $env:VIKUNJA_API_TOKEN = Get-Secret -Name VikunjaToken -AsPlainText                     # each session

Default `Authentication Password` mode prompts once **per PowerShell process** for a **vault
password** (not Windows Hello), cached for `PasswordTimeout` (default 15 min). `-Authentication
None` removes the prompt (DPAPI/user-account protection only). No backend here uses Windows Hello
unless deliberately wired to the Hello `KeyCredentialManager` API.

## Security properties & caveats (all local-injection options)

- **Scope to Claude:** Claude receives only the resolved value(s) you reference — never your
  Proton session, keys, or other vault items.
- **Scope of the resolver:** `pass-cli` (and any password-manager CLI) is an authenticated client
  and can reach your **whole vault** on demand; it just injects only what you referenced. The
  trust boundary is the signed CLI binary, not a single unlocked item — so guard the `pass-cli`
  login/session.
- **Lifetime:** with `pass-cli run` the plaintext is **absent from the parent shell** (reference
  only) but **present in Claude's + the MCP's env for the whole session** (unavoidable — the MCP
  may call Vikunja at any point). It's gone when the process tree exits; no disk, no history.
- **Same-user ceiling:** env vars protect against *other users*, disk, and shell history — **not**
  against code running as you (on Windows, another of your processes can read Claude's env block
  via the PEB). Every option above shares this ceiling; short of a hardware-isolated signer,
  nothing local avoids it.
- **Hardening that follows:** because the token sits in a live process env, keep it **minimally
  scoped** (project-scoped, no "read all projects" — see `CLAUDE.md`), so a read exposes one
  project's tasks, not the account.

## Deliberately excluded

Per the token rule in `CLAUDE.md`: no plaintext config file, no `.mcp.json` `env` block, no CLI
flag. These are ruled out by design, not merely unimplemented.

A **server-side keychain read** (adding e.g. `keyring` so `config.py` falls back to the OS store
when the env var is unset) is *possible* but dissolves the "one source, env-only" invariant that
keeps `config.py` a clean one-liner, adds a per-platform dependency, and complicates the
missing-token error path. Prefer the upstream-injection options above unless keychain-by-default
across many machines becomes worth that cost.

## Future: OIDC / JWT

Blocked on two things, in order:

1. **Vikunja must support OIDC** (the immediate prerequisite; not yet configured on our instance).
2. **This server needs an HTTP transport.** OIDC is a browser/callback flow a stdio subprocess
   can't drive. Serving it would also be the configuration where an **MCP-level OAuth handshake**
   (client↔server, separate from the Vikunja token) first appears — and would be what lets
   cowork-**remote** reach the server, which it currently can't.

A lighter middle option — **JWT from `POST /api/v1/login`** (username + password, + TOTP) — works
on the existing bearer header (the client would accept a JWT today), but it trades a scoped,
revocable API token for storing a **password** plus a refresh loop for short-lived JWTs. Worse for
this threat model; not worth it while the static API token suffices.
