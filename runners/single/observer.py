"""Read one authorized host process on the replay host (Linux cgroup v1).

Masks are kernel list strings. issues records missing evidence and policy drift.
pages partitions numa_maps N* counts by VMA: shared (maps permission 's'),
private anon, file without anon, mixed file+anon, or other (including races).
policy_pages and policy_vmas group the same mappings by memory policy, even
when a mapping has no resident pages. mapmax_gt1_pages overlaps pages: these
are entire mappings containing a multiply mapped page. memory_numa_stat is
separate cgroup accounting. None of these counts measures memory traffic.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

MEMS={"aarch64":"0-3","x86_64":"0-7"}[os.uname().machine]

def _groups(proc):
    groups = {}
    for row in (proc / "cgroup").read_text().splitlines():
        _, controllers, name = row.split(":", 2)
        for ctl in {"cpuset", "memory", "cpu"}.intersection(controllers.split(",")):
            if not name.startswith("/") or ".." in Path(name).parts:
                raise ValueError("invalid cgroup")
            groups[ctl] = Path("/sys/fs/cgroup") / ctl / name.lstrip("/")
    return groups


def _private_worker(group):
    # The native wrapper creates a unique leaf; Docker uses its full ID.
    return group and re.fullmatch(r"native55-[\w.-]+|[0-9a-f]{64}|docker-[0-9a-f]{64}\.scope", group.name)


def _status(proc):
    fields = {}
    for line in (proc / "status").read_text(errors="replace").splitlines():
        key, _, value = line.partition(":")
        if key in ("Name", "VmRSS", "Cpus_allowed_list", "Mems_allowed_list"):
            fields[key] = value.strip()
    return fields


def find_java(pid: int) -> int | None:
    """Return the largest resident Java PID in this replay's private leaf."""
    groups = _groups(Path(f"/proc/{pid:d}"))
    cpu = groups.get("cpu")
    if not _private_worker(cpu):
        return None
    members = (cpu / "cgroup.procs").read_text().split()
    if str(pid) not in members:
        return None
    best, largest = None, 0
    for member in members:
        proc = Path("/proc") / member
        try:
            if _groups(proc) != groups:
                continue
            status = _status(proc)
        except (FileNotFoundError, ProcessLookupError):
            continue  # A short command exited while enumerating the leaf.
        if status.get("Name") == "java" and "VmRSS" in status:
            rss = int(status["VmRSS"].split()[0])
            if rss > largest:
                best, largest = int(member), rss
    return best


def _nodes(fields):
    return {k: int(v) for k, v in fields.items() if re.fullmatch(r"N\d+", k)}


def _maps(proc, result):
    with (proc / "maps").open(errors="replace") as stream:
        permissions = {int(line.partition("-")[0], 16): line.split(None, 2)[1][3] for line in stream}
    sizes = set()
    with (proc / "numa_maps").open(errors="replace") as stream:
        for row in stream:
            start, mode, *tokens = row.split()
            fields = dict(t.split("=", 1) for t in tokens if "=" in t)
            access = permissions.get(int(start, 16))
            anon = int(fields.get("anon", 0)) > 0
            if access == "s":
                kind = "shared"
            elif access == "p" and "file" in fields:
                kind = "mixed" if anon else "file"
            elif access == "p" and anon:
                kind = "anon"
            else:
                kind = "other"
            counts = result["policy_vmas"]
            counts[mode] = counts.get(mode, 0) + 1
            buckets = [result["pages"][kind], result["policy_pages"].setdefault(mode, {})]
            if int(fields.get("mapmax", 0)) > 1:
                buckets.append(result["mapmax_gt1_pages"])
            if "kernelpagesize_kB" in fields:
                sizes.add(int(fields["kernelpagesize_kB"]))
            for node, n in _nodes(fields).items():
                for bucket in buckets:
                    bucket[node] = bucket.get(node, 0) + n
    result["kernel_page_sizes_kb"] = sorted(sizes)


def snapshot(pid: int, policy: str) -> dict:
    """The process must retain the entire inherited CPU and memory masks."""
    proc = Path(f"/proc/{pid:d}")
    issues = []
    result = dict(policy=policy, issues=issues, policy_pages={}, policy_vmas={},
                  pages={k: {} for k in ("anon", "file", "mixed", "shared", "other")},
                  mapmax_gt1_pages={}, memory_numa_stat={})
    if policy != "quota":
        issues.append("unknown policy")
        return result
    try:
        status = _status(proc)
        result.update(cpus_allowed=status["Cpus_allowed_list"], mems_allowed=status["Mems_allowed_list"])
        groups = _groups(proc)
        cpuset = groups["cpuset"]
        for key, filename in (("cpuset_cpus", "cpuset.cpus"), ("cpuset_mems", "cpuset.mems"),
                              ("effective_mems", "cpuset.effective_mems")):
            result[key] = (cpuset / filename).read_text().strip()
        expected = MEMS
        result["effective_cpus"] = (cpuset/"cpuset.effective_cpus").read_text().strip()
        for key in ("cpus_allowed", "cpuset_cpus", "effective_cpus"):
            if result[key] != "0-383":
                issues.append(f"{key} expected 0-383, got {result[key]}")
        result["cpu"] = cpu_state(proc)
        for key in ("mems_allowed", "cpuset_mems", "effective_mems"):
            if result[key] != expected:
                issues.append(f"{key} expected {expected}, got {result[key]}")
        _maps(proc, result)
        modes = result["policy_vmas"]
        if not modes:
            issues.append("empty numa_maps")
        for mode in modes:
            if mode != "default":
                issues.append(f"unexpected memory policy {mode}")
        memory = groups.get("memory")
        dedicated = memory and (_private_worker(memory) or memory.name.startswith("bench-vmm-"))
        if dedicated and (memory / "memory.numa_stat").exists():
            for row in (memory / "memory.numa_stat").read_text().splitlines():
                category, *values = row.split()
                name = category.split("=")[0]
                if name in ("total", "file", "anon", "unevictable"):
                    result["memory_numa_stat"][name] = _nodes(dict(v.split("=") for v in values))
        if _groups(proc) != groups:
            issues.append("cgroup changed during snapshot")
    except (OSError, KeyError, ValueError, IndexError) as exc:
        source = Path(exc.filename).name if isinstance(exc, OSError) and exc.filename else "NUMA evidence"
        issues.append(f"incomplete {source} ({type(exc).__name__})")
    return result

def cpu_state(proc, leaf=None):
    """Read quota/counters from this task's CPU controller, independently of cpuset."""
    group = _groups(proc)["cpu"]
    if leaf is not None and group != leaf:
        raise RuntimeError("task outside expected CPU cgroup")
    child=re.fullmatch("quota-replay-[a-f0-9]{32}",group.name)
    platform=group.parent if child else group
    if not (_private_worker(group) or (platform.parent == Path("/sys/fs/cgroup/cpu/cube_sandbox/sandbox")
            and platform.name.isdecimal())):
        raise RuntimeError("unexpected CPU cgroup for this workload")
    status = _status(proc)
    values = dict(cpus=status["Cpus_allowed_list"], mems=status["Mems_allowed_list"],
                  quota_us=int((group/"cpu.cfs_quota_us").read_text()),
                  period_us=int((group/"cpu.cfs_period_us").read_text()))
    if (values["cpus"], values["mems"], values["quota_us"], values["period_us"]) != ("0-383",MEMS,200000,100000):
        raise RuntimeError("CPU, memory mask or CFS limits drifted: " + str(values))
    parent = group.parent
    while parent != Path("/sys/fs/cgroup"):
        quota=int((parent/"cpu.cfs_quota_us").read_text())
        if quota != -1 and not (child and parent==platform and quota>=2*int((parent/"cpu.cfs_period_us").read_text())):
            raise RuntimeError("unexpected parent CPU quota")
        parent = parent.parent
    values["cpu_ns"] = int((group/"cpuacct.usage").read_text())
    stats = dict(line.split() for line in (group/"cpu.stat").read_text().splitlines())
    values.update({k: int(stats[k]) for k in ("nr_periods", "nr_throttled", "throttled_time")})
    return values
