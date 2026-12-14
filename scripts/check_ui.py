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


def check(home, output, natural):
    if (home != Path.home() or home != Path.cwd() or not (home / "wayland-bench").is_socket()
            or os.getenv("WAYLAND_DISPLAY") != "wayland-bench"):
        raise RuntimeError("private display required")
    sys.path.insert(0, str(HERE.parent))
    from gi.repository import GLib, Gio
    from core import vesktop_cdp
    from niri_auto_tool import cli
    vesktop_cdp.discover_vesktop_target = lambda *args, **kwargs: SimpleNamespace(title="Synthetic")
    sends = []
    vesktop_cdp.send_vesktop_message = lambda *args, **kwargs: sends.append(True)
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
                    or "GSK_RENDERER" in os.environ or "GDK_DISABLE" in os.environ):
                raise AssertionError("renderer policy or environment restoration")
        if os.getenv("CHECK_WORKFLOW"):
            from bench_jobs import fixtures
            fixtures(home, "ocr", os.environ.copy())
            js("document.querySelector('[data-view=workflow]').click()")
            wait(3, lambda: win.active_view == "workflow")
            win.workflow.add([home / "0.png"])
            js("document.getElementById('flowScan').click()")
            wait(3, lambda: win.workflow.steps == ["searchable"])
            js("document.getElementById('flowName').value='Test';document.getElementById('flowSave').click()")
            wait(3, lambda: win.cfg.workflows.get("Test") == ["searchable"])
            js("document.getElementById('flowClip').click()")
            wait(3, lambda: win.workflow.steps == ["video"])
            js("document.getElementById('flowLoad').click()")
            wait(3, lambda: win.workflow.steps == ["searchable"])
            js("document.getElementById('flowRun').click()")
            wait(30, lambda: win.workflow.status in ("flowDone", "flowFailed", "flowMissing"))
            if not win.workflow.path:
                raise AssertionError(win.workflow.detail)
            text = subprocess.check_output(["pdftotext", win.workflow.path, "-"])
            if b"2026" not in text:
                raise AssertionError("missing OCR text")
            wait(.4)
            js("document.getAnimations().forEach(a=>{if(a.animationName==='viewIn')a.finish()})")
            wait(.15)
            capture("workflow")
            js("document.getElementById('flowCapture').click()")
            wait(3, lambda: win.workflow.steps[0] == "snip")
            js("document.querySelector('#flowSteps li button:last-child').click()")
            wait(3, lambda: win.workflow.steps[0] == "ocr")
            js("document.getElementById('flowRun').click()")
            wait(20, lambda: bool(win.vault.vault.history))
            if "2026" not in win.vault.vault.history[0].text:
                raise AssertionError("missing Vault text")
            return
        if os.getenv("CHECK_ACTIONS"):
            from core.config import ChatRule

            def expect(expression):
                if js(expression) != "true":
                    raise AssertionError(expression)

            def key(name, ctrl=False):
                js(f"""document.activeElement.dispatchEvent(new KeyboardEvent('keydown',
                    {{key:'{name}',ctrlKey:{json.dumps(ctrl)},bubbles:true,cancelable:true}}))""")

            def snap(name):
                wait(.3)
                js("document.getAnimations().forEach(a=>{if(a.effect.getTiming().iterations===1)a.finish()})")
                wait(.1)
                capture(name)

            for i, tab in enumerate("chat click drive studio drop media ocr vault niri log".split(), 1):
                key(str(i) if i < 10 else "l", True)
                expect(f"document.querySelector('article:not([hidden])').id === '{tab}'")
            key("/")
            expect("document.activeElement.id==='filter'")
            key("Escape")
            key("k", True)
            key("ArrowDown")
            expect("document.activeElement.id==='cmdInput' && cmdInput.getAttribute('aria-activedescendant')"
                   "==='cmd-option-1' && !!cmdList.querySelector('[aria-selected=true]')")
            snap("palette")
            key("Escape")
            expect("!cmdPalette.open")
            js("$('#presetMenu').open=true; $('#add').click()")
            expect("$('#presetDialog').open && document.activeElement.id==='name'")
            snap("dialog")
            js("$('#cancel').click(); $('#lang').click()")
            key("3", True)
            js("renderDrive({...lastState.gdrive,running:true,total_pages:4,current_page:1,stage:'Fixture'})")
            expect("$('#url').disabled && $('#download').classList.contains('stop')")
            js("window.receive('notice','Offline fixture')")
            snap("loading")
            key("1", True)
            win.cfg.chat.rules = [ChatRule(name=n, messages=["offline"]) for n in ("A", "B")]
            win.form()
            wait(.3)
            js("""(() => {
                const [a,b] = $('#rules').children;
                const grip = a.querySelector('.ruleGrip');
                const e = {dataTransfer:new DataTransfer(), preventDefault(){}};
                grip.ondragstart(e);
                b.ondragover(e);
                if(!b.classList.contains('ruleTarget')) throw Error('drag target');
                b.ondrop(e);
                grip.ondragend();
            })()""")
            wait(3, lambda: win.cfg.chat.rules[0].name == "B")
            expect("!document.querySelector('.ruleTarget')")
            js("$('#policy').value='eco'; $('#policy').dispatchEvent(new Event('change'))")
            key("2", True)
            expect("getComputedStyle($('#click')).animationName==='none'")
            snap("motion")
            wait(6, lambda: js("$('output').hidden") == "true")
            return
        if scale := os.getenv("CHECK_MATRIX"):
            if win.get_scale_factor() != int(scale):
                raise AssertionError("unexpected display scale")
            for i, width in enumerate((480, 620, 800, 1024, 1220, 1440, 1920)):
                win.set_default_size(width, 800)
                wait(4, lambda: win.get_width() == width)
                profile = ("eco", "balanced", "performance")[i % 3]
                js(f"document.getElementById('policy').value='{profile}';"
                   "document.getElementById('policy').dispatchEvent(new Event('change'))")
                wait(3, lambda: win.cfg.performance_profile == profile)
                js(f"""document.querySelector('[data-theme-pick="{i % 5}"]').click()""")
                if i:
                    js("document.querySelector('#lang').click()")
                if win.cfg.glass != (i % 2 == 0):
                    js("document.getElementById('glass').click()")
                wait(.35)
                for tab in "chat click drive studio drop media ocr vault niri workflow".split():
                    js(f"document.querySelector('button[data-view={tab}]').click()")
                    wait(.3)
                    # Seatless WebKit may freeze a compositor animation at its first frame.
                    js("""document.getAnimations().forEach(a => {
                        if (a.animationName === 'viewIn') a.finish()
                    })""")
                    wait(.1)
                    if js("getComputedStyle(document.querySelector('article:not([hidden])')).opacity") != "1":
                        raise AssertionError("invisible tab")
                    state = json.loads(js("""JSON.stringify([
                        document.querySelector('article:not([hidden])').id,
                        innerWidth, document.documentElement.scrollWidth,
                        document.querySelector('article:not([hidden])').clientWidth
                    ])"""))
                    if state[0] != tab or state[1] != width or state[2] > width or not state[3]:
                        raise AssertionError((width, tab, state))
                    capture(f"{width}-{tab}")
            return
        if stage := os.getenv("CHECK_POLICY"):
            from core.resources import budget
            if stage == "restart":
                if (win.cfg.performance_profile != "eco" or win.cfg.heavy_workers != 2
                        or actual != "GskCairoRenderer" or policy != WebKit.HardwareAccelerationPolicy.NEVER):
                    raise AssertionError("restart did not restore Eco")
            js("document.querySelector('#presetMenu').open=true")
            wait(.3)
            if js("""(() => {const r = document.querySelector('.popover-panel').getBoundingClientRect();
                     return r.left >= 0 && r.right <= innerWidth && r.bottom <= innerHeight;})()""") != "true":
                raise AssertionError("menu clipped")
            capture("menu-" + stage)
            js("document.getElementById('resetPolicy').click()")
            wait(3, lambda: win.cfg.performance_profile == "balanced" and not win.cfg.heavy_workers)
            if stage == "restart":
                return
            for profile in ("performance", "balanced", "eco"):
                js(f"document.getElementById('policy').value='{profile}';"
                   "document.getElementById('policy').dispatchEvent(new Event('change'))")
                wait(3, lambda: win.cfg.performance_profile == profile)
                if js("document.body.classList.contains('eco')") != str(profile == "eco").lower():
                    raise AssertionError("motion policy")
            js("document.getElementById('heavyWorkers').value='2';"
               "document.getElementById('heavyWorkers').dispatchEvent(new Event('change'))")
            wait(3, lambda: win.cfg.heavy_workers == 2)
            if budget.workers(4) != min(2, os.process_cpu_count() or 1):
                raise AssertionError("worker limit")
            js("document.querySelector('#lang').click(); document.querySelector('#presetMenu').open=true")
            wait(.4)
            capture("menu-en")
            return
        if os.getenv("CHECK_SCALE"):
            from core.config import ChatRule
            for count in (1, 50, 200):
                win.cfg.chat.rules = [ChatRule(name=f"R{i}", messages=["offline"]) for i in range(count)]
                start = time.perf_counter()
                win.form()
                if int(js("document.querySelector('#rules').children.length")) != count:
                    raise AssertionError("rule count")
                print("rules", count, round((time.perf_counter() - start) * 1000, 2))
            js("window.field = document.querySelector('#rules textarea'); field.focus(); field.setSelectionRange(1,3)")
            win.chat_plan_action(dict(op="move", id=win.cfg.chat.rules[0].id, index=199))
            if js("document.activeElement===field && field.selectionEnd===3 && "
                  "document.querySelector('#rules').lastElementChild.contains(field)") != "true":
                raise AssertionError("rule order or selection")
            js("document.querySelector('[data-view=studio]').click()")
            wait(.3)
            for count in (100, 400):
                print("append pages", count, js("""(() => {
                    const start = performance.now();
                    window.receive('studio', ['append', Array.from({length:%d}, (_, i) =>
                      ({id:'sample'+i, label:'Test '+i, kind:'pdf', thumb_data_url:''}))]);
                    return [document.getElementById('pageGrid').children.length,
                            document.getElementById('pageGrid').offsetHeight, performance.now()-start].join(',');
                })()""" % count))
            if js("document.getElementById('pageGrid').children.length") != "500":
                raise AssertionError("page count")
            checked.append("scale")
            return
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

        # No physical seat on headless Weston. Dispatch the inactive signal
        # handler, then let the real GLib timeout and JS handshake do the work.
        from ui import window
        js("document.getElementById('pdfPassword').value = ''")
        if not natural:
            window.IDLE_HIBERNATE_SECONDS = 1
        win.cfg.background = True
        win.toggle("chat", {"start": time.time() + 3600})
        worker = win.workers["chat"]
        thread = worker._thread
        win._on_active_changed()
        started = time.monotonic()
        wait(window.IDLE_HIBERNATE_SECONDS + 10, lambda: win.hibernated)
        print("inactive seconds", round(time.monotonic() - started, 2))
        if win.timer or win.poll or win.web is not None:
            raise AssertionError("background timers or view retained")
        app = win.get_application()
        app.activate()
        app.activate()
        wait(10, lambda: win.ready and win._session is None)
        if not thread.is_alive() or worker._thread is not thread or sends or not win.poll:
            raise AssertionError("scheduled worker disrupted")
        worker.stop()
        thread.join(2)
        if thread.is_alive() or sends:
            raise AssertionError("scheduled worker failed to stop")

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
    parser.add_argument("--profile-check", action="store_true")
    parser.add_argument("--workflow", action="store_true")
    parser.add_argument("--actions", action="store_true")
    parser.add_argument("--matrix", type=int, choices=(1, 2), help="layout check at GTK scale")
    parser.add_argument("--scale-test", action="store_true")
    parser.add_argument("--natural", action="store_true", help="use the full background timer")
    parser.add_argument("--child", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.child:
        check(args.child, args.out, args.natural)
        return
    args.out.mkdir(parents=True, exist_ok=False)
    size = (2100, 960, args.matrix) if args.matrix else ()
    with tempfile.TemporaryDirectory(prefix="niri-check-") as tmp, display(Path(tmp), *size) as env:
        if args.matrix:
            env["CHECK_MATRIX"] = str(args.matrix)
        env["NIRI_AUTO_RENDERER"] = args.renderer
        if args.workflow:
            env["CHECK_WORKFLOW"] = "1"
        if args.actions:
            env["CHECK_ACTIONS"] = "1"
        if args.scale_test:
            env["CHECK_SCALE"] = "1"
        if args.profile_check:
            env.pop("NIRI_AUTO_RENDERER")
            for stage in ("initial", "restart"):
                env["CHECK_POLICY"] = stage
                subprocess.run([sys.executable, str(Path(__file__).resolve()), "--out",
                                str(args.out.resolve()), "--child", tmp],
                               cwd=tmp, env=env, check=True, timeout=60)
            return
        subprocess.run([sys.executable, str(Path(__file__).resolve()), "--out", str(args.out.resolve()),
                        "--child", tmp] + (["--natural"] if args.natural else []),
                       cwd=tmp, env=env, check=True, timeout=350 if args.natural or args.matrix else 120)


if __name__ == "__main__":
    main()
