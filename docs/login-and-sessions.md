# Login and sessions

The server never logs in by itself. A person creates each session once with an interactive
command in their own terminal. The server then reuses the saved session for every upload.

Run the commands from the repository root (`uv run` uses the project's `.venv`). You can also
call `.venv/bin/social-upload` directly.

## Interactive login

```sh
uv run social-upload login youtube   --account <name>
uv run social-upload login instagram --account <name>
uv run social-upload login tiktok    --account <name>
```

`--account` defaults to `default`. Account names are local labels, not platform usernames. They
must be 1 to 64 characters from `A-Z a-z 0-9 _ . -` and start with a letter or digit.

The command refuses to run without a terminal: if stdin is not a TTY (an agent, a pipe, a CI
job) it prints an explanation and exits with code 2. This check is a guard against accidental
use, not a security boundary: a pseudo-terminal (for example `script -q /dev/null ...` on macOS)
passes it. Agents are instructed never to run `login`, with or without such a workaround.
Passwords, two-factor codes and captchas are entered by a person in the browser window. Never type
credentials into a chat with an agent.

When login finishes, the command checks the new session (same check as `social-upload check`)
and prints a JSON result. Exit code 0 means the session is valid.

```json
{
  "platform": "youtube",
  "account": "default",
  "session_file": "/Users/you/.social-upload-mcp/sessions/youtube/default.json",
  "exists": true,
  "valid": true,
  "detail": "Session is valid",
  "login_command": "social-upload login youtube --account default",
  "login": {"success": true, "status": "logged_in", "message": "..."}
}
```

### YouTube

Uses upstream `youtube_setup` from `uploader/youtube_uploader/main.py`.

- First it checks an existing session file headlessly. If it is still valid, no window opens and
  `login.status` is `cookie_valid`.
- Otherwise a visible Google Chrome window opens on YouTube Studio. Sign in to the Google account
  and pick the channel you want to post to.
- Completion is detected when the browser URL contains `/channel/` (YouTube Studio's channel
  dashboard). The command waits up to 10 minutes, then saves the session. If the time runs out,
  `login.status` is `timeout` and nothing is saved.

### Instagram

Uses upstream `instagram_setup` from `uploader/meta_uploader/insgraph_uploader/main.py`.

- An existing valid session is reused without a window (`login.status` is `cookie_valid`).
- Otherwise a visible Google Chrome window opens on the Instagram login page. Log in and complete
  any challenge (code by email or SMS, "save login info" prompts).
- Completion is detected when the Direct inbox link (`a[href^="/direct/inbox/"]`) is visible,
  which only appears after login and challenges are done. The command waits up to 15 minutes.
- Upstream saves a candidate session, re-verifies it in a fresh headless browser (logged in and
  the `ds_user_id` cookie matches) and only then replaces the session file.
- `SOCIAL_UPLOAD_INSTAGRAM_PROXY` (or upstream's `SAU_INSTAGRAM_PROXY`) applies to the login too.

### TikTok

Upstream's `get_tiktok_cookie` relies on the Playwright Inspector (`page.pause()`), so this
project uses its own login in `src/social_upload_mcp/sessions.py`.

- A visible Chrome window always opens on `https://www.tiktok.com/login?lang=en`. It uses
  `SOCIAL_UPLOAD_CHROME_PATH` (Google Chrome by default) or Playwright's bundled Chromium when no
  Chrome path is set.
- Log in with any method TikTok offers.
- Completion is detected when the browser has a `sessionid` cookie for tiktok.com. The command
  polls every 2 seconds for up to 15 minutes, waits 3 more seconds for the remaining cookies, then
  saves the session. Closing the window first gives `login.status` `browser_closed`; running out
  of time gives `timeout`.
- The follow-up check needs Playwright's bundled Chromium (`uv run playwright install chromium`).

## Check a session

```sh
uv run social-upload check youtube --account default
```

This opens a headless browser with the saved session and prints the same JSON as above without
the `login` key. Exit code 0 means valid. The MCP tool `check_session` does the same thing.

What "valid" means per platform:

| Platform | Check |
| --- | --- |
| YouTube | Upstream `cookie_auth`: YouTube Studio opens and the URL contains `/channel/`. |
| Instagram | Upstream `instagram_cookie_auth`: not logged out, and the logged-in user id matches the `ds_user_id` stored in the session file. |
| TikTok | First a local check that the file holds a non-expired tiktok.com `sessionid` cookie, then upstream `cookie_auth`, which opens TikTok Studio upload and looks for the upload form. |

A missing session file returns `exists: false, valid: false` without opening a browser.

## List sessions

```sh
uv run social-upload accounts
```

Prints a JSON list of `{platform, account, path, modified_at, size}` for each saved session. It
does not open a browser and does not read the file contents. The MCP tool `list_accounts`
returns the same list.

## Where sessions live

```
SOCIAL_UPLOAD_HOME/sessions/<platform>/<account>.json
```

`SOCIAL_UPLOAD_HOME` defaults to `~/.social-upload-mcp`. Session directories are mode 0700 and
session files are mode 0600. `social-upload doctor` warns if the modes are wider.

Session files are Playwright storage_state files with the platform's login cookies. Anyone who
has the file is logged in as you. Rules:

- Never commit a session file, never copy it into the repository, never share it.
- Never paste its contents into a chat, an issue or a log. Agents must not read or print it.
- The tools only ever return the path, never the contents.

## When a session expires

Platforms log sessions out after some time, after a password change or when they detect a new
device. Symptoms: `check` returns `valid: false`, or a publish returns `failed` with a message
that names the login command.

Run the login command again for that platform and account:

```sh
uv run social-upload login tiktok --account default
```

YouTube and Instagram open a window only when the saved session no longer passes the check. To
force a fresh login while the old session is still valid (for example to switch to a different
platform account), delete the session file first:

```sh
rm ~/.social-upload-mcp/sessions/youtube/default.json
uv run social-upload login youtube --account default
```

## Multiple accounts

Use a different `--account` name per platform account:

```sh
uv run social-upload login youtube --account brand
uv run social-upload login youtube --account personal
```

Pass the same name as the `account` argument of the publish tools. The duplicate guard is per
platform and account, so the same video can be posted once to each account.

## Same data home for CLI and server

The CLI and the MCP server must use the same `SOCIAL_UPLOAD_HOME`. If you set it in the MCP
client config, export the same value in the terminal where you run `social-upload login`.
