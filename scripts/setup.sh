#!/usr/bin/env bash
# One-time local setup for social-upload-mcp on macOS (Apple Silicon).
#
# What it does:
#   1. checks the host (macOS arm64) and that uv is installed
#   2. fetches the pinned social-auto-upload submodule
#   3. creates .venv with `uv sync`
#   4. installs Playwright's bundled Chromium (used by upstream's TikTok session check)
#   5. checks for Google Chrome and runs `social-upload doctor`
#   6. prints the commands to register the MCP server with Codex and Claude Code
#
# It never registers MCP clients, never edits client config files and never logs in.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${REPO_ROOT}"

say() { printf '==> %s\n' "$*"; }
warn() { printf 'WARNING: %s\n' "$*" >&2; }

say "Repository: ${REPO_ROOT}"

# 1. Host checks
os_name="$(uname -s)"
arch="$(uname -m)"
if [[ "${os_name}" != "Darwin" ]]; then
  warn "This project targets macOS; detected ${os_name}. Continuing anyway."
fi
if [[ "${arch}" != "arm64" ]]; then
  warn "Expected arm64 (Apple Silicon); detected ${arch}. If this is a Rosetta shell, open a native terminal."
fi

if ! command -v uv >/dev/null 2>&1; then
  echo "uv is not installed. Install it with:" >&2
  echo "  brew install uv" >&2
  echo "or see https://docs.astral.sh/uv/getting-started/installation/" >&2
  exit 1
fi
say "uv: $(command -v uv)"

# 2. Upstream submodule
if ! command -v git >/dev/null 2>&1; then
  echo "git is not installed. Install the Xcode command line tools: xcode-select --install" >&2
  exit 1
fi
say "Fetching the social-auto-upload submodule"
git submodule update --init --recursive

# 3. Python environment
say "Creating .venv with uv sync"
uv sync

# 4. Playwright bundled Chromium (upstream TikTok cookie_auth launches it without a Chrome path)
say "Installing Playwright's bundled Chromium"
if ! uv run playwright install chromium; then
  warn "playwright install chromium failed; TikTok session checks will not work until it succeeds."
fi

# 5. Google Chrome and doctor
CHROME_APP="/Applications/Google Chrome.app"
if [[ -d "${CHROME_APP}" ]]; then
  say "Google Chrome: ${CHROME_APP}"
else
  warn "Google Chrome was not found at ${CHROME_APP}."
  echo "  Install Chrome stable from https://www.google.com/chrome/ and move it to /Applications," >&2
  echo "  or set SOCIAL_UPLOAD_CHROME_PATH to the Chrome binary." >&2
fi

say "Running social-upload doctor"
if uv run social-upload doctor; then
  say "doctor reported no errors"
else
  warn "doctor reported errors (see the JSON above). Fix them before publishing."
fi

# 6. Client registration hints
SERVER_BIN="${REPO_ROOT}/.venv/bin/social-upload-mcp"
if [[ ! -x "${SERVER_BIN}" ]]; then
  warn "${SERVER_BIN} is missing; uv sync did not install the project."
fi

cat <<EOF

MCP server command (absolute path):
  ${SERVER_BIN}

Next steps (run them yourself; this script does not change any client config):

1. Log in once per platform and account (opens a Chrome window):
   uv run social-upload login youtube --account default
   uv run social-upload login instagram --account default
   uv run social-upload login tiktok --account default

2. Codex CLI:
   codex mcp add social-upload -- "${SERVER_BIN}"
   Then add these lines under [mcp_servers.social-upload] in ~/.codex/config.toml:
     startup_timeout_sec = 30
     tool_timeout_sec = 1800

3. Claude Code:
   claude mcp add --scope user social-upload -- "${SERVER_BIN}"
   Then set MCP_TOOL_TIMEOUT to 1800000 in ~/.claude/settings.json:
     { "env": { "MCP_TOOL_TIMEOUT": "1800000" } }

See docs/mcp-clients.md for details.
EOF
