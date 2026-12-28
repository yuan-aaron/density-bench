"""Check replay work against the reviewed references for each experiment."""
import argparse
import csv
import hashlib
import json
import math
import re
import sys
from collections import defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
ROOT = REPO / "perf-results/native55"
sys.path.insert(0, str(REPO / "runners/density-native/suite"))
import validate

# One-based command numbers. Keep the reviewed reference fixed before a rerun.
LIMITS = {
    # No calibrated time floor yet. Check successful pipelines and nonempty output.
    "alecthomas__kong-169": {85: 0, 92: 0, 101: 0},
    "fabien0102__ts-to-zod-240": {72: 0, 73: 0, 74: 0, 89: 0, 96: 0},
    "gavv__httpexpect-230": {82: 1, 90: 1, 97: 1},
    "alangpierce__sucrase-800": {90: 5, 120: 5, 123: 0.2},
}
LOCK = {
    "alecthomas__kong-169": "a83f4713c7a19b4e56bf170886bb47a8eeb3f65eee6449a03e0d8b326ae262c6",
    "fabien0102__ts-to-zod-240": "2dae77a03c4b713b11c96dab9fe20ea2c8adff3dc193b3fd5051409220d269ce",
    "gavv__httpexpect-230": "7940aa50b11393e57f85c50d50bb75de90a03c2644dd091ff5b7ec417e2e0203",
    "alangpierce__sucrase-800": "58750778dfe7b0e77940bcc343eab96464d9c0e19e369fcb3c545675d3dfdbd4",
}

JAVA_CASES = json.loads((REPO / "configs/single/java.json").read_text())
GO_TS_CASES = json.loads((REPO / "configs/single/go-ts.json").read_text())
JAVA = {spec["instance_id"]: spec for spec in JAVA_CASES.values()}
for case_id, spec in JAVA.items():
    LIMITS[case_id] = {int(i): t for i, t in spec["maven_min_seconds"].items()}


def reference(case, batch=None):
    if case not in LIMITS:
        raise ValueError(f"unreviewed case: {case}")
    if case in JAVA:
        if batch is None:
            raise ValueError("missing Java batch")
        arch = json.loads((batch / "plan.json").read_text())["arch"]
        expected = JAVA[case]["reference_sha256"][arch]
        raw = (batch / "reference.json").read_bytes()
    else:
        expected = LOCK[case]
        raw = (ROOT / "kp/reference" / (case + ".json")).read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError(f"{case}: reference changed")
    ref = json.loads(raw)
    if case in LOCK and batch and (batch / "plan.json").exists():
        plan = json.loads((batch / "plan.json").read_text())
        if plan.get("policy") == "quota":
            # The reviewed command/patch signature is portable. Platform images
            # are pinned separately before the empty-instance check.
            spec = GO_TS_CASES[plan["case"]]
            if (plan["workload"] != spec or spec["instance_id"] != case
                    or plan["arch"] not in ("aarch64", "x86_64")
                    or plan["reference_sha256"] != expected
                    or (batch / "reference.json").read_bytes() != raw
                    or plan["trace_sha256"] != spec["trace_sha256"]
                    or plan["source_sha256"] != ref["source_sha256"]
                    or not re.fullmatch(r"sha256:[0-9a-f]{64}", plan["image_sha256"])
                    or not plan["image_ref"].endswith("@" + plan["image_sha256"])):
                raise ValueError("invalid platform image or workload lock")
            ref = dict(ref, image=plan["image_sha256"])
    return ref


def timing(case, steps):
    errors = []
    for row in steps:
        i, seconds = row["step"], row["seconds"]
        if type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds < 0:
            errors.append(f"{i}: invalid duration")
        elif seconds < LIMITS[case].get(i, 0):
            errors.append(f"{i}: {seconds}s < {LIMITS[case][i]}s")
        if row["timeout"] is not False:
            errors.append(f"{i}: timeout or missing timeout status")
    return errors


def check(path):
    run = json.loads((path / "result.json").read_text())
    steps = [json.loads(line) for line in (path / "steps.jsonl").read_text().splitlines()]
    case = run["instance_id"]
    ref = reference(case, path.parent)
    if run["steps"] != ref["steps"] or [s["step"] for s in steps] != list(range(1, ref["steps"] + 1)):
        return ["incomplete, duplicate or reordered steps"]
    errors = timing(case, steps)
    for field, key in (("codes", "exit_code"), ("pipelines", "pipeline")):
        if run[field] != [s[key] for s in steps]:
            errors.append(f"{field} disagree with steps.jsonl")
    sizes = [s["stdout_bytes"] for s in steps]
    if "stdout_sizes" in run and run["stdout_sizes"] != sizes:
        errors.append("output sizes disagree with steps.jsonl")
    run["stdout_sizes"] = sizes
    if run["source_sha256"] != ref["source_sha256"]:
        errors.append("different input trace")
    if case in JAVA:
        # quota-three records the final verdict after teardown instead of launcher_rc.
        if (run["valid"] is not True or run["errors"] or run.get("pid_limit_hits")
                or run.get("memory_failcnt") or run.get("launcher_rc", 0) != 0):
            errors.append("invalid quota replay or resource limit")
        spec = JAVA[case]
        if ref["steps"] != spec["steps"]:
            errors.append("unexpected step count")
        if (run["classes"], run["runtime_jars"]) != (spec["classes"], spec["runtime_jars"]):
            errors.append("unexpected compiler output")
        if case == JAVA_CASES["jdbc"]["instance_id"]:
            log = (path / "commands.log").read_text()
            step = min(LIMITS[case])
            if "BUILD SUCCESS" not in log.partition(f"### step {step}\n")[2].partition(f"### step {step+1}\n")[0]:
                errors.append(f"missing Maven success at step {step}")
    elif run.get("policy") == "quota":
        plan = json.loads((path.parent / "plan.json").read_text())
        if plan.get("policy") != "quota" or run.get("plan_sha256") != hashlib.sha256(
                (path.parent / "plan.json").read_bytes()).hexdigest():
            errors.append("wrong quota plan")
        if (run.get("valid") is not True or run["errors"] or run.get("pid_limit_hits")
                or run.get("memory_failcnt") or run.get("oom_kill") or run.get("delay_scale") != 0):
            errors.append("invalid single-instance replay")
        if run["pipelines"] != ref["pipelines"]:
            errors.append("pipeline change")
        for name in ("changes.diff", "submitted.patch"):
            if not (path / name).is_file():
                errors.append("missing " + name)
    elif validate.outcome(run) != "matched" or run.get("memory_failcnt"):
        errors.append("execution error, timeout or resource limit")
    errors.extend(validate.compare(case, ref, run))
    for i in LIMITS[case]:
        if type(sizes[i-1]) is not int or sizes[i-1] <= 0:
            errors.append(f"{i}: invalid or empty output")
    for name, key in (("changes.diff", "patch_sha256"), ("submitted.patch", "artifact_sha256")):
        file = path / name
        if file.exists() and hashlib.sha256(file.read_bytes()).hexdigest() != run[key]:
            errors.append(f"{name} disagrees with recorded digest")
    return errors


def read_csv(path):
    with path.open(newline="") as f:
        yield from csv.DictReader(f)


def history():
    # The historical export has no PIPESTATUS or patch hashes. Even plausible
    # timings cannot certify these samples. Keep run keys for troubleshooting.
    groups = defaultdict(list)
    for r in read_csv(ROOT / "diagnosis/history.csv"):
        groups[r["sample"], r["case"], r["slot"], r["round"]].append(r)
    if not groups:
        raise ValueError("empty history")
    refs = {case: reference(case) for case in LIMITS if case not in JAVA}
    for (sample, case, slot, rnd), rows in groups.items():
        ref = refs[case]
        steps = [dict(step=int(r["step"]), seconds=float(r["seconds"]),
                      timeout=r["timed_out"] != "False") for r in rows]
        errors = ["no pipeline/patch evidence"] + timing(case, steps)
        if [s["step"] for s in steps] != list(range(1, ref["steps"] + 1)):
            errors.append("incomplete or reordered")
        mismatch = [f"{i}={r['rc']}" for i, (r, code) in enumerate(zip(rows, ref["codes"]), 1)
                    if int(r["rc"]) != code]
        if mismatch:
            errors.append("shell status mismatch " + ",".join(mismatch))
        print("FAIL", sample, case, slot, rnd, *errors, sep="\t")
    for path in sorted((ROOT / "sandbox").glob("*-trajectory-detail.csv")):
        for r in read_csv(path):
            case = r["trajectory_id"].removesuffix(".replay")
            reason = "no steps/pipeline/patch evidence"
            if int(r["n_timeout"]) or int(r["n_failed"]):
                reason += f", timeouts={r['n_timeout']}, failures={r['n_failed']}"
            print("FAIL", path.name, case, r["sandbox_index"], r["round_id"], reason, sep="\t")
    for r in read_csv(ROOT / "diagnosis/httpexpect_crosscheck.csv"):
        print("FAIL", r["series"], "httpexpect", "repeat=" + r["repeat"],
              "runs=" + r["runs"], "python127=" + r["all_three_python_rc127"],
              "go1=" + r["all_five_go_rc1"], "no per-run evidence", sep="\t")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--history", action="store_true", help="audit archived sandbox CSVs")
    parser.add_argument("runs", type=Path, nargs="*", help="one or more per-replay directories")
    args = parser.parse_args()
    if args.history == bool(args.runs):
        parser.error("supply replay directories or --history")
    if args.history:
        history()
        return 1
    failed = False
    for path in args.runs:
        try:
            errors = check(path)
        except (KeyError, OSError, ValueError, TypeError, IndexError) as exc:
            errors = [f"missing or malformed evidence: {exc}"]
        print("FAIL" if errors else "PASS", path.name, *errors, sep="\t")
        failed |= bool(errors)
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
