"""Exercise the actual launcher in a private session, saving synthetic WebKit snapshots."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace

from bench_ui import display
from benchmark import HERE


def check(home, output):
    if (home != Path.home() or home != Path.cwd() or not (home / "wayland-bench").is_socket()
            or os.getenv("WAYLAND_DISPLAY") != "wayland-bench"):
        raise RuntimeError("private display required")
    sys.path.insert(0, str(HERE.parent))
    from gi.repository import GLib, Gio
    from core import vesktop_cdp
    from niri_auto_tool import cli
    vesktop_cdp.discover_vesktop_target = lambda *args, **kwargs: SimpleNamespace(title="Synthetic")
    failures = []
    checked = []

    def wait(seconds, predicate=None):
        deadline = time.monotonic() + seconds
        context = GLib.MainContext.default()
        while time.monotonic() < deadline:
            if predicate and predicate():
                return
            if not context.iteration(False):
                time.sleep(.005)
        if predicate and not predicate():
            raise TimeoutError("WebKit operation")

    def invoke(method, finish, *args):
        replies = []
        method(*args, lambda obj, res, *_: replies.append(res), None)
        wait(8, lambda: replies)
        return finish(replies[0])

    def exercise(win):
        from gi.repository import WebKit

        def js(expression):
            return invoke(win.web.evaluate_javascript, win.web.evaluate_javascript_finish,
                          expression, -1, None, None, None).to_string()

        def capture(name):
            texture = invoke(win.web.get_snapshot, win.web.get_snapshot_finish,
                             WebKit.SnapshotRegion.VISIBLE,
                             WebKit.SnapshotOptions.TRANSPARENT_BACKGROUND, None)
            if not texture.save_to_png(str(output / f"{name}.png")):
                raise RuntimeError("snapshot failed")
            checked.append(name)

        wait(15, lambda: win.ready)
        wait(.4)
        actual = win.get_renderer().__gtype__.name
        policy = win.web.get_settings().get_hardware_acceleration_policy()
        print(actual, policy.value_nick, win.get_width(), win.get_height())
        if os.getenv("NIRI_AUTO_RENDERER") == "low-memory":
            if (actual != "GskCairoRenderer" or policy != WebKit.HardwareAccelerationPolicy.NEVER
                    or "GSK_RENDERER" in os.environ):
                raise AssertionError("renderer policy or environment restoration")
        for theme in range(5):
            js(f"""document.querySelector('[data-theme-pick="{theme}"]').click()""")
            for glass in (True, False):
                if win.cfg.glass != glass:
                    js("document.getElementById('glass').click()")
                wait(.35)
                if win.cfg.theme != theme or win.cfg.glass != glass:
                    raise AssertionError("native appearance mismatch")
                info = json.loads(js("""JSON.stringify([
                  document.body.dataset.theme, document.body.classList.contains('solid'),
                  !!document.querySelector('.glass-dock svg'), document.querySelector('article:not([hidden])').id
                ])"""))
                if info != [str(theme), not glass, True, "chat"]:
                    raise AssertionError(info)
                capture(f"theme-{theme}-{'glass' if glass else 'solid'}")

    def start():
        app = Gio.Application.get_default()
        win = getattr(app, "win", None)
        if win is None:
            return True
        try:
            exercise(win)
        except Exception as exc:
            failures.append(exc)
        finally:
            win.shutdown()
            app.quit()
        return False

    GLib.timeout_add(25, start)
    status = cli.main([])
    if failures:
        raise failures[0]
    if status or not checked:
        raise RuntimeError("launcher check did not complete")
    print(len(checked), "snapshots")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--renderer", choices=("system", "low-memory"), default="system")
    parser.add_argument("--child", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.child:
        check(args.child, args.out)
        return
    args.out.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory(prefix="niri-check-") as tmp, display(Path(tmp)) as env:
        env["NIRI_AUTO_RENDERER"] = args.renderer
        subprocess.run([sys.executable, str(Path(__file__).resolve()), "--out", str(args.out.resolve()),
                        "--child", tmp], cwd=tmp, env=env, check=True, timeout=120)


if __name__ == "__main__":
    main()
