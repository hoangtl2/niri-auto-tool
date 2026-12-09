"""Desktop launcher and headless Niri/Waybar client."""

import argparse
import json
import sys

from core.ipc import COMMANDS, request


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="niri-auto-tool")
    group = parser.add_mutually_exclusive_group()
    for command in COMMANDS:
        group.add_argument("--" + command, dest="command", action="store_const", const=command)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if args.json and args.command != "status":
        parser.error("--json requires --status")
    if not args.command:
        from ui.window import NiriAutoToolApp

        return NiriAutoToolApp().run([parser.prog])
    try:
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
