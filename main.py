#!/usr/bin/env python3
"""Entry point for Niri Auto Tool (Vesktop CDP Auto Chat + Focused Auto Click)."""

from __future__ import annotations

import sys

from ui.window import NiriAutoToolApp


def main() -> int:
    app = NiriAutoToolApp()
    return app.run(sys.argv)


if __name__ == "__main__":
    raise SystemExit(main())
