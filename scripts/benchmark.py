#!/usr/bin/env python3
"""Run isolated synthetic workloads. Only the observer needs psutil."""
import argparse
import json
import math
import os
from pathlib import Path
import select
import signal
import statistics
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
JOBS = ("pdf", "media", "ocr", "vault", "lifecycle")
MIB = 1024 ** 2


def stats(values):
    values = sorted(values)
    return {"median": statistics.median(values), "peak": values[-1],
            "p95": values[math.ceil(len(values) * .95) - 1]}


def summarize(rows):
    common = set.intersection(*(set(row) for row in rows))
    return {key: stats(row[key] for row in rows) for key in sorted(common)
            if all(type(row[key]) in (int, float) for row in rows)}


def schedule(cases, repeats):
    for i in range(repeats):
        yield from (reversed(cases) if i % 2 else cases)


def environment(home):
    env = {k: os.environ[k] for k in ("LANG", "PATH", "LC_ALL", "TZ") if k in os.environ}
    env.update(HOME=str(home), TMPDIR=str(home), XDG_RUNTIME_DIR=str(home),
               NIRI_SOCKET=str(home / "absent"), GTK_A11Y="none", PYTHONDONTWRITEBYTECODE="1")
    for key in ("CONFIG", "CACHE", "DATA", "STATE"):
        env[f"XDG_{key}_HOME"] = str(home / key.lower())
    return env


class Tree:
    """Snapshot Linux processes externally, retaining counters of exited children."""

    def __init__(self, pid):
        import psutil
        self.root = psutil.Process(pid)
        self.counters = {}

    def sample(self):
        import psutil
        sample = dict(pss=0, rss=0, uss=0, main=0, web=0, network=0, other=0,
                      processes=0, threads=0, fds=0)
        for p in [self.root, *self.root.children(recursive=True)]:
            try:
                with p.oneshot():
                    if p.status() == psutil.STATUS_ZOMBIE:
                        continue
                    mem = p.memory_full_info()
                    name = p.name()
                    group = ("main" if p == self.root else
                             "web" if name.startswith("WebKitWeb") else
                             "network" if name.startswith("WebKitNet") else "other")
                    cpu = p.cpu_times()
                    fds, threads = p.num_fds(), p.num_threads()
                    self.counters[p.pid, p.create_time()] = (
                        cpu.user + cpu.system, p.io_counters().write_bytes,
                        p.num_ctx_switches().voluntary)
            except psutil.NoSuchProcess:
                continue
            except psutil.AccessDenied:
                # During exit Linux can revoke /proc/<pid>/io between reads.
                # Never silently omit a live, inaccessible process.
                try:
                    if not p.is_running() or p.status() == psutil.STATUS_ZOMBIE:
                        continue
                except psutil.NoSuchProcess:
                    continue
                raise
            sample["processes"] += 1
            sample["fds"] += fds
            sample["threads"] += threads
            for key in ("pss", "uss", "rss"):
                sample[key] += getattr(mem, key) / MIB
            sample[group] += mem.pss / MIB
        if not sample["main"]:
            raise psutil.NoSuchProcess(self.root.pid)
        sample["seen"] = len(self.counters)
        sample["cpu_s"], sample["write_bytes"], sample["voluntary"] = map(sum, zip(*self.counters.values()))
        sample["at"] = time.monotonic()
        return sample


def usage(start, end):
    elapsed = end["at"] - start["at"]
    return dict(cpu_pct=100 * (end["cpu_s"] - start["cpu_s"]) / elapsed,
                **{k: end[k] - start[k] for k in ("seen", "write_bytes", "voluntary")})


def disk_size(folder):
    total = 0
    for base, _, names in os.walk(folder):
        for name in names:
            try:
                total += (Path(base) / name).stat().st_size
            except FileNotFoundError:
                pass  # Worker may already have unlinked its staging file.
    return total


def run_job(root, home, job, mode, workers, profile=None):
    import psutil
    import bench_jobs
    env = environment(home)
    if profile:
        env['NIRI_BENCH_PROFILE'] = profile
    bench_jobs.fixtures(home, job, env)
    initial = disk_size(home)
    cmd = [sys.executable, str(HERE / "bench_jobs.py"), str(root), job, mode, str(workers)]
    with subprocess.Popen(cmd, env=env, cwd=home, start_new_session=True,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          text=True) as proc:
        try:
            if not select.select([proc.stdout], [], [], 30)[0] or proc.stdout.readline().strip() != "ready":
                raise RuntimeError(f"{job} initialization failed")
            tree = Tree(proc.pid)
            samples = [tree.sample()]
            proc.stdin.write("go\n")
            proc.stdin.flush()
            deadline = time.monotonic() + 900
            while proc.poll() is None:
                if time.monotonic() > deadline:
                    raise TimeoutError(job)
                try:
                    sample = tree.sample()
                except psutil.NoSuchProcess:
                    break
                sample["disk_delta"] = disk_size(home) - initial
                samples.append(sample)
                time.sleep(.02)
            proc.wait(timeout=5)
            if proc.returncode:
                raise RuntimeError(f"{job} exited with {proc.returncode}")
            result = json.loads((home / "result.json").read_text())
        finally:
            if proc.poll() is None:
                # The isolated worker owns its process group, including any
                # active Poppler or OCR child when the observer is interrupted.
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
    peaks = {"peak_" + k: max(s.get(k, 0) for s in samples)
             for k in ("pss", "uss", "rss", "main", "other", "threads", "fds", "processes", "disk_delta")}
    return dict(**result, **peaks, **usage(samples[0], samples[-1]), samples=len(samples))


def compare(before, after):
    if before["mode"] != after["mode"]:
        raise ValueError("Cannot compare different workload durations")
    return {key: {metric: 100 * (new[metric]["median"] / v["median"] - 1)
                  for metric, v in before["summary"][key].items() if metric in new and v["median"]}
            for key, new in after["summary"].items() if key in before["summary"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["smoke", "full", "stress"], default="smoke")
    parser.add_argument("--jobs", nargs="+", choices=JOBS, default=JOBS[:-1])
    parser.add_argument("--workers", type=int, nargs="+", choices=[0, 1, 2, 4], default=[0])
    parser.add_argument("--root", type=Path, default=HERE.parent, help="source checkout under test")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--compare", type=Path)
    args = parser.parse_args()
    cases = [(job, w) for job in args.jobs
             for w in (args.workers if job in ("pdf", "media") else [0])]
    report = dict(mode=args.mode, runs={}, summary={})
    for job, workers in schedule(cases, 3 if args.mode == "full" else 1):
        key = f"{job}-{workers or 'auto'}"
        with tempfile.TemporaryDirectory(prefix="niri-bench-") as home:
            row = run_job(args.root.resolve(), Path(home), job, args.mode, workers)
        report["runs"].setdefault(key, []).append(row)
        report["summary"][key] = summarize(report["runs"][key])
        if args.compare:
            report["change_pct"] = compare(json.loads(args.compare.read_text()), report)
        args.out.write_text(json.dumps(report, indent=2) + "\n")
        print(key, f'{row["seconds"]:.3f}s {row["peak_pss"]:.1f} MiB', flush=True)


if __name__ == "__main__":
    main()
