"""Recheck a completed single-instance experiment and summarize command time in seconds."""
import argparse
import csv
import hashlib
import json
import math
import statistics

import experiment
import selection
from experiment import ROOT


def summarize(work, commit):
    raw = work / "raw"
    inputs = {"git_commit": commit,
              "preflight_sha256": hashlib.sha256((work / "preflight.json").read_bytes()).hexdigest()}
    rows = []
    manifest, counts = selection.load_config(work)
    inputs.update(counts)
    inputs["projects"] = list(manifest)
    inputs["baseline_sha256"] = hashlib.sha256((work / "approved.json").read_bytes()).hexdigest()
    for case, options in manifest.items():
        spec = selection.CATALOG[case]
        inputs["workload"] = spec
        batch = experiment.require_stage(raw, "measure", case, inputs)
        plan = json.loads((batch / "plan.json").read_text())
        inputs.update({k: plan[k] for k in experiment.SHARED})
        locked = ("configured_sha256", "template", "image_sha256", "reference_sha256", "trace_sha256")
        if plan["template"] != options["template"]:
            raise ValueError(f"{case}: template changed")
        locked += ("image_ref", "seed_sha256")
        if plan["image_ref"] != (spec["images"][plan["arch"]] or options["image"]):
            raise ValueError(f"{case}: image changed")
        experiment.require_previous(raw, "measure", case, inputs | {k: plan[k] for k in locked})
        for env in counts["environments"]:
            samples = {}
            for rep, phase, _ in experiment.schedule("measure", **counts):
                path = batch / f"{env}-{rep}"
                record = experiment.verify_run(path, phase, spec, env, rep)
                steps = [json.loads(line) for line in (path / "steps.jsonl").read_text().splitlines()]
                seconds = sum(row["seconds"] for row in steps)
                if not math.isclose(record["command_s"], seconds, rel_tol=1e-12):
                    raise ValueError(f"{path}: command total disagrees with steps")
                metrics = {"command_s": record["command_s"]}
                for key, value in experiment.breakdown(spec, steps).items():
                    if not math.isclose(record[key], value, rel_tol=1e-12):
                        raise ValueError(f"{path}: inconsistent {key}")
                    metrics[key] = value
                for key in ("external_s", "setup_s", "postcheck_s", "cleanup_s", "lifecycle_s"):
                    if not math.isfinite(record[key]) or record[key] < 0:
                        raise ValueError(f"{path}: invalid {key}")
                    metrics[key] = record[key]
                if phase == "measure":
                    for key, value in metrics.items():
                        samples.setdefault(key, []).append(value)
            for metric, values in samples.items():
                row = dict(case=case, environment=env, n=len(values),
                           median_s=statistics.median(values), sd_s=statistics.stdev(values) if len(values) > 1 else None)
                row.update(arch=plan["arch"], language=spec.get("language", "java"), metric=metric)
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
    environments = [env for env in experiment.ENVIRONMENTS if any(
        env in values for platforms in grouped.values() for values in platforms.values())]
    for (language, case, metric), platforms in grouped.items():
        result = dict(language=language, case=case, metric=metric)
        for arch, values in platforms.items():
            for env in environments:
                result[f"{arch}_{env}"] = values.get(env)
            for a, b in (("container", "native"), ("sandbox", "native"), ("sandbox", "container")):
                result[f"{arch}_{a}_vs_{b}_pct"] = (
                    percent(values[a], values[b]) if a in values and b in values else None)
        if len(platforms) == 2:
            for env in environments:
                arm, x86 = platforms["aarch64"].get(env), platforms["x86_64"].get(env)
                result[f"{env}_arm_vs_x86_pct"] = percent(arm, x86) if arm is not None and x86 is not None else None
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
    parser.add_argument("--compare", metavar="SECOND_EXPERIMENT")
    args = parser.parse_args()
    work = experiment.directory(ROOT, args.experiment)
    commit = experiment.revision(ROOT)
    rows = summarize(work, commit)
    results = work / "results"
    if args.compare:
        other = experiment.directory(ROOT, args.compare)
        first, counts = selection.load_config(work)
        second, other_counts = selection.load_config(other)
        if counts != other_counts:
            parser.error("both experiments must use the same warmup and rounds")
        if list(first) != list(second):
            parser.error("both experiments must use the same projects in the same order")
        rows.extend(summarize(other, commit))
    comparison = list(compare(rows))
    prefix = "pair-" if args.compare else ""
    write(results / (prefix + "comparison.csv"), comparison)
    write(results / (prefix + "summary.csv"), rows)


if __name__ == "__main__":
    main()
