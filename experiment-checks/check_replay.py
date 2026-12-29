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
try:
    import validate
finally:
    sys.path.pop(0)  # Do not shadow single/calibrate.py with suite/calibrate.py.

CATALOG = json.loads((REPO / "configs/single/workloads.json").read_text())
JAVA = {spec["instance_id"]: spec for spec in CATALOG.values() if spec["language"] == "java"}
LIMITS = {spec["instance_id"]: {int(i): t for i, t in spec["min_seconds"].items()}
          for spec in CATALOG.values()}
LOCK = {spec["instance_id"]: spec["seed_sha256"] for spec in CATALOG.values() if "seed_sha256" in spec}


def reference(case, batch=None):
    if case not in LIMITS:
        raise ValueError(f"unreviewed case: {case}")
    plan = {}
    if batch and (batch / "plan.json").exists():
        plan = json.loads((batch / "plan.json").read_text())
    quota = plan.get("policy") == "quota"
    if quota and plan.get("mode") not in ("check", "calibrate", "trial", "measure"):
        raise ValueError("unknown single-instance stage")
    formal = quota and plan["mode"] in ("trial", "measure")
    published = CATALOG[plan["case"]]["reference_sha256"][plan["arch"]] if quota else None
    if published or case in JAVA:
        expected = published or JAVA[case]["reference_sha256"][plan["arch"]]
        raw = (batch / ("seed.json" if formal else "reference.json")).read_bytes()
    else:
        expected = LOCK[case]
        raw = (ROOT / "kp/reference" / (case + ".json")).read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError(f"{case}: reference changed")
    ref = json.loads(raw)
    if quota:
        spec = CATALOG[plan["case"]]
        if (plan["workload"] != spec or spec["instance_id"] != case
                or plan["arch"] not in ("aarch64", "x86_64")
                or plan["seed_sha256"] != expected
                or (batch / ("seed.json" if formal else "reference.json")).read_bytes() != raw
                or plan["trace_sha256"] != spec["trace_sha256"]
                or plan["source_sha256"] != ref["source_sha256"]
                or not re.fullmatch(r"sha256:[0-9a-f]{64}", plan["image_sha256"])
                or not plan["image_ref"].endswith("@" + plan["image_sha256"])):
            raise ValueError("invalid platform image or workload lock")
        if published and (ref["image"] != plan["image_sha256"] or spec["images"][plan["arch"]] != plan["image_ref"]):
            raise ValueError("published image changed")
        ref = dict(ref, image=plan["image_sha256"])
        if formal:
            return approved_reference(batch, plan, ref)
        if plan["reference_sha256"] != expected:
            raise ValueError("calibration seed changed")
    return ref


def approved_reference(batch, plan, seed):
    """Bind formal runs to the reviewed native replay on this host."""
    work = batch.parent.parent
    raw = (work / "approved.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != plan["baseline_sha256"]:
        raise ValueError("approved baseline changed")
    lock = json.loads(raw)
    name, arch = plan["case"], plan["arch"]
    entry = lock["cases"][name]
    default_envs = ["native", "container", "sandbox"]
    if (lock["experiment"] != work.name or lock["projects"] != plan["projects"]
            or lock.get("warmup", 1) != plan.get("warmup", 1)
            or lock.get("rounds", 6) != plan.get("rounds", 6)
            or lock.get("environments", default_envs) != plan.get("environments", default_envs)
            or lock["git_commit"] != plan["git_commit"] or lock["arch"] != arch
            or lock["preflight_sha256"] != plan["preflight_sha256"]
            or entry["images"][arch] != plan["image_ref"]
            or entry["template"] != plan["template"]
            or entry["configured_sha256"] != plan["configured_sha256"]
            or entry["trace_sha256"] != plan["trace_sha256"]
            or entry["min_seconds"] != CATALOG[name]["min_seconds"]):
        raise ValueError("calibration inputs changed")
    native = work / "raw" / ("calibrate-" + name) / "native-0"
    result = (native / "result.json").read_bytes()
    if (hashlib.sha256(result).hexdigest() != entry["reference_sha256"][arch]
            or plan["reference_sha256"] != entry["reference_sha256"][arch]
            or (batch / "reference.json").read_bytes() != result):
        raise ValueError("native reference changed")
    for filename in ("steps.jsonl", "commands.log", "before.txt", "after.txt"):
        if hashlib.sha256((native / filename).read_bytes()).hexdigest() != entry["evidence"][filename]:
            raise ValueError(f"calibration evidence changed: {filename}")
    ref = json.loads(result)
    if (ref["valid"] is not True or ref["errors"] or ref["phase"] != "calibrate"
            or ref["environment"] != "native" or ref["artifacts"] != entry["artifacts"]
            or ref["image"] != plan["image_sha256"]
            or any(ref[k] != seed[k] for k in ("instance_id", "source_sha256", "steps",
                                                "codes", "pipelines", "patch_sha256", "artifact_sha256", "image"))):
        raise ValueError("native calibration disagrees with reviewed workload")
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
    if ref.get("phase") == "calibrate" and run.get("artifacts") != ref["artifacts"]:
        errors.append("calibrated artifacts changed")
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
        if (run["classes"], run["runtime_jars"]) != (spec["artifacts"]["classes"], spec["artifacts"]["runtime_jars"]):
            errors.append("unexpected compiler output")
        if case == CATALOG["jdbc"]["instance_id"]:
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
