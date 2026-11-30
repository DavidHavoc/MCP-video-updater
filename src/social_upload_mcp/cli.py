"""`social-upload` command line interface.

The CLI is not the MCP transport, so its commands print to stdout normally.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Callable, Sequence

from . import __version__
from .config import DEFAULT_ACCOUNT, PLATFORMS, Settings, load_settings, validate_account_name
from .upstream import UpstreamError

Handler = Callable[[argparse.Namespace, Settings], int]


def _print_json(data: object, stream=None) -> None:
    stream = sys.stdout if stream is None else stream
    json.dump(data, stream, indent=2, ensure_ascii=False)
    stream.write("\n")
    stream.flush()


def _account_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--account", default=DEFAULT_ACCOUNT,
        help=f"local account name for the saved session (default: {DEFAULT_ACCOUNT})",
    )


def _stdin_is_tty() -> bool:
    try:
        return sys.stdin is not None and sys.stdin.isatty()
    except (AttributeError, ValueError):
        return False


def cmd_login(args: argparse.Namespace, settings: Settings) -> int:
    if not _stdin_is_tty():
        print(
            "social-upload login is interactive: it opens a visible Chrome window where a person "
            "signs in (passwords, 2FA, captchas). Run it yourself in a terminal, not from an agent "
            "or pipe.",
            file=sys.stderr,
        )
        return 2
    from .sessions import login

    account = validate_account_name(args.account)
    print(f"Opening {args.platform} login for account '{account}'...", file=sys.stderr)
    result = asyncio.run(login(settings, args.platform, account))
    _print_json(result)
    return 0 if result.get("valid") else 1


def cmd_check(args: argparse.Namespace, settings: Settings) -> int:
    from .sessions import check_session

    result = asyncio.run(check_session(settings, args.platform, validate_account_name(args.account)))
    _print_json(result)
    return 0 if result.get("valid") else 1


def cmd_accounts(args: argparse.Namespace, settings: Settings) -> int:
    from .sessions import list_accounts

    _print_json(list_accounts(settings))
    return 0


def cmd_doctor(args: argparse.Namespace, settings: Settings) -> int:
    from .doctor import run_doctor

    report = run_doctor(settings)
    _print_json(report)
    return 0 if report["ok"] else 1


def register_core_commands(subparsers: argparse._SubParsersAction) -> None:
    login_p = subparsers.add_parser(
        "login", help="interactive browser login for one platform account (needs a human)",
    )
    login_p.add_argument("platform", choices=PLATFORMS)
    _account_arg(login_p)
    login_p.set_defaults(handler=cmd_login)

    check_p = subparsers.add_parser("check", help="verify a saved session (headless browser)")
    check_p.add_argument("platform", choices=PLATFORMS)
    _account_arg(check_p)
    check_p.set_defaults(handler=cmd_check)

    accounts_p = subparsers.add_parser("accounts", help="list saved sessions (no browser)")
    accounts_p.set_defaults(handler=cmd_accounts)

    doctor_p = subparsers.add_parser("doctor", help="diagnose the local environment")
    doctor_p.set_defaults(handler=cmd_doctor)


def register_extra_commands(subparsers: argparse._SubParsersAction) -> None:
    """Extension point for commands defined outside the core set (e.g. `serve`, `submissions`).

    Each registered sub-parser must call ``set_defaults(handler=fn)`` where
    ``fn(args, settings) -> int`` returns the process exit code.
    """


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="social-upload",
        description="Log in to and manage local browser sessions for YouTube, Instagram and TikTok publishing.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    subparsers = parser.add_subparsers(dest="command", metavar="COMMAND")
    subparsers.required = True
    register_core_commands(subparsers)
    register_extra_commands(subparsers)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        settings = load_settings()
        return args.handler(args, settings)
    except (ValueError, UpstreamError) as exc:
        _print_json({"error": str(exc), "error_type": type(exc).__name__})
        return 1
    except KeyboardInterrupt:
        print("Interrupted.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
