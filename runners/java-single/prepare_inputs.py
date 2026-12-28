"""Validate a pair of calibrated inputs and stage files for the existing extract/seed tools."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "runners/density-native"
ARCH = {"aarch64": "arm64", "x86_64": "amd64"}


def require_hash(data, expected, label):
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError(f"{label}: SHA-256 mismatch")


def convert(raw, spec, ref):
    key = spec["instance_id"]
    require_hash(raw, ref["source_sha256"], key + " original trace")
    steps = json.loads(raw)["trajectory"]
    if len(steps) != spec["steps"] + 1 or steps[-1]["action"].strip() != "submit":
        raise ValueError(f"{key}: unexpected step count or missing final submit")
    trace = dict(id=key, language=spec.get("language", "java"), workdir=spec["workdir"], source_sha256=ref["source_sha256"],
                 steps=[dict(action=s["action"], delay_time=s["delay_time"]) for s in steps[:-1]])
    # The exact JSON encoding is part of the reviewed input digest.
    data = (json.dumps(trace, indent=1, ensure_ascii=False) + "\n").encode()
    require_hash(data, spec["trace_sha256"], key + " converted trace")
    return data


def build(inputs, arch):
    cases = json.loads((ROOT / "configs/java-single.json").read_text())
    settings = (BASE / "suite/settings.xml").read_bytes()
    files, catalog = {}, {}
    for case, spec in cases.items():
        key = spec["instance_id"]
        if arch == "x86_64":
            relative = Path("x86-b/reference") / f"{key}.json"
            reference = (inputs / relative).read_bytes()
            files[BASE / relative] = reference
        else:
            reference = (ROOT / "datasets/arm-a-java-quota-20261225/raw/quota" / case / "reference.json").read_bytes()
        require_hash(reference, spec["reference_sha256"][arch], key + " reference")
        ref = json.loads(reference)
        image = spec["images"][arch]
        if (ref["instance_id"], ref["steps"], ref["image"]) != (key, spec["steps"], image.split("@")[1]):
            raise ValueError(f"{key}: wrong workload, step count or image")
        raw = (inputs / f"{key}.replay.json").read_bytes()
        files[BASE / "suite/traces" / f"{key}.json"] = convert(raw, spec, ref)
        catalog[key] = dict(instance_id=key, language="java", workdir=spec["workdir"], arch=ARCH[arch],
                            commit=spec["source_commit"], image=image, digest=ref["image"],
                            settings_sha256=hashlib.sha256(settings).hexdigest())
    files[BASE / "prep/catalog.json"] = (json.dumps(catalog, indent=2, sort_keys=True) + "\n").encode()
    return cases, files


def stage(inputs, arch, cases, files, templates):
    rows = ["case,image,template_id"]
    for case, spec in cases.items():
        template = templates[case]
        if not re.fullmatch(r"tpl-[A-Za-z0-9_-]+", template or ""):
            raise ValueError(f"provide a valid --{case}-template")
        rows.append(",".join([spec["image_case"], spec["images"][arch].split("@")[1], template]))
    if len(set(templates.values())) != len(templates):
        raise ValueError("the two workloads require distinct templates")
    files[inputs / "images.csv"] = ("\n".join(rows) + "\n").encode()
    # Check all destinations before writing. Never replace an existing calibration.
    for path, data in files.items():
        if path.resolve() != path or (path.exists() and path.read_bytes() != data):
            raise ValueError(f"conflicting or redirected output: {path}")
    for path, data in files.items():
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as stream:
                stream.write(data)


def build_go_ts(inputs, arch, lock=None):
    import experiment
    checks = experiment.check_replay
    cases, files, catalog = {}, {}, {}
    if lock is not None and (lock["arch"] != arch or set(lock["images"]) != set(checks.GO_TS_CASES)):
        raise ValueError("image lock does not match architecture or workloads")
    for name, spec in checks.GO_TS_CASES.items():
        key = spec["instance_id"]
        ref = checks.reference(key)
        raw = (inputs / f"{key}.replay.json").read_bytes()
        files[BASE / "suite/traces" / f"{key}.json"] = convert(raw, spec, ref)
        if lock is None:
            continue
        image = lock["images"][name]
        if not re.fullmatch(r"[a-z0-9][a-z0-9._:/-]*@sha256:[0-9a-f]{64}", image):
            raise ValueError(f"{name}: expected an immutable image reference")
        cases[name] = dict(spec, images={arch: image})
        catalog[key] = dict(instance_id=key, language=spec["language"], workdir=spec["workdir"],
                            arch=ARCH[arch], commit=spec["source_commit"], image=image,
                            digest=image.split("@")[1])
    if lock is not None:
        files[BASE / "prep/catalog.json"] = (json.dumps(catalog, indent=2, sort_keys=True) + "\n").encode()
    return cases, files


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", type=Path, help="private input directory outside the checkout")
    parser.add_argument("--arch", choices=ARCH, required=True)
    parser.add_argument("--verify-only", action="store_true", help="check calibration files without writing")
    parser.add_argument("--go-ts", action="store_true")
    parser.add_argument("--image-lock", type=Path)
    parser.add_argument("--httpexpect-template")
    parser.add_argument("--sucrase-template")
    parser.add_argument("--jdbc-template")
    parser.add_argument("--refine-template")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        inputs = args.inputs.resolve(strict=True)
        if inputs.is_relative_to(ROOT):
            raise ValueError("keep the private input directory outside the checkout")
        if args.go_ts:
            lock = json.loads(args.image_lock.read_text()) if args.image_lock else None
            if not args.verify_only and lock is None:
                parser.error("--go-ts staging requires --image-lock")
            cases, files = build_go_ts(inputs, args.arch, lock)
            if not cases:
                print("Verified both Go and TS traces only. No platform image lock supplied.")
        else:
            cases, files = build(inputs, args.arch)
        if not args.verify_only:
            stage(inputs, args.arch, cases, files, {name: getattr(args, name + "_template") for name in cases})
        for name, spec in cases.items():
            print(name, spec["images"][args.arch])
    except (KeyError, TypeError, ValueError, OSError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
