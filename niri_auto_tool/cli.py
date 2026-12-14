"""Desktop launcher and headless Niri/Waybar client."""

import argparse
import json
import sys
from pathlib import Path

from core.ipc import COMMANDS, request


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="niri-auto-tool")
    group = parser.add_mutually_exclusive_group()
    for command in COMMANDS:
        if command == "share-drop":
            group.add_argument("--share-drop", nargs="+", metavar="PATH")
            continue
        group.add_argument("--" + command, dest="command", action="store_const", const=command)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if args.share_drop:
        args.command = "share-drop"
    if args.json and args.command != "status":
        parser.error("--json requires --status")
    if not args.command:
        from contextlib import ExitStack
        from .rendering import renderer

        from core.config import load_config

        config = load_config()
        with ExitStack() as startup:
            software_webkit = startup.enter_context(renderer(config.performance_profile))
            from ui.window import NiriAutoToolApp

            app = NiriAutoToolApp(software_webkit=software_webkit, config=config)
            # Once the first surface exists, external applications launched
            # by the user should inherit the original process environment.
            app.connect_after("activate", lambda *_: startup.close())
            return app.run([parser.prog])
    try:
        if args.share_drop:
            paths = [str(Path(path).expanduser().resolve()) for path in args.share_drop]
            reply = request("share-drop", args=paths)
        else:
            reply = request(args.command)
    except (OSError, ValueError) as exc:
        print(f"Cannot reach Niri Auto Tool GUI: {exc}", file=sys.stderr)
        return 1
    if "error" in reply:
        print(reply["error"], file=sys.stderr)
        return 1
    if args.command == "status":
        print(json.dumps(reply) if args.json else reply["tooltip"])
    return 0
