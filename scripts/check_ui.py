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


        # Exercise transient data that never belongs in the user's config.
        js("""
          document.getElementById('planName').value = 'Test α';
          document.getElementById('planRaw').value = '{"draft":true}';
          document.getElementById('planStart').value = '2030-01-02T13:40';
          document.getElementById('planEnd').value = '2030-01-02T14:30';
          document.querySelector('[data-view="studio"]').click();
          document.getElementById('addBlankPage').click()
        """)
        wait(5, lambda: len(win.studio.layout) == 1)
        wait(.5)
        js("""
          document.getElementById('selectAll').click();
          document.getElementById('rotateSelectedRight').click();
          document.getElementById('deleteSelected').click()
        """)
        wait(5, lambda: not win.studio.layout)
        wait(.5)
        win.set_visible(False)
        win.hibernate_ui()
        wait(10, lambda: win.hibernated and win.web is None)
        if not win.studio.sources or win.poll or win.timer:
            raise AssertionError("lost hidden page or retained UI timer")
        win.get_application().activate()
        wait(10, lambda: win.ready and win._session is None)
        wait(.4)
        if js("document.querySelector('article:not([hidden])').id") != "studio":
            raise AssertionError("tab was not restored")
        js("document.getElementById('emptyUndo').click()")
        wait(3, lambda: len(win.studio.layout) == 1)
        page = win.studio.layout[0]
        if not page["selected"] or page["rotation"] != 90:
            raise AssertionError("selection or rotation lost")
        capture("studio-restored")
        js("document.getElementById('redoPages').click()")
        wait(3, lambda: not win.studio.layout)
        drafts = json.loads(js("""JSON.stringify(['planName','planRaw','planStart','planEnd'].map(
          id => document.getElementById(id).value))"""))
        if drafts != ["Test α", '{"draft":true}', "2030-01-02T13:40", "2030-01-02T14:30"]:
            raise AssertionError("chat drafts lost")
        js("document.getElementById('pdfPassword').value = 'synthetic'")
        win.set_visible(False)
        win.hibernate_ui()
        wait(3, lambda: win._sleep_ticket is None)
        if win.hibernated or js("document.getElementById('pdfPassword').value") != "synthetic":
            raise AssertionError("unsafe suspension")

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
