"""Exercise the stage boundaries without a Linux host or SDK."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import experiment


class ExperimentTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.raw = experiment.directory(self.root, "case-a") / "raw"
        self.trial = self.raw / "trial-jdbc"
        self.trial.mkdir(parents=True)
        for f in (self.raw.parent / "preflight.json", self.trial / "before.json", self.trial / "after.json"):
            f.write_text('{"model": "test"}')
        self.inputs = {"git_commit": "abc", "workload": {"steps": 56}}
        plan = dict(self.inputs, experiment="case-a", mode="trial", case="jdbc")
        (self.trial / "plan.json").write_text(json.dumps(plan))

    def test_measurement_needs_a_completed_trial_on_same_inputs(self):
        def require(**changes):
            return experiment.require_stage(self.raw, "trial", "jdbc", self.inputs | changes)

        with self.assertRaises(FileNotFoundError):
            require()
        marker = self.trial / "verified.json"
        marker.write_text('{"valid": false}')
        with self.assertRaises(ValueError):
            require()
        marker.write_text('{"valid": true}')
        self.assertEqual(require(), self.trial)
        with self.assertRaises(ValueError):
            require(git_commit="def")
        with self.assertRaises(ValueError):
            require(workload={"steps": 49})

        (self.trial / "after.json").write_text('{"model": "other"}')
        with self.assertRaises(ValueError):
            require()

    def test_snapshot_requires_the_same_manual_evidence_but_allows_load_changes(self):
        baseline = {"loadavg": "0.1", "prefetch": None, "manual": {"prefetch": "firmware, enabled"}}
        path = self.trial / "before.json"
        path.write_text(json.dumps(dict(baseline, loadavg="0.4", memory_limit_bytes="4096")))
        experiment.verify_snapshot(path, baseline)
        path.write_text(json.dumps(dict(baseline, manual={})))
        with self.assertRaisesRegex(ValueError, "manual"):
            experiment.verify_snapshot(path, baseline)
        del baseline["prefetch"]
        path.write_text(json.dumps(baseline))
        with self.assertRaisesRegex(ValueError, "prefetch"):
            experiment.verify_snapshot(path, dict(baseline, prefetch=None))

    def test_rejects_sample_from_another_plan(self):
        sample = self.trial / "native-0"
        sample.mkdir()
        (sample / "result.json").write_text('{"plan_sha256": "other-plan"}')
        with self.assertRaisesRegex(ValueError, "another batch"):
            experiment.verify_run(sample, "trial", experiment.check_replay.CATALOG["jdbc"], "native", 0)

    def test_private_data_cannot_redirect_the_output(self):
        for name in ("../other", "/tmp", "native55"):
            with self.assertRaises(ValueError):
                experiment.directory(self.root, name)
        (self.raw.parent.parent / "other").symlink_to(self.root)
        with self.assertRaises(ValueError):
            experiment.directory(self.root, "other")

    def test_revision_rejects_changes_to_tracked_inputs(self):
        def git(*args):
            return subprocess.check_output(["git", "-C", str(self.root), *args], text=True).strip()

        git("init", "-q")
        config = self.root / "config.json"
        config.write_text("{}")
        git("add", "config.json")
        git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
            "commit", "--no-gpg-sign", "-qm", "fixture")
        self.assertEqual(experiment.revision(self.root), git("rev-parse", "HEAD"))
        config.write_text('{"changed": true}')
        with self.assertRaises(ValueError):
            experiment.revision(self.root)

    def test_measure_rotates_positions_and_keeps_legacy_order(self):
        schedule = list(experiment.schedule("measure", 1, 3))
        self.assertEqual([phase for _, phase, _ in schedule], ["warmup"] + ["measure"] * 3)
        for column in zip(*(order for _, _, order in schedule[1:])):
            self.assertCountEqual(column, experiment.ENVIRONMENTS)
        orders = [order for _, _, order in experiment.schedule("measure", 0, 9)]
        self.assertEqual(len(set(orders[:6])), 6)
        self.assertEqual(orders[:6], list(experiment.ORDERS))
        self.assertEqual(orders[6:], [order for _, _, order in schedule[1:]])
        self.assertEqual(list(experiment.schedule("trial", 2, 3)), [(0, "trial", experiment.ENVIRONMENTS)])
        self.assertEqual(list(experiment.schedule("calibrate", 2, 3)), [(0, "calibrate", ("native",))])

    def test_schedule_only_selected_environments(self):
        self.assertEqual(list(experiment.schedule("trial", 2, 3, ["sandbox"])),
                         [(0, "trial", ("sandbox",))])
        self.assertEqual(list(experiment.schedule("measure", 1, 2, ["sandbox"])),
                         [(0, "warmup", ("sandbox",)), (1, "measure", ("sandbox",)),
                          (2, "measure", ("sandbox",))])
        orders = [order for _, _, order in experiment.schedule("measure", 0, 3, ["sandbox", "native"])]
        self.assertEqual(orders, [("native", "sandbox"), ("sandbox", "native"), ("native", "sandbox")])
        self.assertEqual(list(experiment.schedule("calibrate", 0, 1, ["sandbox"])),
                         [(0, "calibrate", ("native",))])
        with self.assertRaises(ValueError):
            list(experiment.schedule("trial", 0, 1, []))
        with self.assertRaises(ValueError):
            list(experiment.schedule("trial", 0, 1, ["native", "native"]))
