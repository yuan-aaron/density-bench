"""Offline checks with synthetic command output. Never execute private traces."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import analyze
import experiment
import prepare_inputs
import selection
from experiment import check_replay as checks


GO_TS_CASES = {name: spec for name, spec in checks.CATALOG.items() if spec["language"] in ("go", "ts")}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def write(path, data):
    path.write_text(json.dumps(data))


class SingleTests(unittest.TestCase):
    def test_arch_and_image_locks(self):
        with tempfile.TemporaryDirectory() as tmp:
            inputs = Path(tmp)
            manifest = {name: {} for name in GO_TS_CASES}
            for name, spec in GO_TS_CASES.items():
                ref = checks.reference(spec["instance_id"])
                self.assertEqual(ref["steps"], spec["steps"])
                for step in checks.LIMITS[spec["instance_id"]]:
                    self.assertGreater(ref["stdout_sizes"][step - 1], 0)
                    self.assertTrue(ref["pipelines"][step - 1])
                    self.assertFalse(any(ref["pipelines"][step - 1]))
                (inputs / (spec["instance_id"] + ".replay.json")).write_bytes(b"bad")
            with self.assertRaisesRegex(ValueError, "original trace"):
                prepare_inputs.build(inputs, "aarch64", manifest)
            with patch.object(prepare_inputs, "convert", return_value=b"trace"):
                for arch, platform in prepare_inputs.ARCH.items():
                    images = {name: "demo/" + name + "@sha256:" + digest(name.encode())
                              for name in GO_TS_CASES}
                    write(inputs / "cases.json", {k: dict(image=v, template="tpl-"+k) for k, v in images.items()})
                    cases, files = prepare_inputs.build(inputs, arch, selection.load(inputs))
                    self.assertEqual(set(cases), set(images))
                    catalog = json.loads(files[prepare_inputs.BASE / "prep/catalog.json"])
                    self.assertEqual({v["arch"] for v in catalog.values()}, {platform})
                    self.assertTrue(all("settings_sha256" not in v for v in catalog.values()))
                    write(inputs / "cases.json", {"sucrase": {"image": "demo:latest"}})
                    with self.assertRaisesRegex(ValueError, "immutable"):
                        selection.load(inputs)

    def test_default_projects_have_successful_build_and_test(self):
        defaults = selection.load(experiment.ROOT / "configs/single", ready=False)
        for name in defaults.keys() & GO_TS_CASES.keys():
            spec = GO_TS_CASES[name]
            ref = checks.reference(spec["instance_id"])
            build, test = {
                "go": ("go_build", "go_test"),
                "ts": ("npm_compile" if name == "happy-dom" else "npm_build", "npm_test"),
            }[spec["language"]]
            for group in (build, test):
                with self.subTest(project=name, group=group):
                    pipes = [ref["pipelines"][i - 1] for i in spec["groups"][group]]
                    self.assertTrue(any(p and not any(p) for p in pipes))

    def test_steps_are_disjoint(self):
        for spec in GO_TS_CASES.values():
            rows = [dict(step=i, seconds=1) for i in range(1, spec["steps"] + 1)]
            self.assertEqual(sum(experiment.breakdown(spec, rows).values()), spec["steps"])
        with self.assertRaises(ValueError):
            experiment.breakdown(dict(steps=2, groups={"one": [1], "two": [1]}), [])

    def test_quota_checks_artifacts_and_nonfinal_pipeline_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            batch = Path(tmp)
            path = batch / "native-1"
            path.mkdir()
            spec = GO_TS_CASES["httpexpect"]
            key = spec["instance_id"]
            ref = checks.reference(key)
            ref.update(patch_sha256=digest(b"diff"), artifact_sha256=digest(b"patch"))
            raw = json.dumps(ref).encode()
            (batch / "reference.json").write_bytes(raw)
            pinned = "sha256:" + "a" * 64
            plan = dict(policy="quota", mode="calibrate", seed_sha256=digest(raw), arch="x86_64", case="httpexpect", workload=spec,
                        source_sha256=ref["source_sha256"], reference_sha256=digest(raw),
                        trace_sha256=spec["trace_sha256"], image_sha256=pinned, image_ref="demo@" + pinned)
            write(batch / "plan.json", plan)
            run = dict(ref, policy="quota", image=pinned, valid=True,
                       plan_sha256=digest((batch / "plan.json").read_bytes()))
            del run["launcher_rc"]
            write(path / "result.json", run)
            (path / "changes.diff").write_bytes(b"diff")
            (path / "submitted.patch").write_bytes(b"patch")
            steps = [dict(step=i+1, exit_code=rc, pipeline=run["pipelines"][i], seconds=3,
                          timeout=False, stdout_bytes=run["stdout_sizes"][i])
                     for i, rc in enumerate(run["codes"])]
            (path / "steps.jsonl").write_text("".join(json.dumps(s)+"\n" for s in steps))
            with patch.object(checks, "ROOT", batch), patch.dict(checks.LOCK, {key: digest(raw)}):
                (batch / "kp/reference").mkdir(parents=True)
                (batch / "kp/reference" / (key + ".json")).write_bytes(raw)
                self.assertEqual(checks.check(path), [])
                (path / "changes.diff").write_bytes(b"changed")
                self.assertTrue(checks.check(path))
                (path / "changes.diff").write_bytes(b"diff")
                run["pipelines"][96][0] = 1
                write(path / "result.json", run)
                self.assertIn("pipeline change", checks.check(path))
                write(batch / "plan.json", dict(plan, image_ref="different"))
                with self.assertRaisesRegex(ValueError, "image"):
                    checks.check(path)

    def test_comparison_uses_native_and_container_baselines(self):
        rows = [dict(language="go", case="httpexpect", metric="command_s", arch=arch,
                     environment=env, median_s=value * factor)
                for arch, factor in (("aarch64", 2), ("x86_64", 1))
                for env, value in zip(experiment.ENVIRONMENTS, (10, 12, 15))]
        result, = analyze.compare(rows)
        self.assertEqual(result["aarch64_sandbox_vs_native_pct"], 50)
        self.assertEqual(result["x86_64_sandbox_vs_container_pct"], 25)
        self.assertEqual(result["sandbox_arm_vs_x86_pct"], 100)
        with self.assertRaises(ValueError):
            list(analyze.compare(rows + rows))
        subset = [row for row in rows if row["environment"] == "sandbox"]
        result, = analyze.compare(subset)
        self.assertEqual(result["aarch64_sandbox"], 30)
        self.assertNotIn("aarch64_native", result)
        self.assertIsNone(result["aarch64_sandbox_vs_native_pct"])
        self.assertEqual(result["sandbox_arm_vs_x86_pct"], 100)

    def test_long_payload_and_pipeline_capture(self):
        import subprocess
        import payload

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            meter = root / "meter"
            meter.touch()
            trace = dict(language="ts", workdir="/sucrase",
                         steps=[dict(action="true | false | true")] * 132)
            directory = payload.prepare(root, trace, {}, meter)
            self.assertTrue((directory / "quota.cjs").exists())
            entry = (directory / "entry").read_text()
            self.assertIn("|131|132)", entry)
            self.assertNotIn("|133", entry)
            result = subprocess.run(["bash", directory / "132"], text=True, capture_output=True, check=True)
            self.assertIn("__REPLAY_PIPE__0 1 0", result.stderr)

    def test_full_summary_excludes_warmup_and_rechecks_totals(self):
        for counts in ({}, {"warmup": 0, "rounds": 1}, {"warmup": 1, "rounds": 3}, {"warmup": 2, "rounds": 3},
                       {"warmup": 0, "rounds": 1, "environments": ["sandbox"]},
                       {"warmup": 1, "rounds": 2, "environments": ["native", "sandbox"]}):
            with self.subTest(counts=counts):
                self.check_summary(counts)

    def check_summary(self, counts):
        warmup, rounds = counts.get("warmup", 1), counts.get("rounds", 6)
        envs = counts.get("environments", list(experiment.ENVIRONMENTS))
        # Simulate the two stage gates separately from per-run validation.
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            write(work / "preflight.json", {})
            write(work / "approved.json", {})
            image = "demo@sha256:" + "a"*64
            cases = {k: dict(image=image, template="tpl-"+k) for k in GO_TS_CASES}
            write(work / "cases.json", dict(**counts, cases=cases) if counts else cases)
            for name, spec in GO_TS_CASES.items():
                batch = work / "raw" / ("measure-" + name)
                batch.mkdir(parents=True)
                plan = dict(**counts, experiment=work.name, mode="measure", case=name, workload=spec,
                            git_commit="test", preflight_sha256=digest(b"{}"), arch="aarch64",
                            platform="test", qemu=None, snapshot_sha256="test", image_ref=image, projects=list(GO_TS_CASES),
                            seed_sha256="", baseline_sha256=digest(b"{}"), configured_sha256="", template="tpl-"+name, image_sha256="", reference_sha256="",
                            trace_sha256=spec["trace_sha256"])
                write(batch / "plan.json", plan)
                write(batch / "verified.json", {"valid": True})
                for file in ("before.json", "after.json"):
                    write(batch / file, {})
                for env in envs:
                    for rep in range(warmup + rounds):
                        seconds = 100 if rep < warmup else rep - warmup + 1
                        folder = batch / f"{env}-{rep}"
                        folder.mkdir()
                        steps = [dict(step=i+1, seconds=seconds) for i in range(spec["steps"])]
                        (folder / "steps.jsonl").write_text("".join(json.dumps(s)+"\n" for s in steps))
                        record = dict(plan_sha256=digest((batch / "plan.json").read_bytes()),
                                      phase="warmup" if rep < warmup else "measure", instance_id=spec["instance_id"],
                                      environment=env, rep=rep, command_s=spec["steps"] * seconds,
                                      external_s=4, setup_s=3, postcheck_s=1, cleanup_s=1, lifecycle_s=9,
                                      **experiment.breakdown(spec, steps))
                        write(folder / "result.json", record)
            with patch.object(experiment, "require_previous"), patch.object(checks, "check", return_value=[]):
                rows = analyze.summarize(work, "test")
                self.assertEqual({r["n"] for r in rows}, {rounds})
                self.assertEqual({r["environment"] for r in rows}, set(envs))
                self.assertEqual({r["sd_s"] is None for r in rows}, {rounds == 1})
                self.assertEqual({r["median_s"] for r in rows if r["metric"] == "command_s"},
                                 {(rounds + 1) / 2 * spec["steps"] for spec in GO_TS_CASES.values()})
                sample = work / f"raw/measure-zod/{envs[0]}-{warmup}/result.json"
                write(sample, dict(json.loads(sample.read_text()), tsc_s=0))
                with self.assertRaisesRegex(ValueError, "inconsistent tsc"):
                    analyze.summarize(work, "test")
