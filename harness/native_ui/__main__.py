"""Foreground local stdio entry point, with trusted startup-only configuration."""

import argparse
import os
import sys
from dataclasses import replace
from pathlib import Path

from harness.native_ui.context import Context
from harness.native_ui.protocol import serve
from harness.native_ui.server import Server


def launcher_owner_opt_in(context):
    marker = os.environ.get("HARNESS_NATIVE_UI_CODEX_OWNER_PROJECT")
    if context.provider != "codex" or not marker:
        return False
    try:
        selected = Path(marker)
        return selected.is_absolute() and selected.resolve(strict=True) == context.project
    except (OSError, ValueError):
        return False


def main():
    parser = argparse.ArgumentParser(description="Harness native MCP Apps review")
    parser.add_argument("--project", required=True)
    parser.add_argument("--db")
    parser.add_argument("--provider", choices=["codex", "claude"])
    parser.add_argument("--in-session", action="store_true")
    parser.add_argument(
        "--app-authority",
        action="store_true",
        help="Enable owner controls only on a host enforcing app-only tool and metadata isolation",
    )
    args = parser.parse_args()
    try:
        context = Context.create(
            args.project,
            args.db,
            provider=args.provider,
            in_session=args.in_session,
            app_authority=args.app_authority,
        )
        if not context.app_authority and launcher_owner_opt_in(context):
            context = replace(context, app_authority=True)
        os.chdir(context.project)
        serve(Server(context))
        return 0
    except (OSError, ValueError):
        print(
            "Harness component could not start with the configured project context.",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
