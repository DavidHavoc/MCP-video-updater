# Setup on macOS (Apple Silicon)

## Requirements

| Requirement | Why |
| --- | --- |
| macOS on Apple Silicon (arm64) | Target platform. Other systems may work but are not tested. |
| Native arm64 Python 3.11 or 3.12 | `pyproject.toml` requires `>=3.11,<3.13` because upstream social-auto-upload does. `.python-version` selects 3.12. |
| [uv](https://docs.astral.sh/uv/) | Creates `.venv` and installs the pinned dependencies (`brew install uv`). |
| git | Fetches the upstream submodule. |
| Google Chrome stable in `/Applications` | Upstream launches `channel="chrome"` for YouTube and Instagram. TikTok uploads and the TikTok login are pointed at the same Chrome binary. |
| Playwright's bundled Chromium | Upstream's TikTok session check (`cookie_auth`) launches Playwright Chromium without a Chrome path. Install with `uv run playwright install chromium`. |
| ffprobe (optional) | Lets the YouTube adapter warn about landscape videos and videos longer than 180 s (`brew install ffmpeg`). |

### Check that Python is native arm64

A Python that runs under Rosetta reports `x86_64` and installs Intel wheels for the browser
libraries. Check the interpreter that uv uses:

```sh
uv run python -c 'import platform; print(platform.machine())'
```

It must print `arm64`. If it prints `x86_64`, your terminal or Python runs under Rosetta. Open a
native terminal (in Finder, Get Info on Terminal.app and clear "Open using Rosetta"), then point
uv at a native interpreter, for example `uv python install 3.12` or Homebrew's
`/opt/homebrew/bin/python3.12`, and run `uv sync` again. `social-upload doctor` reports the same
check as its `host` item.

## Install

```sh
git clone --recurse-submodules https://github.com/DavidHavoc/social-upload-mcp.git
cd social-upload-mcp
scripts/setup.sh
```

If you cloned without `--recurse-submodules`, `scripts/setup.sh` runs
`git submodule update --init --recursive` for you. The upstream project is pinned to commit
`ea113097bd14956975129f0008ecccd221d02218` at `vendor/social-auto-upload`.

`scripts/setup.sh` does the following and nothing else:

1. warns if the host is not macOS arm64, and stops if uv or git is missing;
2. `git submodule update --init --recursive`;
3. `uv sync` (creates `.venv` with fastmcp, patchright, playwright and loguru);
4. `uv run playwright install chromium`;
5. checks for `/Applications/Google Chrome.app`;
6. `uv run social-upload doctor`;
7. prints the absolute path of `.venv/bin/social-upload-mcp` and the `codex mcp add` and
   `claude mcp add` commands.

It does not register MCP clients, edit client config files or log in to any platform.

Manual equivalent:

```sh
git submodule update --init --recursive
uv sync
uv run playwright install chromium
uv run social-upload doctor
```

### Browser fallbacks

- If you cannot install Chrome from google.com, `uv run patchright install chrome` installs
  Google Chrome stable through patchright. It still ends up in `/Applications/Google Chrome.app`.
- If Chrome lives somewhere else, set `SOCIAL_UPLOAD_CHROME_PATH` to the binary, for example
  `/Applications/Google Chrome.app/Contents/MacOS/Google Chrome`. This path is used for TikTok
  uploads and the TikTok login. YouTube and Instagram always use the `chrome` channel, which
  Playwright resolves to `/Applications/Google Chrome.app`.
- `uv run playwright install chromium` is needed for the TikTok session check even when Chrome
  is installed.

## macOS permissions

- The first Chrome launch by automation can show a Gatekeeper or "Chrome is being controlled by
  automated test software" notice. This is expected.
- If macOS asks whether Terminal, Codex or Claude Code may control or access other apps, or
  access files in Movies, Desktop or Documents, allow it. The server must be able to read the
  video file you pass, and the MCP client process is what starts the server.
- Uploads open visible Chrome windows by default (`SOCIAL_UPLOAD_HEADLESS=0`). Do not close them
  while a publish is running. Closing the window during an upload makes the call end as
  `failed` (before the submit click) or `unconfirmed` (after it).

## Data home

Runtime data lives outside the repository in `SOCIAL_UPLOAD_HOME` (default
`~/.social-upload-mcp`). The directory is created with mode 0700 on first use.

| Path | Content |
| --- | --- |
| `sessions/<platform>/<account>.json` | Saved browser sessions (Playwright storage_state), mode 0600. Treat them as passwords. |
| `submissions/<submission_id>.json` | One journal record per publish attempt. |
| `artifacts/<submission_id>/` | Per-attempt files, for example `instagram-result.json`. |
| `logs/` | Upstream loguru log files. |
| `publish.lock` | Lock file that allows one publish at a time. |
| `cookies/` | Created because upstream modules create it at import time. Not used for our sessions. |
| `utils/stealth.min.js` | Symlink to the upstream file, so upstream finds it under its `BASE_DIR`. |
| `.local/instagram-errors/` | Evidence that the upstream Instagram uploader writes when it fails. |

Never commit or share this directory. The repository `.gitignore` also excludes `sessions/` and
`cookies/` in case someone points `SOCIAL_UPLOAD_HOME` into the repository.

## Environment variables

All settings are read by `src/social_upload_mcp/config.py` when a command or tool call runs.

| Variable | Default | Meaning |
| --- | --- | --- |
| `SOCIAL_UPLOAD_HOME` | `~/.social-upload-mcp` | Data home (sessions, journal, artifacts, logs). |
| `SOCIAL_AUTO_UPLOAD_DIR` | `<repo>/vendor/social-auto-upload` | Path to the upstream checkout. Only needed if you keep it somewhere else. |
| `SOCIAL_UPLOAD_HEADLESS` | `0` | `1`, `true` or `yes` runs uploads without a visible window. Headed is the default and is more reliable on these sites. Login always opens a visible window. |
| `SOCIAL_UPLOAD_TIMEOUT_SEC` | `1500` | Hard limit for one publish call, in seconds. Must be a positive integer and must stay below the MCP client tool timeout (1800 s in the examples). |
| `SOCIAL_UPLOAD_CHROME_PATH` | `/Applications/Google Chrome.app/Contents/MacOS/Google Chrome` if it exists, else unset | Chrome binary used for TikTok uploads and the TikTok login. When unset, Playwright's bundled Chromium is used. |
| `SOCIAL_UPLOAD_YT_PROXY` | unset | Proxy for the upstream YouTube uploader (passed as upstream `conf.YT_PROXY`). |
| `SOCIAL_UPLOAD_INSTAGRAM_PROXY` | unset | Proxy for the upstream Instagram uploader and session check. When unset, upstream falls back to its own `SAU_INSTAGRAM_PROXY` variable. |
| `PLAYWRIGHT_BROWSERS_PATH` | `~/Library/Caches/ms-playwright` | Standard Playwright variable. `doctor` looks there for the bundled Chromium. |

For the MCP server, set these in the client config (`env` table in Codex, `env` object in
Claude Code's `.mcp.json`). For the CLI, export them in your shell. Both must use the same
`SOCIAL_UPLOAD_HOME`, otherwise the server will not see the sessions you created with
`social-upload login`.

## Install mode note

`uv sync` installs this project in editable mode, so the package finds the submodule at
`<repo>/vendor/social-auto-upload`. If you install the package any other way (for example a
regular wheel), set `SOCIAL_AUTO_UPLOAD_DIR` to the upstream checkout.

## Next

- Log in to each platform: [login-and-sessions.md](login-and-sessions.md)
- Register the MCP server: [mcp-clients.md](mcp-clients.md)
