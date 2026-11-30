# social-upload-mcp

A minimal local MCP server (Python, FastMCP, stdio) and CLI that publish a local video file
immediately to YouTube Shorts, Instagram Reels or TikTok. It drives a real Chrome window with the
browser uploaders of [dreammis/social-auto-upload](https://github.com/dreammis/social-auto-upload),
reuses login sessions stored on your Mac, verifies each result on the platform and returns the post
URL when it can find it. It never retries a submission automatically. It works with the OpenAI
Codex CLI and Claude Code.

## Supported platforms

| Platform | Tool | Upstream module used |
| --- | --- | --- |
| YouTube Shorts | `publish_youtube_short` | `uploader/youtube_uploader/main.py` (`YouTubeVideo`, patchright, Chrome) |
| Instagram Reels | `publish_instagram_reel` | `uploader/meta_uploader/insgraph_uploader/main.py` (`InstagramUploader`, patchright, Chrome) |
| TikTok | `publish_tiktok_video` | `uploader/tk_uploader/main_chrome.py` (`TiktokVideo`, playwright, Chrome) |

Upstream is a git submodule at `vendor/social-auto-upload`, pinned to commit
`ea113097bd14956975129f0008ecccd221d02218`.

## Requirements

- macOS on Apple Silicon (arm64)
- Native arm64 Python 3.11 or 3.12 (uv provides it)
- [uv](https://docs.astral.sh/uv/) (`brew install uv`)
- Google Chrome stable in `/Applications`
- Playwright's bundled Chromium (`uv run playwright install chromium`, done by `scripts/setup.sh`)
- Optional: `ffprobe` (`brew install ffmpeg`) for YouTube Shorts shape and length warnings

Details: [docs/setup-macos.md](docs/setup-macos.md).

## Quickstart

### 1. Install

```sh
git clone --recurse-submodules https://github.com/DavidHavoc/MCP-video-updater.git
cd MCP-video-updater
scripts/setup.sh
```

The script fetches the submodule, runs `uv sync`, installs Playwright Chromium, runs
`social-upload doctor` and prints the absolute server path plus the registration commands. It does
not change any client configuration.

### 2. Log in once per platform

Each command opens a visible Chrome window. Log in there yourself; the session is saved to
`~/.social-upload-mcp/sessions/<platform>/<account>.json`.

```sh
uv run social-upload login youtube   --account default
uv run social-upload login instagram --account default
uv run social-upload login tiktok    --account default
uv run social-upload accounts
```

Details: [docs/login-and-sessions.md](docs/login-and-sessions.md).

### 3. Register with Codex CLI

```sh
codex mcp add social-upload -- /ABSOLUTE/PATH/TO/MCP-video-updater/.venv/bin/social-upload-mcp
```

Then add the timeouts under `[mcp_servers.social-upload]` in `~/.codex/config.toml`:

```toml
startup_timeout_sec = 30
tool_timeout_sec = 1800
```

Codex's default tool timeout is 60 s, which is too short for uploads. Example:
[examples/codex-config.toml](examples/codex-config.toml).

### 4. Register with Claude Code

```sh
claude mcp add --scope user social-upload -- /ABSOLUTE/PATH/TO/MCP-video-updater/.venv/bin/social-upload-mcp
```

Then set the tool timeout (milliseconds) in `~/.claude/settings.json`:

```json
{ "env": { "MCP_TOOL_TIMEOUT": "1800000" } }
```

For a project-scoped setup, use [examples/claude-mcp.json](examples/claude-mcp.json) as `.mcp.json`.
Details for both clients: [docs/mcp-clients.md](docs/mcp-clients.md).

### 5. Ask the agent

> Run the social-upload doctor and check my TikTok session. Then publish
> /Users/me/Movies/run.mp4 to TikTok with the title "Morning run", the description
> "5 km before work." and the hashtags running and fitness. Show me the exact caption and wait for
> my confirmation before publishing.

## Tools

| Tool | Purpose |
| --- | --- |
| `publish_youtube_short` | Publish a video as a public YouTube Short now (`#Shorts` is added) |
| `publish_instagram_reel` | Publish a video as a public Instagram Reel now |
| `publish_tiktok_video` | Publish a video publicly on TikTok now |
| `check_session` | Check that a saved session still works (headless browser) |
| `list_accounts` | List saved sessions |
| `list_submissions` | Recent publish attempts from the local journal |
| `get_submission` | Full journal record of one attempt |
| `doctor` | Diagnose the local setup |

Publish tools take `video_path` (absolute), `title`, `description`, `hashtags` and `account`.
Parameters, limits and the result schema: [docs/tools.md](docs/tools.md).

## Safety

- Publishing is immediate and public. There are no drafts, schedules or privacy options.
- One call is one submission attempt. The server clicks the submit button at most once and never
  retries. Upstream TikTok's re-clicking Post loop is replaced by a single click.
- Every attempt is recorded in a local JSON journal (`~/.social-upload-mcp/submissions/`) before the
  browser starts and again right before the submit click.
- Results are `published`, `unconfirmed`, `failed` or `rejected`. `unconfirmed` means the post may
  exist; the same video is then blocked for that platform account until a person checks the
  platform and runs `social-upload submissions resolve <id> --outcome published|not_published`.
- Only one publish runs at a time.
- Sessions are created only by a person running `social-upload login`. Session files are secrets.

Details: [docs/verification-and-retries.md](docs/verification-and-retries.md).

## Non-goals

No official platform APIs, no scheduler, no database, no dashboard, no background daemon.

## Documentation

- [AGENTS.md](AGENTS.md): operating contract for agents using or changing this project
- [docs/setup-macos.md](docs/setup-macos.md): requirements, install, environment variables
- [docs/login-and-sessions.md](docs/login-and-sessions.md): interactive login and session files
- [docs/mcp-clients.md](docs/mcp-clients.md): Codex CLI and Claude Code setup and timeouts
- [docs/tools.md](docs/tools.md): tools, limits, result schema, CLI reference
- [docs/verification-and-retries.md](docs/verification-and-retries.md): verification and the no-retry contract
- [docs/architecture.md](docs/architecture.md): components and upstream integration
- [docs/troubleshooting.md](docs/troubleshooting.md): common problems and fixes

## Development

```sh
PYTHONPATH=src python3.12 -m unittest discover -s tests -v
# or, after uv sync:
uv run python -m unittest discover -s tests -v
```

## Credits and license

The browser upload code is [dreammis/social-auto-upload](https://github.com/dreammis/social-auto-upload),
used unmodified as a git submodule under its MIT license. This repository does not include a
separate license file; `pyproject.toml` declares the package license as MIT.
