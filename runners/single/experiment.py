"""Keep all phases of a local single-instance experiment on the same reviewed inputs."""
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "experiment-checks"))
import check_replay
from env_snapshot import VOLATILE

SHARED = ("projects", "git_commit", "preflight_sha256", "arch", "platform", "qemu", "snapshot_sha256")

ENVIRONMENTS = ("native", "container", "sandbox")
# Warmup, then each permutation of the three environments once.
n, c, s = ENVIRONMENTS
ORDERS = (ENVIRONMENTS, ENVIRONMENTS, (s, c, n), (c, n, s), (c, s, n), (n, s, c), (s, n, c))


def directory(root, name):
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", name) or name == "native55":
        raise ValueError("use a new lowercase experiment name, e.g. 20261228-java-arm-a")
    path = root / "perf-results" / name
    if path.resolve() != path or (path / "raw").is_symlink():
        raise ValueError("experiment directory must stay inside the checkout")
    return path


def revision(root):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()

    if git("rev-parse", "--show-toplevel") != str(root.resolve()):
        raise ValueError("expected a checkout of density-bench")
    if git("status", "--porcelain", "--untracked-files=no"):
        raise ValueError("tracked files changed; commit or use a clean checkout")
    return git("rev-parse", "HEAD")


def verify_snapshot(path, expected):
    """Apply the same host baseline to live checks and offline review."""
    actual = json.loads(path.read_text())
    for key in expected.keys() - VOLATILE:
        if key not in actual or actual[key] != expected[key]:
            raise ValueError(f"{path.name}: missing or changed {key}")


def require_stage(raw, stage, case, inputs):
    previous = raw / f"{stage}-{case}"
    plan = json.loads((previous / "plan.json").read_text())
    verified = json.loads((previous / "verified.json").read_text())
    passed = verified.get("clock_sha256") if stage == "check" else verified.get("valid") is True
    if not passed or plan["experiment"] != raw.parent.name or plan["mode"] != stage or plan["case"] != case:
        raise ValueError(f"incomplete or mismatched {stage} for {case}")
    for key, value in inputs.items():
        if plan[key] != value:
            raise ValueError(f"{key} changed since {stage} for {case}")
    expected = json.loads((raw.parent / "preflight.json").read_text())
    for name in ("before.json", "after.json"):
        verify_snapshot(previous / name, expected)
    return previous


def require_previous(raw, mode, case, inputs):
    """All selected workloads must pass each earlier stage on the same host and revision."""
    shared = {key: inputs[key] for key in SHARED}
    catalog = check_replay.JAVA_CASES | check_replay.GO_TS_CASES
    if case not in inputs["projects"]:
        raise ValueError("project missing from experiment")
    for name in inputs["projects"]:
        spec = catalog[name]
        expected = inputs if name == case else dict(shared, workload=spec)
        initial = {k: v for k, v in expected.items() if k != "baseline_sha256"}
        if "seed_sha256" in initial:
            initial["reference_sha256"] = initial["seed_sha256"]
        require_stage(raw, "check", name, initial)
        if mode in ("trial", "measure"):
            calibration = require_stage(raw, "calibrate", name, initial)
            verify_run(calibration / "native-0", "calibrate", spec, "native", 0)
        if mode == "measure":
            batch = require_stage(raw, "trial", name, expected)
            for env in ENVIRONMENTS:
                path = batch / f"{env}-0"
                verify_run(path, "trial", spec, env, 0)


def verify_run(path, phase, spec, env, rep):
    record = json.loads((path / "result.json").read_text())
    if record["plan_sha256"] != hashlib.sha256((path.parent / "plan.json").read_bytes()).hexdigest():
        raise ValueError(f"sample from another batch: {path}")
    if (record["phase"], record["instance_id"], record["environment"], record["rep"]) != (
            phase, spec["instance_id"], env, rep):
        raise ValueError(f"mismatched sample: {path}")
    errors = check_replay.check(path)
    if errors:
        raise ValueError(f"{path}: {errors}")
    return record


def breakdown(spec, rows):
    """Disjoint step sets refer to the SHA-locked command sequence."""
    groups = spec["groups"]
    index = {}
    for group, numbers in groups.items():
        for number in numbers:
            if number in index or not 1 <= number <= spec["steps"]:
                raise ValueError(f"invalid or repeated step {number}")
            index[number] = group
    totals = {name + "_s": 0.0 for name in [*groups, "other"]}
    for row in rows:
        totals[index.get(row["step"], "other") + "_s"] += row["seconds"]
    return totals
