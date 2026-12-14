"""Private Weston GUI benchmark. Never attach to the session's app, bus or display."""
from contextlib import contextmanager, ExitStack
import argparse
import json
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import time

from benchmark import HERE, Tree, compare, environment, schedule, stats, summarize, usage

RENDERERS = ("default", "cairo", "gl", "vulkan", "never", "cairo-never", "cairo-software", "eco", "balanced", "performance")


@contextmanager
def owned(cmd, **kwargs):
    with subprocess.Popen(cmd, **kwargs) as child:
        try:
            yield child
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()


@contextmanager
def display(home, width=1440, height=960, scale=1):
    env = environment(home)
    env.update(GDK_BACKEND="wayland", WAYLAND_DISPLAY="wayland-bench")
    with ExitStack() as stack:
        bus = stack.enter_context(owned(["dbus-daemon", "--session", "--nofork", "--print-address=1"],
                                        env=env, stdout=subprocess.PIPE))
        if not select.select([bus.stdout], [], [], 10)[0]:
            raise TimeoutError("private D-Bus")
        env["DBUS_SESSION_BUS_ADDRESS"] = bus.stdout.readline().decode().strip()
        if not env["DBUS_SESSION_BUS_ADDRESS"]:
            raise RuntimeError("private D-Bus failed")
        weston = stack.enter_context(owned(
            ["weston", "--no-config", "-B", "headless", "--socket=wayland-bench", f"--width={width}",
             f"--height={height}", f"--scale={scale}", "--idle-time=0", f"--log={home / 'weston.log'}"], env=env))
        for _ in range(200):
            if (home / env["WAYLAND_DISPLAY"]).is_socket():
                yield env
                return
            if weston.poll() is not None:
                break
            time.sleep(.025)
        raise RuntimeError((home / "weston.log").read_text())


def observe(home, root, renderer, mode, checkpoint=None):
    with display(home) as env:
        if renderer not in ("default", "never", "eco", "balanced", "performance"):
            env["GSK_RENDERER"] = renderer.split("-")[0]
        if renderer == "cairo-software":
            env["GDK_DISABLE"] = "gl:vulkan"
        cmd = [sys.executable, str(HERE / "ui_workload.py"), str(root), renderer, mode]
        start = time.monotonic()
        points = {}
        with owned(cmd, env=env, cwd=home, stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0) as proc:
            tree = Tree(proc.pid)
            while True:
                if not select.select([proc.stdout], [], [], 75)[0]:
                    raise TimeoutError(f"last point: {list(points)[-1:]}")
                line = proc.stdout.readline()
                if not line:
                    raise RuntimeError(f"GUI ended unexpectedly ({proc.poll()})")
                marker = json.loads(line)
                key = marker.pop("key")
                if key == "done":
                    if proc.wait(timeout=15):
                        raise RuntimeError("GUI shutdown failed")
                    break
                if key == "interactive":
                    interactive = 1000 * (marker["time"] - start)
                points[key] = dict(tree.sample(), **marker)
                if checkpoint:
                    with checkpoint.open("a") as stream:
                        print(json.dumps({key: points[key]}), file=stream)
                if not key.startswith("sleep") and not points[key]["web"]:
                    raise RuntimeError(f"missing WebKitWebProcess at {key}")
                proc.stdin.write(b"ok\n")

    row = dict(interactive_ms=interactive, renderer=points["interactive"]["renderer"],
               startup_pss=points["startup"]["pss"], idle_pss=points["idle"]["pss"],
               sleep_pss=points["sleep1_3"]["pss"], points=points)
    for name, a, b in (("active", "startup", "switched"), ("idle", "settled", "idle")):
        fields = usage(points[a], points[b])
        fields["events_s"] = (points[b]["events"] - points[a]["events"]) / (points[b]["at"] - points[a]["at"])
        fields["js_bytes"] = points[b]["js_bytes"] - points[a]["js_bytes"]
        row.update({name + "_" + k: v for k, v in fields.items()})
    for name, values in (("tab", points["switched"]["latencies"]),
                         ("wake", marker["wakes"]), ("hibernate", marker["sleeps"])):
        row.update({name + "_" + k + "_ms": v for k, v in stats(values).items()})
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("smoke", "full", "settle", "stress"), default="smoke")
    parser.add_argument("--renderers", nargs="+", choices=RENDERERS, default=["default"])
    parser.add_argument("--root", type=Path, default=HERE.parent)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--compare", type=Path)
    args = parser.parse_args()
    report = dict(mode=args.mode, runs={}, summary={})
    checkpoint = args.out.with_suffix(".points.jsonl") if args.mode == "stress" else None
    if checkpoint:
        checkpoint.touch(exist_ok=False)
    for renderer in schedule(args.renderers, 5 if args.mode == "full" else 1):
        with tempfile.TemporaryDirectory(prefix="niri-gui-") as tmp:
            row = observe(Path(tmp), args.root.resolve(), renderer, args.mode, checkpoint)
        report["runs"].setdefault(renderer, []).append(row)
        report["summary"][renderer] = summarize(report["runs"][renderer])
        if args.compare:
            report["change_pct"] = compare(json.loads(args.compare.read_text()), report)
        args.out.write_text(json.dumps(report, indent=2) + "\n")
        print(renderer, row["renderer"], "startup/idle/sleep MiB",
              *(round(row[k + "_pss"], 1) for k in ("startup", "idle", "sleep")), flush=True)


if __name__ == "__main__":
    main()
