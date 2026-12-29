"""End-to-end single-instance runs with private per-experiment inputs."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

import calibrate
import experiment
import prepare_inputs
import selection
from prepare_inputs import BASE, ROOT

HERE = Path(__file__).resolve().parent


def snapshot(inputs, work):
    # A previous baseline supplies machine identity and manual evidence only.
    # Every measured field is read again on this host.
    previous = inputs / "preflight.json"
    saved = json.loads(previous.read_text()) if previous.is_file() else {}
    cmd = [sys.executable, "-IB", ROOT / "experiment-checks/env_snapshot.py",
           "--out", work / "preflight.json"]
    machine = os.environ.get("MACHINE_SHA256") or saved.get("machine_id_sha256")
    if machine:
        cmd.extend(["--machine-id-sha256", machine])
    prefetch = os.environ.get("PREFETCH_EVIDENCE") or saved.get("manual", {}).get("prefetch")
    if prefetch:
        cmd.extend(["--manual", "prefetch=" + prefetch])
    subprocess.run(cmd, check=True)


def image_root(key, spec):
    """Use a matching prepared image or populate an immutable per-image cache."""
    config = Path("prep/configured") / (key + ".json")
    digest = hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()
    cache = BASE / "prep/single-cache" / digest
    for root in (BASE, cache):
        if (root / config).is_file() and (root / "bases" / key).is_dir():
            info = json.loads((root / config).read_text())
            if all(info.get(k) == v for k, v in spec.items()):
                return root
    (cache / "prep").mkdir(parents=True, exist_ok=True)
    (cache / "suite").mkdir(exist_ok=True)
    shutil.copyfile(BASE / "suite/settings.xml", cache / "suite/settings.xml")
    (cache / "prep/catalog.json").write_text(json.dumps({key: spec}))
    subprocess.run([sys.executable, "-B", BASE / "suite/prepare.py", "extract",
                    "--root", cache, key], cwd=cache, check=True, umask=0o022)
    subprocess.run([sys.executable, "-B", BASE / "suite/seed.py", "--keep-image-jdk", key],
                   cwd=cache, check=True, umask=0o022)
    return cache


def prepare(inputs, work, manifest, counts, arch):
    private = work / "inputs"
    private.mkdir(mode=0o700)
    calibrate.write_new(private / "cases.json", dict(**counts, cases=manifest))
    calibrate.images(private, arch, [])
    selected = selection.load(private, arch=arch)
    data = work / "prepared"
    cases, files = prepare_inputs.build(inputs, arch, selected, base=data, environments=counts["environments"])
    for spec in cases.values():
        trace = spec["instance_id"] + ".replay.json"
        shutil.copyfile(inputs / trace, private / trace)
    prepare_inputs.stage(private, arch, cases, files, {k: v["template"] for k, v in selected.items()},
                         sandbox="sandbox" in counts["environments"])
    subprocess.run(["gcc", "-O2", "-static", "-o", data / "meter", HERE / "meter.c"], check=True)
    (data / "bases").mkdir()
    (data / "prep/configured").mkdir()
    catalog = json.loads((data / "prep/catalog.json").read_text())
    for key, spec in catalog.items():
        root = image_root(key, spec)
        config = Path("prep/configured") / (key + ".json")
        shutil.copyfile(root / config, data / config)
        (data / "bases" / key).symlink_to((root / "bases" / key).resolve(strict=True))
    return private


def stage(work, env, name, script, *args):
    print(f"[{name}] {work.name}", flush=True)
    command = [sys.executable, "-B", HERE / script, *args]
    with (work / (name + ".log")).open("x") as log:
        with subprocess.Popen(command, env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, errors="replace") as proc:
            for line in proc.stdout:
                print(line, end="", flush=True)
                log.write(line)
                log.flush()
            if proc.wait():
                raise subprocess.CalledProcessError(proc.returncode, command)


def execute(work, inputs, commit, qemu):
    env = dict(os.environ, SINGLE_INPUTS=str(inputs))
    env.setdefault("CUBE_VERSION_FILE", "/usr/local/services/cubetoolbox/VERSION.txt")
    extra = ["--qemu", *map(str, qemu)] if qemu else []
    stage(work, env, "check", "run.py", "check", work.name, *extra)
    stage(work, env, "calibrate", "calibrate.py", "run", work.name, *extra)
    print("[approve] 自动复核校准记录及原始证据", flush=True)
    calibrate.approve(work, commit, automatic=True)
    for mode in ("trial", "measure"):
        stage(work, env, mode, "run.py", mode, work.name, *extra)
    stage(work, env, "analyze", "analyze.py", work.name)


def launch(inputs, name=None, qemu=None, dry_run=False):
    arch = os.uname().machine
    work = experiment.directory(ROOT, name or time.strftime("%Y%m%d-%H%M%S-") + arch)
    manifest, counts = selection.load_config(inputs, ready=False, image_pool=True)
    envs = counts["environments"]
    print("配置", inputs / "cases.json", "\n输出", work, flush=True)
    print("项目", " -> ".join(manifest))
    print("环境", ", ".join(envs), "每项目另有 1 次裸机校准")
    print(f"每个所选环境试跑 1 次，预热 {counts['warmup']} 次，正式测量 {counts['rounds']} 次")
    if dry_run:
        return
    if "sandbox" in envs:
        for key, options in manifest.items():
            if not options.get("template"):
                raise ValueError(f"{key}: missing sandbox template in cases.json")
    commit = experiment.revision(ROOT)
    with (BASE / "single.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        work.mkdir(mode=0o700, parents=True)
        try:
            snapshot(inputs, work)
            private = prepare(inputs, work, manifest, counts, arch)
            execute(work, private, commit, qemu)
        except Exception:
            print(f"已停止，保留本次记录 {work}", file=sys.stderr)
            raise
    print("完成", work / "results/summary.csv", work / "results/comparison.csv")
