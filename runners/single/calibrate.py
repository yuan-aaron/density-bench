"""Inspect local images, run one native calibration and freeze it after review."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

import experiment
import run
import selection
from prepare_inputs import ARCH


def write_new(path, data):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as stream:
        json.dump(data, stream, indent=2)
        stream.write("\n")
    print(path)


def inspect_image(source, arch):
    if not re.fullmatch(r"[a-z0-9][A-Za-z0-9._:/@-]*", source):
        raise ValueError(f"invalid image name {source}")
    item, = json.loads(subprocess.check_output(["docker", "image", "inspect", source]))
    if item["Os"] != "linux" or item["Architecture"] != ARCH[arch]:
        raise ValueError(f"{source}: image architecture mismatch")
    repo = source.split("@")[0]
    if ":" in repo.rsplit("/", 1)[-1]:
        repo = repo.rsplit(":", 1)[0]
    # Docker may omit docker.io in its RepoDigests output.
    refs = item.get("RepoDigests") or []
    if repo.startswith("docker.io/"):
        refs = [("docker.io/" + ref if ref.startswith(repo[10:] + "@") else ref) for ref in refs]
    matches = {ref for ref in refs
               if ref.startswith(repo + "@") and re.fullmatch(r".+@sha256:[0-9a-f]{64}", ref)
               and ("@" not in source or ref == source)}
    if len(matches) != 1:
        raise ValueError(f"{source}: expected one matching RepoDigest, use the full repository name")
    return matches.pop()


def images(inputs, arch, overrides):
    manifest = selection.load(inputs, ready=False, arch=arch)
    custom = {}
    for item in overrides:
        name, _, source = item.partition("=")
        if name not in manifest or name in custom or not source:
            raise ValueError(f"expected one selected PROJECT=IMAGE per override: {item}")
        custom[name] = source
    locks = {}
    for name, options in manifest.items():
        spec = selection.CATALOG[name]
        fixed = spec["images"][arch] or options.get("image")
        source = custom.get(name) or fixed or spec["source_images"][arch]
        digest = inspect_image(source, arch)
        if fixed and fixed != digest:
            raise ValueError(f"{name}: pinned image mismatch")
        locks[name] = digest
        print(name, digest)
    write_new(inputs / f"images.{arch}.json", locks)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def candidate(work, commit):
    """Revalidate the entire calibration, including stage gates and raw evidence."""
    raw = work / "raw"
    manifest, counts = selection.load_config(work)
    shared = dict(**counts, projects=list(manifest), git_commit=commit, preflight_sha256=sha(work / "preflight.json"))
    cases = {}
    for name, options in manifest.items():
        spec = selection.CATALOG[name]
        batch = experiment.require_stage(raw, "calibrate", name, dict(shared, workload=spec))
        plan = json.loads((batch / "plan.json").read_text())
        shared.update({k: plan[k] for k in experiment.SHARED})
        arch = plan["arch"]
        image = spec["images"][arch] or options["image"]
        if (plan["template"] != options["template"] or plan["image_ref"] != image
                or plan["image_sha256"] != image.split("@")[1]
                or plan["trace_sha256"] != spec["trace_sha256"]):
            raise ValueError(f"{name}: wrong calibration inputs")
        fields = ("configured_sha256", "image_ref", "image_sha256", "template",
                  "seed_sha256", "reference_sha256", "trace_sha256")
        experiment.require_stage(raw, "check", name, dict(shared, workload=spec) | {k: plan[k] for k in fields})
        path = batch / "native-0"
        record = experiment.verify_run(path, "calibrate", spec, "native", 0)
        steps = [json.loads(line) for line in (path / "steps.jsonl").read_text().splitlines()]
        artifacts = record["artifacts"]
        if spec["artifacts"]:
            if artifacts != spec["artifacts"]:
                raise ValueError(f"{name}: wrong calibration artifacts")
        elif not re.fullmatch("[0-9a-f]{64}", artifacts.get("deps_sha256", "")):
            raise ValueError(f"{name}: missing dependency digest")
        cases[name] = dict(images={arch: image}, reference_sha256={arch: sha(path / "result.json")},
                           template=options["template"], trace_sha256=spec["trace_sha256"],
                           configured_sha256=plan["configured_sha256"], artifacts=artifacts,
                           min_seconds=spec["min_seconds"],
                           observed_seconds={k: steps[int(k)-1]["seconds"] for k in spec["min_seconds"]},
                           group_seconds=experiment.breakdown(spec, steps),
                           evidence={f: sha(path / f) for f in ("steps.jsonl", "commands.log", "before.txt", "after.txt")})
    return dict(shared, experiment=work.name, cases=cases)


def approve(work, commit, *, automatic=False):
    reviewed = json.loads((work / "candidate.json").read_text(), object_pairs_hook=selection.unique)
    if reviewed != candidate(work, commit):
        raise ValueError("calibration changed since review")
    if automatic:
        reviewed["approval_mode"] = "automatic"
    write_new(work / "approved.json", reviewed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    inspect = commands.add_parser("images", help="pin RepoDigests from local Docker, no pull")
    inspect.add_argument("--image", action="append", default=[], metavar="PROJECT=IMAGE")
    native = commands.add_parser("run", help="run one native replay per selected project after check")
    native.add_argument("experiment")
    native.add_argument("--qemu", nargs=2, type=int)
    commands.add_parser("approve", help="accept manually reviewed results").add_argument("experiment")
    args = parser.parse_args()
    try:
        if args.action == "images":
            inputs = Path(os.environ["SINGLE_INPUTS"]).resolve(strict=True)
            if inputs.is_relative_to(experiment.ROOT):
                raise ValueError("keep image locks outside the checkout")
            images(inputs, os.uname().machine, args.image)
            return
        work = experiment.directory(experiment.ROOT, args.experiment)
        commit = experiment.revision(experiment.ROOT)
        if args.action == "approve":
            approve(work, commit)
        else:
            inputs = Path(os.environ["SINGLE_INPUTS"]).resolve(strict=True)
            run.run("calibrate", work, inputs, args.qemu)
            write_new(work / "candidate.json", candidate(work, commit))
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
