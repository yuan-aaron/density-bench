"""Read the ordered private workload manifest without changing the Git checkout."""
import json
import re

from experiment import check_replay

CATALOG = check_replay.JAVA_CASES | check_replay.GO_TS_CASES


def unique(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"duplicate key in cases.json: {key}")
        obj[key] = value
    return obj


def load(directory, *, ready=True):
    manifest = json.loads((directory / "cases.json").read_text(), object_pairs_hook=unique)
    if not isinstance(manifest, dict) or not manifest:
        raise ValueError("cases.json must contain at least one project")
    templates = set()
    for name, options in manifest.items():
        if name not in CATALOG:
            raise ValueError(f"unknown project {name}, choose from {', '.join(CATALOG)}")
        pinned = "images" in CATALOG[name]
        fields = {"template"} if pinned else {"template", "image"}
        if not isinstance(options, dict) or options.keys() - fields:
            raise ValueError(f"{name}: expected fields {sorted(fields)}")
        if not ready:
            # Blank fields in the editable template are unset during preview.
            for field in fields:
                if options.get(field) == "":
                    del options[field]
        if not pinned and (ready or "image" in options):
            image = options.get("image")
            if not isinstance(image, str) or not re.fullmatch(r"[a-z0-9][a-z0-9._:/-]*@sha256:[0-9a-f]{64}", image):
                raise ValueError(f"{name}: expected an immutable image reference")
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
