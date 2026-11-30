# Troubleshooting

Start with:

```sh
uv run social-upload doctor
```

or ask the agent to call the `doctor` tool. The report never opens a browser.

## Doctor items

| Item | Level | Fix |
| --- | --- | --- |
| `host` | warning: not macOS, or macOS `x86_64` | On Apple Silicon `x86_64` means a Rosetta Python. See [Rosetta / x86_64 Python](#rosetta--x86_64-python). |
| `python` | error: not 3.11 or 3.12 | Run `uv sync` and start the server from `.venv` (the `.python-version` file selects 3.12). |
| `upstream` | error: checkout incomplete | `git submodule update --init --recursive` in the repository root, or set `SOCIAL_AUTO_UPLOAD_DIR`. |
| `package:fastmcp`, `package:patchright`, `package:playwright`, `package:loguru` | error: not installed | `uv sync` in the repository root. Make sure the MCP client starts `.venv/bin/social-upload-mcp`, not a system Python. |
| `chrome` | error: Google Chrome not found | Install Chrome stable into `/Applications`, or set `SOCIAL_UPLOAD_CHROME_PATH`. See [Chrome not found](#chrome-not-found). |
| `playwright-chromium` | warning | `uv run playwright install chromium`. Needed by the TikTok session check. |
| `data-home` | warning: missing | Normal before the first login. |
| `data-home` | warning: wrong mode | `chmod 700 ~/.social-upload-mcp` (or your `SOCIAL_UPLOAD_HOME`). |
| `sessions` | warning: no saved sessions | `uv run social-upload login <youtube\|instagram\|tiktok> --account <name>`. |
| `session:<platform>/<account>` | warning: wrong mode | `chmod 600 <path>` as printed. |
| `ffprobe` | info | Optional. `brew install ffmpeg` enables YouTube Shorts shape and length warnings. |
| `codex-timeout`, `claude-timeout` | info | Reminders. See [mcp-clients.md](mcp-clients.md). |

## Session expired or logged out

Symptoms: `check_session` returns `valid: false`; a publish returns `failed` with a message such as
"YouTube session for account 'default' is logged out", "If the session expired, a human must run
`social-upload login ...`", or an upstream error about login.

Fix: the user runs the login command in their own terminal, then `social-upload check`:

```sh
uv run social-upload login youtube --account default
uv run social-upload check youtube --account default
```

A person does this step, not an agent. `social-upload login` refuses to run when stdin is not a
terminal, which stops accidental runs from a pipe or a plain agent tool call; it is a guard, not
an enforcement boundary. Details in [login-and-sessions.md](login-and-sessions.md).

## Chrome not found

YouTube and Instagram launch Chrome through `channel="chrome"`, which resolves to
`/Applications/Google Chrome.app`. TikTok uses `SOCIAL_UPLOAD_CHROME_PATH`, which defaults to
`/Applications/Google Chrome.app/Contents/MacOS/Google Chrome` when that file exists.

- Install Chrome stable from <https://www.google.com/chrome/> and move it to `/Applications`, or
  run `uv run patchright install chrome`.
- Chrome in `~/Applications` is not found by `channel="chrome"`. Move it to `/Applications`.
- Errors like "Executable doesn't exist" for Chromium during a TikTok session check mean the
  bundled Chromium is missing: `uv run playwright install chromium`.

## Rosetta / x86_64 Python

`doctor` reports `host` as `macOS x86_64`, or the browser libraries fail to start with
architecture errors. Check:

```sh
uv run python -c 'import platform; print(platform.machine())'
```

If it prints `x86_64`, open a native terminal (not under Rosetta), remove `.venv`, and run
`uv sync` again with a native interpreter (for example `uv python install 3.12` or
`/opt/homebrew/bin/python3.12`).

## The client timed out

Symptoms: the agent reports a tool timeout after 60 s (Codex default) or similar, while Chrome keeps
working or closes.

- Raise the client timeout: Codex `tool_timeout_sec = 1800`, Claude Code `MCP_TOOL_TIMEOUT=1800000`.
  See [mcp-clients.md](mcp-clients.md).
- Keep `SOCIAL_UPLOAD_TIMEOUT_SEC` (default 1500) below the client timeout.
- Check what happened to the attempt: `uv run social-upload submissions list`. If the record is
  `unconfirmed`, follow the recovery flow in
  [verification-and-retries.md](verification-and-retries.md#recovery-human-only). Do not publish the
  same video again until it is resolved.

## "another publish is in progress"

Only one publish runs at a time per data home, across all MCP clients. The call was rejected and
nothing started. Wait for the other upload to finish (its Chrome window is usually visible), then
call again if the user still wants it.

If no upload is running, the lock is held by a process that is still alive, for example a stuck
server process from an old client session. Quit the MCP clients, or find the process id written in
`SOCIAL_UPLOAD_HOME/publish.lock` and stop that process. The `flock` lock is released automatically
when its process exits.

## Rejected as duplicate or unconfirmed

Message: "This video file was already submitted to <platform> account '<account>' as <id> ...".

The same video content was already published, or an earlier attempt is unconfirmed, on this
platform account. Renaming or copying the file does not change this, because the guard uses the
file's SHA-256.

- If the earlier post exists, there is nothing to do. If it was never resolved, a human can record
  it with `--outcome published`.
- If a human checked the platform and the post does not exist:
  `uv run social-upload submissions resolve <id> --outcome not_published`. After that the video can
  be submitted again.

## YouTube: processing delays and Shorts classification

- `published` means YouTube Studio showed its post-publish dialog ("Video published" or "still
  processing") after the Publish click, and a video id was found. The video can stay in
  "Processing" for a while, and the Shorts URL may show an error until processing ends.
- `unconfirmed` with "'Video published' dialog did not appear": the Publish click happened but
  YouTube did not confirm it. Open the YouTube Studio page named in the message and check the
  video's visibility before anything else.
- Check the first real YouTube publish by hand. The post-publish dialog element names
  (`ytcp-video-share-dialog` and `ytcp-uploads-still-processing-dialog`) come from YouTube
  Studio's markup and have not been tested against live Studio by this project. If that first
  result is `unconfirmed` with the evidence "no 'Video published' dialog within 30 s" while Studio
  shows the video as Public, the names do not match. Then every YouTube publish will come back
  `unconfirmed` (safe, but each one blocks that video until resolved). Record the post with
  `uv run social-upload submissions resolve <id> --outcome published --post-url <url>`, inspect
  the dialog shown after Publish in Chrome DevTools, and update `PUBLISHED_DIALOG_SELECTOR` in
  `src/social_upload_mcp/platforms/youtube.py`.
- YouTube decides on its own whether a video is a Short. It needs a vertical or square video of
  3 minutes (180 s) or less. With `ffprobe` installed the tool warns about landscape and long
  videos; it does not reject them. `#Shorts` is added to the description automatically.
- A `failed` or `unconfirmed` YouTube attempt can leave a private draft in YouTube Studio. Publish
  or delete it there.

## TikTok: UI language and layout changes

- The upstream uploader switches the TikTok UI to English and relies on English labels and
  `data-tt` attributes. A partially translated UI or an A/B test layout can break selectors.
- "TikTok Post button stayed disabled for 60 s" (`failed`): TikTok did not accept the upload, often
  because of a copyright or content check, or the upload did not finish. Look at the Chrome window
  or TikTok Studio drafts.
- `published` with `post_url: null`: TikTok redirected to TikTok Studio but no new row showing the
  caption appeared within 30 s, the newest row was a post that already existed before this
  submission, or the list of existing posts could not be read before the Post click (it did not
  load, or showed no rows within 30 s, which is always the case for an account's first post). The
  `verification.evidence` entries say which. Find the post in TikTok Studio.
- `unconfirmed` after "did not redirect to TikTok Studio content within 180 s": the Post click may
  or may not have worked. Check TikTok Studio before anything else.

## Instagram: challenges and evidence

- Instagram may ask for a security check during login or upload. Complete it in a visible window
  with `social-upload login instagram --account <name>`.
- On failure the upstream uploader writes evidence files to
  `SOCIAL_UPLOAD_HOME/.local/instagram-errors/`. The path of the evidence for one attempt is in its
  journal record (`upstream evidence_dir: ...` in `verification.evidence`).
- Upstream's progress file for each attempt is
  `SOCIAL_UPLOAD_HOME/artifacts/<submission_id>/instagram-result.json`.
- Only `.mp4` and `.mov` files are accepted, the caption is limited to 2200 characters and 30
  hashtags.

## Logs and artifacts

| What | Where |
| --- | --- |
| Upstream loguru log files | `SOCIAL_UPLOAD_HOME/logs/` |
| Server logs | stderr of the server process (captured by the MCP client) |
| Journal records | `SOCIAL_UPLOAD_HOME/submissions/<submission_id>.json` |
| Per-attempt files | `SOCIAL_UPLOAD_HOME/artifacts/<submission_id>/` |
| Instagram error evidence | `SOCIAL_UPLOAD_HOME/.local/instagram-errors/` |

`verification.evidence` in a journal record lists what each step observed. Read it with
`uv run social-upload submissions show <submission_id>`.

## Upstream selectors break

All three uploaders drive the platforms' web UIs. When YouTube, Instagram or TikTok change their
pages, selectors in upstream social-auto-upload can stop working. Typical signs are `failed`
results with timeouts waiting for an element, on an otherwise valid session. Check the upstream
repository for a fix and update the pin as described in
[architecture.md](architecture.md#updating-the-upstream-pin).
