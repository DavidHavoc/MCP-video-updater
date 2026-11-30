# Verification and retries: the safety contract

Publishing is public and cannot be undone by this tool. A second submission of the same video
creates a duplicate public post. The design therefore follows one rule:

**The server never retries a submission, and agents must not retry either.** One publish call
runs the upstream uploader at most once and clicks the platform's submit button at most once.
When the outcome is unclear, the result is `unconfirmed` and a human decides.

## Statuses

| Status | Set when | Blocks the same video again |
| --- | --- | --- |
| `published` | The platform confirmed the post (see below). | yes |
| `unconfirmed` | The submit click happened, or may have happened, and no confirmation was seen. | yes |
| `failed` | An error happened before any submit click. | no |
| `rejected` | Nothing started (input, missing session, busy lock, duplicate guard). No journal record. | no |
| `resolved_published` | A human ran `submissions resolve ... --outcome published`. | yes |
| `resolved_not_published` | A human ran `submissions resolve ... --outcome not_published`. | no |

While an attempt runs, its record has `status: null` and `phase` `started` (before the submit
click) or `submitting` (from just before the submit click). Records with any other or unknown
status also block, so the guard errs on the side of not posting.

## Where the submit happens

Each adapter calls `SubmissionTracker.mark_submitting()` immediately before the irreversible
click. That call synchronously rewrites the journal record with `phase: "submitting"` and
`submitted: true`. From then on, any error, timeout, cancellation or crash ends as
`unconfirmed`, never as `failed`.

| Platform | Submit action |
| --- | --- |
| YouTube | The YouTube Studio `#done-button` (Publish) click in upstream `YouTubeVideo.upload`. |
| Instagram | The single Share click inside upstream `InstagramUploader.upload`. The adapter learns about it from upstream's result file (`submission_unknown` is written just before the click). |
| TikTok | The single Post button click in this project's `click_publish` override. |

## What counts as confirmation

### YouTube Shorts

Adapter: `src/social_upload_mcp/platforms/youtube.py`.

1. The `#done-button` click through upstream `_click_if_present(page, "#done-button", 15000)`
   returned true. A second click on that button within the same call is refused.
2. A video id was found, from the first available of:
   - the link in the post-publish dialog (`youtu.be/`, `/shorts/` or `watch?v=`), waited for up
     to 15 s;
   - the `videoId` in the `/youtubei/v1/upload/createvideo` response;
   - the upstream loguru success line that contains the video URL.

Both conditions give `published` with `post_url` `https://www.youtube.com/shorts/<id>`. If the
sources disagree, the first one wins and the disagreement is added to the evidence.

- If `#done-button` was not clickable within 15 s, the result is `unconfirmed`. Upstream only
  logs a warning in this case. The video most likely stays a private draft in YouTube Studio.
- If the button was clicked but no video id was found, the result is `unconfirmed`.
- If upstream raised an error after the click but a video id was found, the result is still
  `published`.
- If upstream raised before the click, the result is `failed`. Upstream may already have uploaded
  the file at that point, so a private draft may remain in YouTube Studio.

`published` means YouTube accepted the publish action. YouTube can still be processing the video,
and it decides on its own whether the video appears as a Short.

### Instagram Reels

Adapter: `src/social_upload_mcp/platforms/instagram.py`. Upstream is used as is.

Upstream `InstagramUploader.upload` clicks Share exactly once and confirms the post through the
`/api/v1/media/configure` response: the owner id must match the logged-in user and the caption
must match. It writes its progress to `artifacts/<submission_id>/instagram-result.json`:
`not_submitted`, then `submission_unknown` immediately before the Share click, then `processing`,
then `published`.

| Upstream outcome | Result |
| --- | --- |
| `upload()` returns status `published` | `published`, `post_url` `https://www.instagram.com/reel/<code>/` |
| raises, result file says `published` (only the later session save failed) | `published` |
| raises, result file says `submission_unknown` or `processing` | `unconfirmed` |
| raises, result file says `not_submitted` or is missing | `failed` |
| returns any status other than `published` | `unconfirmed` |

### TikTok

Adapter: `src/social_upload_mcp/platforms/tiktok.py`. It subclasses upstream `TiktokVideo` and
overrides three methods. Upstream's own `click_publish` re-clicks Post every few seconds until
TikTok redirects, which is an automatic re-submission, so it is replaced.

1. `detect_upload_status`: upstream's wait for the file upload, bounded to 60 % of
   `SOCIAL_UPLOAD_TIMEOUT_SEC` (900 s by default). Running out of time is `failed`.
2. `click_publish`: waits up to 60 s for the Post button to be visible and enabled (otherwise
   `failed`), journals `submitting`, clicks Post once, then polls once per second for up to 180 s
   for the browser to reach `https://www.tiktok.com/tiktokstudio/content`. If TikTok shows its
   "Continue to post?" dialog, "Post now" is clicked at most once. The redirect is the
   confirmation. No redirect within 180 s is `unconfirmed`.
3. `get_last_video_id`: reads the newest row of the TikTok Studio content table and takes its
   video URL only if the row text contains the first 30 characters of the title (case-insensitive,
   whitespace collapsed). Otherwise `post_url` stays `null` and the message is
   "published, URL not found; check TikTok Studio".

Errors raised by upstream after the redirect still give `published`.

## Journal

One JSON file per attempt at `SOCIAL_UPLOAD_HOME/submissions/<submission_id>.json`. The id format
is `YYYYMMDDTHHMMSSZ-<platform>-<8 hex>` (UTC). Files are written atomically (temp file in the same
directory, fsync, rename).

The record is created before the browser starts, rewritten right before the submit click and
rewritten when the call ends. Fields:

| Field | Meaning |
| --- | --- |
| `schema` | Record format version (1). |
| `submission_id`, `platform`, `account` | Identity of the attempt. |
| `status` | `null` while running, then a status from the table above. |
| `phase` | `started`, `submitting`, or the final status. |
| `submitted`, `retry_safe`, `post_url`, `post_id`, `verification`, `message`, `warnings`, `caption_preview` | Same as the publish result. |
| `video_path`, `video_sha256` | The resolved file and the SHA-256 of its content. |
| `fingerprint` | SHA-256 of platform, account and `video_sha256`. Key of the duplicate guard. |
| `started_at`, `finished_at` | UTC timestamps. |
| `journal_file`, `artifacts_dir` | Paths of this record and its artifact directory. |
| `history` | List of `{at, phase, note}` entries, one per change. |
| `resolution` | Added by `submissions resolve`: `{outcome, at, note, post_url}`. |

Read it with the `list_submissions` and `get_submission` tools or with
`social-upload submissions list` and `social-upload submissions show <id>`.

## Duplicate guard

Before a new attempt starts, the server hashes the video file and looks for a blocking record with
the same fingerprint: same video content, same platform, same account. Captions are not part of
the fingerprint, so changing the title does not bypass it, and renaming or copying the file does
not either.

A blocking record makes the call `rejected` with `retry_safe: false` and a `blocking_submission`
summary. The same video can still go to a different platform or a different account.

## Publish lock

Only one publish runs at a time per data home. The lock is an exclusive non-blocking `flock` on
`SOCIAL_UPLOAD_HOME/publish.lock`, shared by every server process (for example a Codex session and
a Claude Code session at the same time). A second call while one runs gets `rejected` with
"another publish is in progress" and does not start anything. `submissions resolve` takes the
same lock.

Because the lock is held during every attempt, a record found in phase `started` or `submitting`
while holding the lock belongs to a process that died (crash, kill, client restart). The server
rewrites it to `unconfirmed` and it blocks like any other unconfirmed record. This also applies
to stale `started` records, even though nothing was clicked yet, because the server cannot prove
it.

## Timeouts and cancellation

- `SOCIAL_UPLOAD_TIMEOUT_SEC` (default 1500) bounds the whole adapter run. When it expires, the
  upload is stopped and the result is `failed` if the submit click had not happened and
  `unconfirmed` if it had.
- Internal limits: TikTok upload phase 60 % of the timeout, TikTok Post button 60 s, TikTok
  redirect 180 s, YouTube Publish button 15 s, YouTube dialog link 15 s.
- If the MCP client cancels the call or its tool timeout expires, the server receives a
  cancellation and writes the terminal record the same way (`failed` before the click,
  `unconfirmed` after it). The client may not show this result, which is why the client timeout
  must be longer than `SOCIAL_UPLOAD_TIMEOUT_SEC` (see [mcp-clients.md](mcp-clients.md)).
- If the server process is killed, the record stays in `started` or `submitting` and becomes
  `unconfirmed` on the next publish of the same video, as described above.

## Recovery: human only

When a result is `unconfirmed` (or a call was rejected because of an unconfirmed record):

1. The agent stops and reports the `submission_id` and the `message` to the user. It does not call
   any publish tool for that video and platform account again.
2. A person checks the platform:
   - YouTube: YouTube Studio content list, <https://studio.youtube.com>
   - Instagram: the profile's Reels tab
   - TikTok: TikTok Studio content list, <https://www.tiktok.com/tiktokstudio/content>
3. The person records what they found, in their own terminal:

   ```sh
   # The post exists (optionally with its URL):
   uv run social-upload submissions resolve <submission_id> --outcome published --post-url https://...

   # The post does not exist:
   uv run social-upload submissions resolve <submission_id> --outcome not_published --note "not on profile"
   ```

   The command shows the record, asks the person to type `yes`, takes the publish lock and writes
   `resolved_published` or `resolved_not_published`. It refuses to run without a terminal, so an
   agent cannot run it.
4. Only after `not_published` may the same video be submitted to that account again, and only when
   the user asks for it.

`resolve` works on records with status `unconfirmed`, `published`, `resolved_published` or
`resolved_not_published`. `failed` records never block and do not need resolving.

## Rules for agents

- Call a publish tool once per platform per video, only after the user confirmed the details.
- `published`: report `post_url`.
- `unconfirmed`: stop, report `submission_id`, ask the user to check the platform. Never call again.
- `failed`: fix the cause named in `message`. Call again only if `retry_safe` is `true` and the
  user agrees.
- `rejected`: follow `message`. If `retry_safe` is `false`, do not call again on your own.
- Never run `social-upload login` or `social-upload submissions resolve`; both are for humans.
- Never write a loop or script that calls a publish tool repeatedly.
