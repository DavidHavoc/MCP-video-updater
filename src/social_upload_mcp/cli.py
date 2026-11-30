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


def cmd_serve(args: argparse.Namespace, settings: Settings) -> int:
    try:
        from .server import main as server_main
    except ImportError as exc:
        print(f"Cannot start the MCP server: {exc}. Run `uv sync` in the repository first.", file=sys.stderr)
        return 1
    server_main()
    return 0


def _positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be 1 or greater")
    return number


def cmd_submissions_list(args: argparse.Namespace, settings: Settings) -> int:
    from .journal import Journal, summary_view

    _print_json([summary_view(r) for r in Journal(settings).list_records(limit=args.limit)])
    return 0


def cmd_submissions_show(args: argparse.Namespace, settings: Settings) -> int:
    from .journal import Journal

    _print_json(Journal(settings).get_record(args.submission_id))
    return 0


def cmd_submissions_resolve(args: argparse.Namespace, settings: Settings) -> int:
    from .journal import Journal, PublishBusyError, publish_lock, summary_view

    if not _stdin_is_tty():
        print(
            "social-upload submissions resolve records a human decision made after checking the "
            "platform. Run it yourself in a terminal, not from an agent or pipe.",
            file=sys.stderr,
        )
        return 2
    journal = Journal(settings)
    record = journal.get_record(args.submission_id)
    _print_json(summary_view(record))
    print(
        f"\nYou are recording that submission {args.submission_id} was {args.outcome.replace('_', ' ')} "
        f"on {record.get('platform')}."
    )
    if args.outcome == "not_published":
        print("This allows the same video to be submitted to this account again.")
    try:
        answer = input("Type 'yes' to confirm: ").strip().lower()
    except EOFError:
        answer = ""
    if answer != "yes":
        print("Not changed.", file=sys.stderr)
        return 1
    try:
        with publish_lock(settings):
            updated = journal.resolve(
                args.submission_id, args.outcome, post_url=args.post_url, note=args.note,
            )
    except PublishBusyError:
        print("A publish is in progress; try again when it has finished.", file=sys.stderr)
        return 1
    _print_json(summary_view(updated))
    return 0


def register_extra_commands(subparsers: argparse._SubParsersAction) -> None:
    """Commands beyond the core set: `serve` and `submissions`.

    Each registered sub-parser must call ``set_defaults(handler=fn)`` where
    ``fn(args, settings) -> int`` returns the process exit code.
    """
    serve_p = subparsers.add_parser("serve", help="run the MCP server over stdio (for Codex / Claude Code)")
    serve_p.set_defaults(handler=cmd_serve)

    sub_p = subparsers.add_parser("submissions", help="inspect or resolve publish attempts in the local journal")
    sub_sp = sub_p.add_subparsers(dest="submissions_command", metavar="ACTION")
    sub_sp.required = True

    list_p = sub_sp.add_parser("list", help="list recent submissions, newest first")
    list_p.add_argument("--limit", type=_positive_int, default=20)
    list_p.set_defaults(handler=cmd_submissions_list)

    show_p = sub_sp.add_parser("show", help="print one full journal record")
    show_p.add_argument("submission_id")
    show_p.set_defaults(handler=cmd_submissions_show)

    resolve_p = sub_sp.add_parser(
        "resolve",
        help="record what a human found on the platform for an unconfirmed submission (interactive)",
    )
    resolve_p.add_argument("submission_id")
    resolve_p.add_argument("--outcome", required=True, choices=("published", "not_published"))
    resolve_p.add_argument("--post-url", default=None, help="post URL when --outcome published")
    resolve_p.add_argument("--note", default=None, help="free-text note stored in the journal history")
    resolve_p.set_defaults(handler=cmd_submissions_resolve)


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
