"""Run one stage for every project in cases.json, in file order."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

import experiment
import selection


def run(mode, work, inputs, qemu=None, dry_run=False):
    manifest, counts = selection.load_config(inputs, ready=not dry_run)
    print(mode, " -> ".join(manifest), flush=True)
    print("environments:", ",".join(counts["environments"]), flush=True)
    if mode == "measure":
        print(f"per environment: warmup={counts['warmup']} rounds={counts['rounds']}", flush=True)
    if dry_run:
        return
    prepared = experiment.ROOT / "runners/density-native/prep"
    selection.require_same(manifest, selection.load(prepared))
    if not (work / "preflight.json").is_file():
        raise ValueError("missing experiment preflight.json")
    if mode in ("trial", "measure") and not (work / "approved.json").is_file():
        raise ValueError("missing approved.json, run calibrate.py run and review before approval")
    if mode == "check" and not (work / "cases.json").exists():
        with (work / "cases.json").open("x") as stream:
            json.dump(dict(**counts, cases=manifest), stream, indent=2)
    selection.require_experiment(work, manifest, counts)
    raw = work / "raw"
    if any((raw / f"{mode}-{name}").exists() for name in manifest):
        raise ValueError(f"{mode} already started, use a new experiment")
    for name in manifest:
        cmd = [sys.executable, "-B", str(Path(__file__).with_name("run_case.py")), mode, name, work.name]
        if qemu:
            cmd.extend(["--qemu", *map(str, qemu)])
        subprocess.run(cmd, check=True, env=dict(os.environ, SINGLE_INPUTS=str(inputs)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("check", "trial", "measure"))
    parser.add_argument("experiment")
    parser.add_argument("--qemu", nargs=2, type=int, metavar=("PID", "START_TICKS"))
    parser.add_argument("--dry-run", action="store_true", help="show project order without contacting the host")
    args = parser.parse_args()
    try:
        work = experiment.directory(experiment.ROOT, args.experiment)
        inputs = Path(os.environ["SINGLE_INPUTS"]).resolve(strict=True)
        run(args.mode, work, inputs, args.qemu, args.dry_run)
    except (KeyError, OSError, ValueError) as error:
        parser.error(str(error))
    except subprocess.CalledProcessError as error:
        raise SystemExit(error.returncode) from error


if __name__ == "__main__":
    main()
