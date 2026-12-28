"""Read the ordered private workload manifest without changing the Git checkout."""
import json
import os
import re

from experiment import check_replay

CATALOG = check_replay.CATALOG


def unique(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"duplicate key in cases.json: {key}")
        obj[key] = value
    return obj


def load(directory, *, ready=True, arch=None):
    manifest = json.loads((directory / "cases.json").read_text(), object_pairs_hook=unique)
    if not isinstance(manifest, dict) or not manifest:
        raise ValueError("cases.json must contain at least one project")
    arch = arch or os.uname().machine
    locks = directory / f"images.{arch}.json"
    images = json.loads(locks.read_text(), object_pairs_hook=unique) if locks.exists() else {}
    if locks.exists() and (not isinstance(images, dict) or list(images) != list(manifest)):
        raise ValueError("image lock and selected projects disagree")
    templates = set()
    for name, options in manifest.items():
        if name not in CATALOG:
            raise ValueError(f"unknown project {name}, choose from {', '.join(CATALOG)}")
        pinned = CATALOG[name]["images"].get(arch)
        fields = {"template"} if pinned else {"template", "image"}
        if not isinstance(options, dict) or options.keys() - fields:
            raise ValueError(f"{name}: expected fields {sorted(fields)}")
        if not ready or name in images:
            # An older blank image placeholder must not mask a collected digest.
            for field in fields:
                if options.get(field) == "":
                    del options[field]
        if name in images:
            if images[name] != (pinned or options.get("image", images[name])):
                raise ValueError(f"{name}: conflicting image lock")
            if not pinned:
                options["image"] = images[name]
        if not pinned and (ready or "image" in options):
            image = options.get("image")
            if not isinstance(image, str) or not re.fullmatch(r"[a-z0-9][a-z0-9._:/-]*@sha256:[0-9a-f]{64}", image):
                raise ValueError(f"{name}: expected an immutable image reference, run calibrate.py images")
        if ready or "template" in options:
            template = options.get("template")
            if not isinstance(template, str) or not re.fullmatch(r"tpl-[A-Za-z0-9_-]+", template):
                raise ValueError(f"{name}: expected a template ID starting with tpl-")
            if template in templates:
                raise ValueError("each project needs a distinct template")
            templates.add(template)
    return manifest


def require_same(left, right):
    if list(left.items()) != list(right.items()):
        raise ValueError("cases.json changed since preparation, use a new experiment and checkout")
