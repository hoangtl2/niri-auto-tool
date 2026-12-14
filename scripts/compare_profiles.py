"""Counterbalance original and profile trials with a fresh home per run."""
import argparse
import json
from pathlib import Path
import tempfile

from benchmark import HERE, JOBS, run_job, schedule, summarize
from bench_ui import observe


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--original", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    profiles = ("original", "eco", "balanced", "performance")
    runs = {}
    for job in ("ui", *JOBS[:-1]):
        group = runs[job] = {p: [] for p in profiles}
        for profile in schedule(profiles, 5 if job == "ui" else 3):
            original = profile == "original"
            root = args.original.resolve() if original else HERE.parent
            with tempfile.TemporaryDirectory(prefix="niri-trial-") as tmp:
                if job == "ui":
                    row = observe(Path(tmp), root, "default" if original else profile, "full")
                else:
                    row = run_job(root, Path(tmp), job, "full", 0, None if original else profile)
            if "sha256" in row and group["original"] and row["sha256"] != group["original"][0]["sha256"]:
                raise ValueError(f"output mismatch for {job} {profile}")
            group[profile].append(row)
            print(job, profile, len(group[profile]), flush=True)
            summary = {j: {p: summarize(rows) for p, rows in cases.items() if rows}
                       for j, cases in runs.items()}
            checkpoint = args.out.with_suffix(".partial")
            checkpoint.write_text(json.dumps(dict(runs=runs, summary=summary), indent=2))
            checkpoint.replace(args.out)


if __name__ == "__main__":
    main()
