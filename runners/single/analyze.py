"""Recheck a completed single-instance experiment and summarize command time in seconds."""
import argparse
import csv
import hashlib
import json
import math
import statistics

import experiment
from experiment import ROOT, check_replay


def summarize(work, commit, go_ts=False):
    raw = work / "raw"
    inputs = {"git_commit": commit,
              "preflight_sha256": hashlib.sha256((work / "preflight.json").read_bytes()).hexdigest()}
    rows = []
    cases = check_replay.GO_TS_CASES if go_ts else check_replay.JAVA_CASES
    for case, spec in cases.items():
        inputs["workload"] = spec
        batch = experiment.require_stage(raw, "measure", case, inputs)
        plan = json.loads((batch / "plan.json").read_text())
        inputs.update({k: plan[k] for k in experiment.SHARED})
        locked = ("configured_sha256", "template", "image_sha256", "reference_sha256", "trace_sha256")
        if go_ts:
            locked += ("image_ref",)
        experiment.require_previous(raw, "measure", case, inputs | {k: plan[k] for k in locked})
        for env in experiment.ENVIRONMENTS:
            samples = {}
            for rep in range(len(experiment.ORDERS)):
                path = batch / f"{env}-{rep}"
                phase = "measure" if rep else "warmup"
                record = experiment.verify_run(path, phase, spec, env, rep)
                steps = [json.loads(line) for line in (path / "steps.jsonl").read_text().splitlines()]
                seconds = sum(row["seconds"] for row in steps)
                if not math.isclose(record["command_s"], seconds, rel_tol=1e-12):
                    raise ValueError(f"{path}: command total disagrees with steps")
                metrics = {"command_s": record["command_s"]}
                if go_ts:
                    for key, value in experiment.breakdown(spec, steps).items():
                        if not math.isclose(record[key], value, rel_tol=1e-12):
                            raise ValueError(f"{path}: inconsistent {key}")
                        metrics[key] = value
                    for key in ("external_s", "setup_s", "postcheck_s", "cleanup_s", "lifecycle_s"):
                        if not math.isfinite(record[key]) or record[key] < 0:
                            raise ValueError(f"{path}: invalid {key}")
                        metrics[key] = record[key]
                if rep:
                    for key, value in metrics.items():
                        samples.setdefault(key, []).append(value)
            for metric, values in samples.items():
                row = dict(case=case, environment=env, n=len(values),
                           median_s=statistics.median(values), sd_s=statistics.stdev(values))
                if go_ts:
                    row.update(arch=plan["arch"], language=spec["language"], metric=metric)
                rows.append(row)
    return rows


def percent(value, baseline):
    return 100 * (value / baseline - 1) if baseline else None


def compare(rows):
    grouped = {}
    for row in rows:
        key = row["language"], row["case"], row["metric"]
        cell = grouped.setdefault(key, {}).setdefault(row["arch"], {})
        if row["environment"] in cell:
            raise ValueError("two experiments must use different architectures")
        cell[row["environment"]] = row["median_s"]
    for (language, case, metric), platforms in grouped.items():
        result = dict(language=language, case=case, metric=metric)
        for arch, values in platforms.items():
            for env in experiment.ENVIRONMENTS:
                result[f"{arch}_{env}"] = values[env]
            for a, b in (("container", "native"), ("sandbox", "native"), ("sandbox", "container")):
                result[f"{arch}_{a}_vs_{b}_pct"] = percent(values[a], values[b])
        if len(platforms) == 2:
            for env in experiment.ENVIRONMENTS:
                result[f"{env}_arm_vs_x86_pct"] = percent(platforms["aarch64"][env], platforms["x86_64"][env])
        yield result


def write(output, rows):
    output.parent.mkdir(mode=0o700, exist_ok=True)
    with output.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)
    print(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("experiment")
    parser.add_argument("--go-ts", action="store_true")
    parser.add_argument("--compare", metavar="SECOND_EXPERIMENT")
    args = parser.parse_args()
    if args.compare and not args.go_ts:
        parser.error("--compare requires --go-ts")
    work = experiment.directory(ROOT, args.experiment)
    commit = experiment.revision(ROOT)
    rows = summarize(work, commit, args.go_ts)
    results = work / "results"
    if args.go_ts:
        if args.compare:
            rows.extend(summarize(experiment.directory(ROOT, args.compare), commit, True))
        comparison = list(compare(rows))
        stem = "go-ts-pair" if args.compare else "go-ts"
        write(results / (stem + "-comparison.csv"), comparison)
        write(results / (stem + "-summary.csv"), rows)
    else:
        write(results / "summary.csv", rows)


if __name__ == "__main__":
    main()
