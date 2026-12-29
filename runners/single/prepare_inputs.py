"""Validate the projects listed in cases.json and stage files for the existing extract/seed tools."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import selection
from experiment import check_replay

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


def build(inputs, arch, manifest, *, base=BASE, environments=None):
    cases, files, catalog = {}, {}, {}
    for name, options in manifest.items():
        spec = selection.CATALOG[name]
        key = spec["instance_id"]
        extra = {}
        image = spec["images"][arch] or options.get("image")
        if spec["reference_sha256"][arch]:
            if not spec["images"][arch]:
                raise ValueError(f"{name}: published reference requires a pinned image")
            if spec["language"] != "java":
                relative = Path("reference") / arch / f"{key}.json"
                reference = (inputs / relative).read_bytes()
                files[base / "prep" / relative] = reference
            elif arch == "x86_64":
                relative = Path("x86-b/reference") / f"{key}.json"
                reference = (inputs / relative).read_bytes()
                files[base / relative] = reference
            else:
                directory = ROOT / "datasets/arm-a-java-quota-20261225/raw/quota"
                reference = (directory / name / "reference.json").read_bytes()
            require_hash(reference, spec["reference_sha256"][arch], key + " reference")
            ref = json.loads(reference)
            if ref["image"] != image.split("@")[1]:
                raise ValueError(f"{key}: wrong image")
        else:
            ref = check_replay.reference(key)
        if spec["language"] == "java":
            extra["settings_sha256"] = hashlib.sha256((BASE / "suite/settings.xml").read_bytes()).hexdigest()
        if (ref["instance_id"], ref["steps"]) != (key, spec["steps"]):
            raise ValueError(f"{key}: wrong workload or step count")
        raw = (inputs / f"{key}.replay.json").read_bytes()
        files[base / "suite/traces" / f"{key}.json"] = convert(raw, spec, ref)
        if not image:  # Trace-only verification before local images are available.
            continue
        cases[name] = dict(spec, images={arch: image})
        catalog[key] = dict(instance_id=key, language=spec.get("language", "java"),
                            workdir=spec["workdir"], arch=ARCH[arch], commit=spec["source_commit"],
                            image=image, digest=image.split("@")[1], **extra)
    if len(cases) == len(manifest):
        files[base / "prep/catalog.json"] = (json.dumps(catalog, indent=2, sort_keys=True) + "\n").encode()
        prepared = manifest
        if environments and "sandbox" not in environments:
            prepared = dict(environments=environments, cases=manifest)
        files[base / "prep/cases.json"] = (json.dumps(prepared, indent=2) + "\n").encode()
    return cases, files


def stage(inputs, arch, cases, files, templates, *, sandbox=True):
    rows = ["case,image,template_id"]
    for case, spec in cases.items():
        template = templates[case]
        if (sandbox or template) and not re.fullmatch(r"tpl-[A-Za-z0-9_-]+", template or ""):
            raise ValueError(f"provide a valid template for {case}")
        rows.append(",".join([spec["image_case"], spec["images"][arch].split("@")[1], template]))
    supplied = [t for t in templates.values() if t]
    if len(set(supplied)) != len(supplied):
        raise ValueError("workloads require distinct templates")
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", type=Path, help="private directory containing cases.json and traces")
    parser.add_argument("--arch", choices=ARCH, default=os.uname().machine)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--verify-only", action="store_true", help="check traces without writing")
    mode.add_argument("--extract", action="store_true", help="also extract and seed all selected images")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        inputs = args.inputs.resolve(strict=True)
        if inputs.is_relative_to(ROOT):
            raise ValueError("keep the private input directory outside the checkout")
        if args.arch not in ARCH or (args.extract and args.arch != os.uname().machine):
            raise ValueError("unsupported architecture or cross-architecture extraction")
        manifest, counts = selection.load_config(inputs, ready=not args.verify_only, arch=args.arch)
        cases, files = build(inputs, args.arch, manifest, environments=counts["environments"])
        for name in manifest:
            image = cases[name]["images"][args.arch] if name in cases else "trace only"
            print(name, image, flush=True)
        if not args.verify_only:
            stage(inputs, args.arch, cases, files, {k: v["template"] for k, v in manifest.items()},
                  sandbox="sandbox" in counts["environments"])
        if args.extract:
            ids = [case["instance_id"] for case in cases.values()]
            subprocess.run([sys.executable, "-B", "suite/prepare.py", "extract", "--root", str(BASE), *ids],
                           cwd=BASE, check=True, umask=0o022)
            subprocess.run([sys.executable, "-B", "suite/seed.py", "--keep-image-jdk", *ids], cwd=BASE, check=True, umask=0o022)
    except (KeyError, TypeError, ValueError, OSError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
