"""GTK child for bench_ui.py. Runs inside its disposable HOME and display."""
import json
import os
from pathlib import Path
import sys
import time
from types import SimpleNamespace


def run(root, renderer, mode):
    if (Path.cwd() != Path.home() or os.environ.get("WAYLAND_DISPLAY") != "wayland-bench"
            or not (Path.cwd() / "wayland-bench").is_socket()):
        raise RuntimeError("Use bench_ui.py to create a private session")
    sys.path.insert(0, root)
    from contextlib import ExitStack
    startup = ExitStack()
    options = {}
    if renderer in ("eco", "balanced", "performance"):
        from core.config import AppConfig
        from niri_auto_tool.rendering import renderer as policy
        config = AppConfig()
        config.performance_profile = renderer
        options = dict(config=config, software_webkit=startup.enter_context(policy(renderer)))
    from ui import window
    from gi.repository import GLib, WebKit
    window.discover_vesktop_target = lambda *args, **kwargs: SimpleNamespace(title="Synthetic")
    evaluate = WebKit.WebView.evaluate_javascript
    events = js_bytes = 0

    def measured(web, script, *args):
        nonlocal events, js_bytes
        events += 1
        js_bytes += len(script.encode())
        return evaluate(web, script, *args)

    WebKit.WebView.evaluate_javascript = measured
    if renderer.endswith("never") or renderer == "cairo-software":
        build = window.build_low_memory_webview

        def software(*args, **kwargs):
            result = build(*args, **kwargs)
            result[0].get_settings().set_hardware_acceleration_policy(WebKit.HardwareAccelerationPolicy.NEVER)
            return result

        window.build_low_memory_webview = software

    def point(key, **fields):
        print(json.dumps(dict(key=key, time=time.monotonic(), events=events,
                              js_bytes=js_bytes, **fields)), flush=True)

        # Hold the phase boundary until the external smaps read finishes.
        if key != "done" and input() != "ok":
            raise RuntimeError("observer disconnected")

    def wait(seconds, predicate=None):
        expired = False

        def timeout():
            nonlocal expired
            expired = True
            return False

        source = GLib.timeout_add(max(1, round(1000 * seconds)), timeout)
        context = GLib.MainContext.default()
        while not expired:
            if predicate and predicate():
                GLib.source_remove(source)
                return
            context.iteration(True)
        if predicate and not predicate():
            raise TimeoutError("GTK/WebKit did not acknowledge workload")

    replies = []

    def frame(code=""):
        replies.clear()
        evaluate(win.web, code + """
        requestAnimationFrame(() => requestAnimationFrame(() =>
          window.webkit.messageHandlers.bench.postMessage(document.querySelector('article:not([hidden])').id)
        ));""", -1, None, None, None, None, None)
        wait(10, lambda: bool(replies))
        return replies.pop()

    def interactive():
        wait(15, lambda: win.ready)
        manager = win.web.get_user_content_manager()
        manager.register_script_message_handler("bench", None)
        manager.connect("script-message-received::bench", lambda _, v: replies.append(v.to_string()))
        return frame()

    app = window.NiriAutoToolApp(**options)
    app.register(None)
    app.activate()
    startup.close()
    win = app.win
    smoke = mode == "smoke"
    stress = mode == "stress"
    try:
        interactive()
        point("interactive", renderer=win.get_renderer().__gtype__.name, width=win.get_width(),
              height=win.get_height(), scale=win.get_scale_factor())
        wait(1 if smoke else 5)
        point("startup")
        tabs = "click drive studio drop media ocr vault niri chat".split()
        latency = []
        for i in range(500 if stress else 9 if smoke else 27):
            tab = tabs[i % len(tabs)]
            start = time.monotonic()
            shown = frame(f"""document.querySelector('button[data-view="{tab}"]').click();""")
            latency.append(1000 * (time.monotonic() - start))
            if shown != tab or win.active_view != tab:
                raise RuntimeError(f"navigation to {tab} failed")
            wait(max(.001, .2 - latency[-1] / 1000))
            if stress and (i + 1) % 100 == 0:
                point(f"tab{i + 1}")
        point("switched", latencies=latency)
        wait(1 if smoke else 4.5)
        point("settled")
        for minute in range(30 if stress else 1):
            wait(60 if stress else 1 if smoke else 5)
            if stress:
                point(f"minute{minute + 1}")
        point("idle")
        sleeps, wakes = [], []
        for cycle in range(1, 21 if stress else 2):
            win.set_visible(False)
            start = time.monotonic()
            win.hibernate_ui()
            wait(10, lambda: win.hibernated and win.web is None)
            sleeps.append(1000 * (time.monotonic() - start))
            for delay in ((3, 12, 30) if stress or mode == "settle" else (3,)):
                wait(max(.001, start + delay - time.monotonic()))
                point(f"sleep{cycle}_{delay}")
            start = time.monotonic()
            app.activate()
            restored = interactive()
            if stress and (restored != tab or win.active_view != tab):
                raise RuntimeError(f"lost active view during cycle {cycle}")
            wakes.append(1000 * (time.monotonic() - start))
            wait(5 if stress else 1)
            point(f"wake{cycle}")
        point("done", sleeps=sleeps, wakes=wakes)
    finally:
        win.shutdown()
        win.destroy()
        app.quit()


if __name__ == "__main__":
    run(*sys.argv[1:])
