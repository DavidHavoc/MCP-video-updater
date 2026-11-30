# AGENTS.md

Operating contract for AI agents (Codex, Claude Code and others) that use or modify this project.
Read it fully before calling a publish tool or changing code.

## What this server does

`social-upload` is a local stdio MCP server. It publishes a local video file immediately and
publicly to YouTube Shorts, Instagram Reels or TikTok by driving a real Chrome window through the
browser uploaders of [dreammis/social-auto-upload](https://github.com/dreammis/social-auto-upload).
It reuses login sessions saved on this machine, verifies the result on the platform and returns the
post URL when it can find it. It never retries a submission.

Tools: `publish_youtube_short`, `publish_instagram_reel`, `publish_tiktok_video`, `check_session`,
`list_accounts`, `list_submissions`, `get_submission`, `doctor`. Reference:
[docs/tools.md](docs/tools.md).

## Preflight

Before the first publish in a session:

1. Call `doctor`. If `ok` is `false`, report the `error` items to the user and stop.
2. Call `check_session` for each platform and account you will publish to.
3. If a session is missing or `valid` is `false`, give the user the `login_command` from the result
   (run from the repository root as `uv run social-upload login <platform> --account <name>`) and
   wait. The user runs it in their own terminal. Never try to log in yourself, never ask for
   passwords or codes, and never automate the login window.

## Confirm before publishing

Publishing is immediate and public. Before calling a publish tool, confirm with the user:

- platform(s) and `account`;
- the absolute `video_path` (relative paths are rejected);
- `title`, `description` and `hashtags` exactly as they will be posted.

Rules:

- One tool call per platform per video. To post the same video on three platforms, make three
  calls, one at a time (only one publish runs at a time).
- A call takes minutes. Let it finish. Do not cancel it and do not start another publish meanwhile.
- Never call a publish tool in a loop or from a script.

## Reading results

Every publish result has `status`, `retry_safe`, `submission_id`, `post_url` and `message`.

| `status` | Meaning | Required agent action |
| --- | --- | --- |
| `published` | The platform confirmed the post. | Report `post_url` to the user. For TikTok it can be `null`: say it was published and the URL must be looked up in TikTok Studio. |
| `unconfirmed` | The submit click happened but no confirmation was seen. The post may exist. | Stop. Report `submission_id` and `message`. Ask the user to check the platform. Never call the publish tool for this video and account again. The user records the outcome with `social-upload submissions resolve`. |
| `failed` | An error happened before any submit click. Nothing was posted. | Explain the cause from `message` and fix it (often an expired session, which needs the user's login). Call again only if `retry_safe` is `true` and the user agrees. |
| `rejected` | Nothing started: invalid input, missing session, another publish in progress, or a duplicate of an earlier published or unconfirmed submission. | Follow `message`. Fix input errors and call again. If `retry_safe` is `false` (busy or duplicate), do not call again on your own. |

`submissions resolve` and `login` are human-only commands. They refuse to run when stdin is not a
terminal. That check is only a guard (a pseudo-terminal passes it); the rule is what binds you. Do
not run them and do not try to work around the check, for example with `script` or a PTY.

Details and the reasons behind these rules:
[docs/verification-and-retries.md](docs/verification-and-retries.md).

## Secrets

Session files in `~/.social-upload-mcp/sessions/` (or `SOCIAL_UPLOAD_HOME/sessions/`) hold login
cookies and are equivalent to passwords. Never read, print, copy, upload, commit or summarize them.
Use `list_accounts` and `check_session`, which only return paths and validity.

## Development guide

### Layout

```
src/social_upload_mcp/     package
  server.py                FastMCP server and tool definitions
  cli.py                   social-upload CLI
  publisher.py             publish flow, status mapping
  journal.py               journal, duplicate guard, publish lock
  models.py                statuses, result fields, adapter errors
  platforms/               youtube.py, instagram.py, tiktok.py adapters
  upstream.py              upstream bridge (conf module, stdout protection)
  sessions.py              session files, check, login
  validation.py            input validation, caption building
  config.py                settings from environment variables
  doctor.py                environment report
tests/                     unittest suite with fake upstream modules (tests/fakes.py, tests/support.py)
vendor/social-auto-upload  upstream submodule, read-only
docs/                      documentation
examples/                  MCP client config examples
scripts/setup.sh           one-time setup
```

Architecture and upstream overrides: [docs/architecture.md](docs/architecture.md).

### Tests

```sh
PYTHONPATH=src python3.12 -m unittest discover -s tests -v   # no dependencies needed
uv run python -m unittest discover -s tests -v               # with the .venv from uv sync
```

Tests that need `fastmcp`, `loguru` or the submodule checkout are skipped when those are missing.
No test opens a real browser.

### Rules for code changes

- Keep imports lazy. Only `server.py` may import a third-party package at module level, and only
  `fastmcp`. Upstream modules, patchright and playwright load on the first tool call through
  `upstream.import_upstream`.
- Never write to stdout in server code. Stdout is the MCP JSON-RPC channel. Use `logging` (stderr)
  and run upstream code inside `upstream.stdout_to_stderr()`.
- Never add retry loops around submit actions. Call `tracker.mark_submitting()` immediately before
  any irreversible click, click at most once, and raise `SubmissionUnconfirmedError` when the
  outcome is unknown after the click.
- Do not edit files under `vendor/social-auto-upload`. Override behaviour in the adapters instead.
- When a tool, parameter, status, environment variable or CLI command changes, update
  `server.py` `INSTRUCTIONS`, [docs/tools.md](docs/tools.md) and the other affected docs in the
  same change.
- Never use official platform APIs, and do not add a scheduler, database, dashboard or background
  daemon. These are explicit non-goals.

## Documentation

- [README.md](README.md): overview and quickstart
- [docs/setup-macos.md](docs/setup-macos.md): requirements, install, environment variables
- [docs/login-and-sessions.md](docs/login-and-sessions.md): interactive login and session files
- [docs/mcp-clients.md](docs/mcp-clients.md): Codex CLI and Claude Code registration and timeouts
- [docs/tools.md](docs/tools.md): tools, parameters, limits, result schema, CLI reference
- [docs/verification-and-retries.md](docs/verification-and-retries.md): safety contract
- [docs/architecture.md](docs/architecture.md): components and upstream integration
- [docs/troubleshooting.md](docs/troubleshooting.md): common problems and fixes
