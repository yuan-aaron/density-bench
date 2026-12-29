"""Exercise the calibration gates offline with one archived ARM Java run."""
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import calibrate
import experiment
import selection
from experiment import check_replay


def write(path, obj):
    path.write_text(json.dumps(obj))


class CalibrationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name) / "arm"
        self.work.mkdir()
        self.spec = selection.CATALOG["refine"]
        self.source = experiment.ROOT / "datasets/arm-a-java-quota-20261225/raw/quota/refine"

    def test_local_docker_pins_only_the_requested_repo_and_arch(self):
        write(self.work / "cases.json", {"kong": {"template": "tpl-kong"}})
        image = "host:5000/local/kong@sha256:" + "a"*64
        info = dict(Architecture="arm64", Os="linux", RepoDigests=[image, "other@sha256:"+"b"*64])
        with patch("subprocess.check_output", return_value=json.dumps([info])):
            with self.assertRaisesRegex(ValueError, "architecture"):
                calibrate.inspect_image("host:5000/local/kong:tag", "x86_64")
            calibrate.images(self.work, "aarch64", ["kong=host:5000/local/kong:tag"])
            with self.assertRaises(FileExistsError):
                calibrate.images(self.work, "aarch64", ["kong=host:5000/local/kong:tag"])
        self.assertEqual(selection.load(self.work, arch="aarch64")["kong"]["image"], image)
        with self.assertRaisesRegex(ValueError, "immutable"):
            selection.load(self.work, arch="x86_64")

    def fixture(self):
        write(self.work / "cases.json", {"refine": {"template": "tpl-refine"}})
        write(self.work / "preflight.json", {})
        image = self.spec["images"]["aarch64"]
        seed = self.source / "reference.json"
        plan = dict(case="refine", arch="aarch64", template="tpl-refine", policy="quota",
                    git_commit="fixture", trace_sha256=self.spec["trace_sha256"],
                    reference_sha256=calibrate.sha(seed), seed_sha256=calibrate.sha(seed),
                    image_ref=image, image_sha256=image.split("@")[1], platform="test",
                    source_sha256=json.loads(seed.read_text())["source_sha256"], projects=["refine"],
                    qemu=None, snapshot_sha256="test", preflight_sha256=calibrate.sha(self.work / "preflight.json"),
                    workload=self.spec, configured_sha256="fixture", experiment=self.work.name)
        for mode in ("check", "calibrate", "trial"):
            batch = self.work / "raw" / (mode + "-refine")
            batch.mkdir(parents=True)
            write(batch / "plan.json", dict(plan, mode=mode))
            for name in ("before.json", "after.json"):
                write(batch / name, {})
            write(batch / "verified.json", {"clock_sha256": "clock", "valid": True})
            if mode == "check":
                continue
            if mode == "calibrate":
                self.native = batch / "native-0"
                self.native.mkdir()
                for filename in ("steps.jsonl", "before.txt", "after.txt"):
                    shutil.copyfile(self.source / "native-0" / filename, self.native / filename)
                (self.native / "commands.log").write_text("offline fixture")
                shutil.copyfile(seed, batch / "reference.json")
                record = json.loads((self.source / "native-0/result.json").read_text())
                record.update(phase=mode, artifacts=self.spec["artifacts"],
                              plan_sha256=calibrate.sha(batch / "plan.json"))
                write(self.native / "result.json", record)
            else:
                self.trial = batch
                shutil.copyfile(seed, batch / "seed.json")
                shutil.copyfile(self.native / "result.json", batch / "reference.json")
        self.candidate = calibrate.candidate(self.work, "fixture")
        write(self.work / "candidate.json", self.candidate)

    def test_review_is_required_and_locks_the_native_result(self):
        self.fixture()
        key = self.spec["instance_id"]
        with self.assertRaises(FileNotFoundError):
            check_replay.reference(key, self.trial)
        calibrate.approve(self.work, "fixture")
        path = self.trial / "plan.json"
        plan = json.loads(path.read_text())
        plan.update(baseline_sha256=calibrate.sha(self.work / "approved.json"),
                    reference_sha256=calibrate.sha(self.native / "result.json"))
        write(path, plan)
        ref = check_replay.reference(key, self.trial)
        self.assertEqual(ref["artifacts"]["classes"], 722)
        self.assertGreater(self.candidate["cases"]["refine"]["observed_seconds"]["41"], 2.5)
        write(path, dict(plan, environments=["sandbox"]))
        with self.assertRaisesRegex(ValueError, "calibration inputs changed"):
            check_replay.reference(key, self.trial)
        write(path, dict(plan, rounds=3))
        with self.assertRaisesRegex(ValueError, "calibration inputs changed"):
            check_replay.reference(key, self.trial)
        write(path, plan)
        (self.native / "result.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "native reference changed"):
            check_replay.reference(key, self.trial)

    def test_cannot_approve_edited_evidence(self):
        self.fixture()
        (self.native / "commands.log").write_text("different")
        with self.assertRaisesRegex(ValueError, "changed since review"):
            calibrate.approve(self.work, "fixture")
        self.assertFalse((self.work / "approved.json").exists())

    def test_explicit_grouping_and_limits(self):
        for spec in selection.CATALOG.values():
            self.assertEqual(set(spec["images"]), {"x86_64", "aarch64"})
            self.assertEqual(set(spec["reference_sha256"]), set(spec["images"]))
            self.assertTrue(spec["min_seconds"])
            self.assertIn("artifacts", spec)
            experiment.breakdown(spec, [])
        rows = [dict(step=n, seconds=1) for n in range(1, 50)]
        self.assertEqual(experiment.breakdown(self.spec, rows), dict(maven_s=2, java_s=2, other_s=45))
