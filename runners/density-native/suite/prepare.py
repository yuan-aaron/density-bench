"""Extract image filesystems for replay without executing container code.
Optional catalogue from external image lists and manifest: prepare.py catalog --repo INPUT_ROOT
Place catalog.json in <root>/prep; then run: python3 prepare.py extract --root <root>
SWR cache misses require umoci 0.6.0 in <root>/prep. No login or global installs.
Download umoci.linux.{arm64,amd64} from the opencontainers/umoci v0.6.0 release,
copy it to that directory as umoci and make it executable. Its hash is verified.
The catalogue may pin each Docker v2/OCI manifest via the digest field.
"""

import argparse
import csv
import datetime
import fcntl
import hashlib
import json
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path

SPECIAL = ("microsoft__mssql-jdbc-1838", "openrefine__openrefine-6161")
FIRST = [
    *SPECIAL,
    "alangpierce__sucrase-800",
    "alecthomas__kong-169",
    "hipparchus-math__hipparchus-266",
    "wikidata__wikidata-toolkit-717",
]
ARCH = {"aarch64": "arm64", "x86_64": "amd64"}
ENV_ALLOW = {
    "PATH",
    "LANG",
    "LANGUAGE",
    "LC_ALL",
    "JAVA_HOME",
    "JAVA_VERSION",
    "MAVEN_HOME",
    "MAVEN_CONFIG",
    "TZ",
    "_JAVA_OPTIONS",
    "GOROOT",
    "GOPATH",
    "GOBIN",
    "GOCACHE",
    "GOMODCACHE",
    "GO111MODULE",
    "GOTOOLCHAIN",
    "NODE_PATH",
    "NODE_VERSION",
    "NVM_DIR",
    "PNPM_HOME",
    "YARN_VERSION",
    "NODE_OPTIONS",
    "PYTHONPATH",
    "CHROME_BIN",
    "PUPPETEER_EXECUTABLE_PATH",
}


def write_json(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
    tmp.replace(path)


def catalog(repo, arch):
    label = "arm64" if arch == "arm64" else "x86"
    machine = {"arm64": "aarch64", "amd64": "x86_64"}[arch]
    images = (repo / f"images/verified-55-{label}.txt").read_text().splitlines()
    with (repo / "swerebench-offline-replays-master/verified-135/manifest.csv").open() as f:
        rows = {r["image_" + label]: r for r in csv.DictReader(f)}
    suite = Path(__file__).resolve().parent
    cases = json.loads((suite.parents[2] / "configs/single/workloads.json").read_text())
    java = {item["instance_id"]: item["images"][machine] for item in cases.values() if item["language"] == "java"}
    settings = hashlib.sha256((suite / "settings.xml").read_bytes()).hexdigest()
    out = {}
    for image in images:
        r = rows[image]
        name = r["instance_id"]
        if not re.fullmatch("[a-zA-Z0-9_.-]+", name) or not re.fullmatch(
            "/[a-zA-Z0-9_.-]+", r["workdir"]
        ):
            raise ValueError(name)
        item = {
            "arch": arch,
            "instance_id": name,
            "workdir": r["workdir"],
            "language": r["language"],
            "image": image,
            "commit": image.rsplit("-", 1)[1],
        }
        if name in SPECIAL:
            item.update(image=java[name], digest=java[name].split("@")[1], settings_sha256=settings)
        out[name] = item
    if len(out) != 55 or not set(FIRST) <= out.keys():
        raise ValueError("Unexpected selection")
    return out


def docker_export(spec, directory):
    image = spec["image"]
    status = subprocess.run(["docker", "image", "inspect", image], check=False, capture_output=True)
    if status.returncode:
        if b"No such" in status.stderr:
            return None
        raise RuntimeError("Docker image inspection failed")
    (item,) = json.loads(status.stdout)
    if item["Architecture"] != spec["arch"] or item["Os"] != "linux":
        raise RuntimeError("Platform mismatch")
    digests = {s.rsplit("@", 1)[-1] for s in item["RepoDigests"] or []}
    if spec.get("digest") and spec["digest"] not in digests:
        raise RuntimeError("Unexpected local digest")
    digest = spec.get("digest") or next(
        (
            v.split("@")[-1]
            for v in item["RepoDigests"] or []
            if v.startswith(image.rsplit(":", 1)[0] + "@")
        ),
        item["Id"],
    )
    cid = subprocess.check_output(
        ["docker", "create", "--pull=never", "--network", "none", item["Id"], "/bin/true"], text=True
    ).strip()
    try:
        directory.mkdir()
        with subprocess.Popen(["docker", "export", cid], stdout=subprocess.PIPE) as proc:
            try:
                subprocess.run(
                    [
                        "tar",
                        "-xpf",
                        "-",
                        "--numeric-owner",
                        "--delay-directory-restore",
                        "-C",
                        str(directory),
                    ],
                    stdin=proc.stdout,
                    check=True,
                )
            finally:
                proc.stdout.close()
            if proc.wait() != 0:
                raise RuntimeError("Export failed")
    finally:
        subprocess.run(["docker", "rm", "-v", cid], stdout=subprocess.DEVNULL, check=True)
    return {"digest": digest, "config_digest": item["Id"], "source": "docker-export"}, item["Config"]


def registry_export(spec, directory):
    """When a source tag is absent locally, stage an OCI bundle on the data disk."""
    host, repo_tag = spec["image"].split("/", 1)
    if host != "swr.cn-north-4.myhuaweicloud.com" or not repo_tag.startswith("kunpeng-ai/"):
        raise ValueError("Missing approved local image or unexpected registry")
    repo, tag = repo_tag.split(":")
    umoci = directory.parent.parent / "umoci"
    expected = {
        "arm64": "5cfd17f2e7a4bcf9ed67ea1b955ca893d200349b9ce6a3d3707dba415f458a1f",
        "amd64": "b51c267ec394499e42c6fde47f240b7b7dba57ea49df0b5acd304378b82a3b71",
    }
    if hashlib.sha256(umoci.read_bytes()).hexdigest() != expected[spec["arch"]]:
        raise RuntimeError("Check umoci.linux." + spec["arch"] + " v0.6.0")
    oci = directory.parent / "oci"
    blobs = oci / "blobs/sha256"
    blobs.mkdir(parents=True)
    host_url = "https://" + host
    url = host_url + "/v2/" + repo + "/"
    auth = (
        host_url
        + "/swr/auth/v2/registry/auth/?"
        + urllib.parse.urlencode({"service": "dockyard", "scope": "repository:" + repo + ":pull"})
    )
    with urllib.request.urlopen(auth, timeout=30) as f:
        obj = json.load(f)
        token = obj.get("token") or obj["access_token"]

    def request(path):
        req = urllib.request.Request(url + path)
        req.add_unredirected_header("Authorization", "Bearer " + token)
        req.add_header(
            "Accept",
            "application/vnd.docker.distribution.manifest.v2+json,application/vnd.docker.distribution.manifest.list.v2+json,application/vnd.oci.image.index.v1+json,application/vnd.oci.image.manifest.v1+json",
        )
        return urllib.request.urlopen(req, timeout=120)

    def manifest(ref):
        with request("manifests/" + ref) as res:
            data = res.read()
            digest = "sha256:" + hashlib.sha256(data).hexdigest()
            if digest != (
                ref if ref.startswith("sha256:") else res.headers.get("Docker-Content-Digest")
            ):
                raise ValueError("Manifest digest mismatch")
            return json.loads(data), digest

    m, digest = manifest(spec.get("digest", tag))
    if "manifests" in m:
        (child,) = [
            x["digest"]
            for x in m["manifests"]
            if x.get("platform", {}).get("architecture") == spec["arch"]
            and x["platform"]["os"] == "linux"
        ]
        m, digest = manifest(child)

    def download(desc):
        h = desc["digest"]
        if not re.fullmatch("sha256:[0-9a-f]{64}", h):
            raise ValueError("Unsupported layer digest")
        target = blobs / h[7:]
        if target.exists():
            return target
        for attempt in range(3):
            try:
                calc = hashlib.sha256()
                start = time.monotonic()
                with request("blobs/" + h) as src, target.open("wb") as dest:
                    while chunk := src.read(1024 * 1024):
                        calc.update(chunk)
                        dest.write(chunk)
                        time.sleep(max(0, dest.tell() / (24 * 1024**2) - (time.monotonic() - start)))
                if target.stat().st_size != desc["size"] or calc.hexdigest() != h[7:]:
                    raise ValueError("Layer verification failed")
                return target
            except (OSError, ValueError):
                if attempt == 2:
                    raise
                time.sleep(2 * (attempt + 1))

    config = json.loads(download(m["config"]).read_bytes())
    if config["architecture"] != spec["arch"] or config["os"] != "linux":
        raise RuntimeError("Platform mismatch")
    m["config"]["mediaType"] = "application/vnd.oci.image.config.v1+json"
    for layer in m["layers"]:
        download(layer)
        if layer["mediaType"] == "application/vnd.docker.image.rootfs.diff.tar.gzip":
            layer["mediaType"] = "application/vnd.oci.image.layer.v1.tar+gzip"
    m["mediaType"] = "application/vnd.oci.image.manifest.v1+json"
    data = json.dumps(m, separators=(",", ":")).encode()
    sha = hashlib.sha256(data).hexdigest()
    (blobs / sha).write_bytes(data)
    write_json(oci / "oci-layout", {"imageLayoutVersion": "1.0.0"})
    write_json(
        oci / "index.json",
        {
            "schemaVersion": 2,
            "manifests": [
                {
                    "mediaType": m["mediaType"],
                    "digest": "sha256:" + sha,
                    "size": len(data),
                    "annotations": {"org.opencontainers.image.ref.name": "rootfs"},
                }
            ],
        },
    )
    subprocess.run(
        [str(umoci), "raw", "unpack", "--image", str(oci) + ":rootfs", str(directory)], check=True
    )
    return {"digest": digest, "config_digest": m["config"]["digest"], "source": "swr-oci"}, config[
        "config"
    ]


def prepare(name, spec, root):
    prep = root / "prep"
    dest = root / "bases" / name
    ready = prep / "ready" / f"{name}.json"
    if dest.is_dir() and ready.exists():
        info = json.loads(ready.read_text())
        if not all(info.get(k) == v for k, v in spec.items()):
            raise RuntimeError("Stale input")
        return "reuse"
    if dest.exists() or ready.exists():
        raise RuntimeError("Partial destination; inspect before retry")
    if shutil.disk_usage(root).free < 25 * 1024**3:
        raise RuntimeError("Less than 25 GiB free")
    with tempfile.TemporaryDirectory(dir=prep, prefix="extract-") as temp:
        fs = Path(temp) / "rootfs"
        pair = docker_export(spec, fs)
        if not pair:
            pair = registry_export(spec, fs)
        details, cfg = pair
        wd = fs / spec["workdir"].lstrip("/")
        if wd.is_symlink() or not wd.is_dir() or not (wd / ".git").is_dir():
            raise ValueError("Project or .git missing")
        commit = subprocess.check_output(
            ["git", "-c", f"safe.directory={wd}", "-C", str(wd), "rev-parse", "HEAD"], text=True
        ).strip()
        if not commit.startswith(spec["commit"]):
            raise ValueError("Commit mismatch: " + commit)
        if spec.get("settings_sha256") and (
            hashlib.sha256((fs / "root/.m2/settings.xml").read_bytes()).hexdigest()
            != spec["settings_sha256"]
        ):
            raise ValueError("Maven settings mismatch")
        env = {
            e.partition("=")[0]: e.partition("=")[2]
            for e in cfg.get("Env") or []
            if e.partition("=")[0] in ENV_ALLOW
        }
        info = dict(spec, **details, env=env, head=commit)
        fs.rename(dest)
        write_json(ready, info)
    return details["source"]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    subs = p.add_subparsers(dest="mode", required=True)
    c = subs.add_parser("catalog")
    c.add_argument("--repo", type=Path, required=True)
    c.add_argument("--arch", choices=["arm64", "amd64"], default=ARCH.get(platform.machine()))
    c.add_argument("--output", type=Path, default=Path("catalog.json"))
    e = subs.add_parser("extract")
    e.add_argument("--root", type=Path, required=True)
    e.add_argument("cases", nargs="*")
    a = p.parse_args()
    if a.mode == "catalog":
        return write_json(a.output, catalog(a.repo, a.arch))
    root = a.root.resolve()
    prep = root / "prep"
    specs = json.loads((prep / "catalog.json").read_text())
    (prep / "ready").mkdir(exist_ok=True)
    (root / "bases").mkdir(exist_ok=True)
    lock = (prep / "prepare.lock").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    names = a.cases or FIRST + sorted(set(specs) - set(FIRST))
    failed = []
    for name in names:
        spec = specs[name]
        if (
            not re.fullmatch("[a-zA-Z0-9_.-]+", name)
            or "__" not in name
            or not re.fullmatch("/[a-zA-Z0-9][a-zA-Z0-9_.-]*", spec["workdir"])
            or spec["arch"] != ARCH[platform.machine()]
            or spec["instance_id"] != name
        ):
            raise ValueError(name)
        begin = time.monotonic()
        try:
            result = prepare(name, spec, root)
        except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as ex:
            failed.append(name)
            result = f"failed {type(ex).__name__}: {ex}"
        print(
            datetime.datetime.now().isoformat(timespec="seconds"),
            name,
            result,
            round(time.monotonic() - begin, 2),
            flush=True,
        )
    print("done", len(names) - len(failed), "failed", failed)
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
