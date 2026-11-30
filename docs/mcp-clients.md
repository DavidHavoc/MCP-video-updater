# MCP client setup: Codex CLI and Claude Code

The server is a local stdio MCP server named `social-upload`. Both clients start it as a child
process and talk JSON-RPC over its stdin and stdout. There is no network listener and no
background daemon: the process lives only as long as the client session.

Use the absolute path of the server binary that `uv sync` created:

```
/ABSOLUTE/PATH/TO/MCP-video-updater/.venv/bin/social-upload-mcp
```

`scripts/setup.sh` prints this path and the registration commands below with the path filled in.
`uv run social-upload serve` starts the same server and is useful for manual testing.

## Why the timeout settings matter

One publish call opens Chrome, uploads the video, waits for processing and verifies the post.
That takes several minutes. The server's own limit is `SOCIAL_UPLOAD_TIMEOUT_SEC` (default
1500 s, see [setup-macos.md](setup-macos.md#environment-variables)). The client's tool-call
timeout must be longer than that, so the server always finishes first and returns a real
result. This guide uses 1800 s for both clients.

If the client gives up first, it cancels the call. The server then stops the upload and writes
a terminal journal record:

- if the submit click (Publish, Share or Post) had not happened yet, the record is `failed`;
- if the submit click had already happened, the record is `unconfirmed`, because the post may
  exist on the platform even though nobody saw the confirmation.

An `unconfirmed` record blocks the same video file for that platform account. The agent must not
call the publish tool again: the server would reject it, and a human has to check the platform
and run `social-upload submissions resolve` (see
[verification-and-retries.md](verification-and-retries.md)). Keep `SOCIAL_UPLOAD_TIMEOUT_SEC`
below the client timeout. If you raise one, raise the other too.

## Codex CLI

Register the server (this writes `[mcp_servers.social-upload]` to `~/.codex/config.toml`):

```sh
codex mcp add social-upload -- /ABSOLUTE/PATH/TO/MCP-video-updater/.venv/bin/social-upload-mcp
```

Environment variables can be passed with `--env`, for example:

```sh
codex mcp add social-upload \
  --env SOCIAL_UPLOAD_HOME=/Users/you/.social-upload-mcp \
  -- /ABSOLUTE/PATH/TO/MCP-video-updater/.venv/bin/social-upload-mcp
```

`codex mcp add` does not set timeouts. Open `~/.codex/config.toml` and add the two timeout
lines under the new table:

```toml
[mcp_servers.social-upload]
command = "/ABSOLUTE/PATH/TO/MCP-video-updater/.venv/bin/social-upload-mcp"
args = []
startup_timeout_sec = 30
tool_timeout_sec = 1800
```

Codex defaults are `startup_timeout_sec = 10` and `tool_timeout_sec = 60`. Sixty seconds is far
too short for a video upload. A complete example, including an optional `env` table and a
variant that starts the server through `uv run --directory`, is in
[examples/codex-config.toml](../examples/codex-config.toml).

Verify the registration:

```sh
codex mcp list
codex mcp get social-upload
```

Then start `codex` and ask it to call the `doctor` tool.

To remove it: `codex mcp remove social-upload`.

## Claude Code

Register the server for your user (all projects):

```sh
claude mcp add --scope user social-upload -- /ABSOLUTE/PATH/TO/MCP-video-updater/.venv/bin/social-upload-mcp
```

Other scopes:

- `--scope local` (default): only you, only in the current project.
- `--scope project`: writes a `.mcp.json` file in the current project for everyone who uses it.
  You can also create that file by hand from
  [examples/claude-mcp.json](../examples/claude-mcp.json). Claude Code asks for approval before
  it starts servers from a project `.mcp.json`. This repository does not commit a live
  `.mcp.json`, because the server path is specific to each machine.

Environment variables for the server go in the `env` object of `.mcp.json`, or are passed with
`-e KEY=VALUE` to `claude mcp add`.

### Tool timeout

Claude Code reads the MCP tool-call timeout from the `MCP_TOOL_TIMEOUT` environment variable,
in milliseconds. Set it to 1800000 (30 minutes) in `~/.claude/settings.json`:

```json
{
  "env": {
    "MCP_TOOL_TIMEOUT": "1800000"
  }
}
```

or for a single session:

```sh
MCP_TOOL_TIMEOUT=1800000 claude
```

This variable belongs to the Claude Code process. Putting it in the server's `env` block has no
effect.

Verify the registration:

```sh
claude mcp list
```

Inside Claude Code, run `/mcp` to see the server status and its tools, then ask Claude to call
the `doctor` tool.

To remove it: `claude mcp remove social-upload` (add `--scope user` if you registered it there).

## Agent instructions in this repository

When an agent works inside this repository, it also reads the operating rules from
[AGENTS.md](../AGENTS.md) (Codex) or [CLAUDE.md](../CLAUDE.md) (Claude Code, which imports
AGENTS.md). The server additionally sends a short rule set as MCP `instructions` during the
handshake, so agents in other directories get the same rules.

## Troubleshooting the connection

- The server prints nothing to stdout except JSON-RPC. Logs go to stderr, which the client
  captures in its own logs (for Claude Code, start it with `claude --debug` to see them).
  Upstream uploader logs are also written to `SOCIAL_UPLOAD_HOME/logs/`.
- "Cannot start" or the server shows as failed: run
  `/ABSOLUTE/PATH/TO/MCP-video-updater/.venv/bin/social-upload-mcp` in a terminal. It should
  wait silently for input (press Ctrl-C to stop). An import error means `uv sync` did not run.
- Startup timeout: raise `startup_timeout_sec` (Codex). The server imports only `fastmcp` at
  startup; browser libraries and upstream code load on the first tool call.

More in [troubleshooting.md](troubleshooting.md).
