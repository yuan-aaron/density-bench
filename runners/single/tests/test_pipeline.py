"""Offline checks for the unattended entry point and its stage boundaries."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pipeline
import selection


class PipelineTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.inputs = self.root / "inputs"
        self.inputs.mkdir()
        self.work = self.root / "experiment"
        self.work.mkdir()
        self.image = "local/datree@sha256:" + "a" * 64
        self.lock = {"urql": "ts@sha256:" + "b" * 64, "datree": self.image}
        (self.inputs / "images.aarch64.json").write_text(json.dumps(self.lock))
        self.config = {"environments": ["sandbox"], "cases": {"datree": {"template": "tpl-test"}}}
        self.write_config()

    def write_config(self):
        (self.inputs / "cases.json").write_text(json.dumps(self.config))

    def test_clean_process_cli_and_import_order(self):
        single = Path(__file__).resolve().parents[1]
        result = subprocess.run([single.parents[1] / "run-single", "--dry-run", "--inputs",
                                 self.inputs, "example"], check=True, text=True, capture_output=True)
        self.assertIn("sandbox", result.stdout)
        self.assertIn("perf-results/example", result.stdout)
        subprocess.run([sys.executable, "-B", "-c",
                        "import run, pipeline; assert callable(pipeline.calibrate.approve); "
                        "assert callable(pipeline.calibrate.write_new)"], cwd=single, check=True)

    def test_preview_never_touches_platform_or_creates_results(self):
        with patch.object(pipeline, "ROOT", self.root), patch("subprocess.run") as cmd:
            pipeline.launch(self.inputs, "preview", dry_run=True)
            cmd.assert_not_called()
            self.assertFalse((self.root / "perf-results").exists())

    def test_image_pool_and_no_sandbox(self):
        self.config.update(environments=["container"], cases={"datree": {}})
        self.write_config()
        cases, counts = selection.load_config(self.inputs, arch="aarch64", image_pool=True)
        self.assertEqual(cases["datree"], {"template": "", "image": self.image})
        self.assertEqual(counts["environments"], ["container"])
        with self.assertRaisesRegex(ValueError, "image lock"):
            selection.load(self.inputs, arch="aarch64")
        self.config["cases"]["datree"]["image"] = "wrong@sha256:" + "c"*64
        self.write_config()
        with self.assertRaisesRegex(ValueError, "conflicting"):
            selection.load_config(self.inputs, arch="aarch64", image_pool=True)

    def test_frozen_inputs_are_private_and_reusable(self):
        key = selection.CATALOG["datree"]["instance_id"]
        (self.inputs / (key + ".replay.json")).write_text("{}")
        (self.inputs / "images.csv").write_text("old data")
        data = self.root / "cached"
        (data / "bases" / key).mkdir(parents=True)
        (data / "prep/configured").mkdir(parents=True)
        (data / "prep/configured" / (key + ".json")).write_text("{}")
        for env in ("native", "container", "sandbox"):
            with self.subTest(env=env), patch.object(pipeline.calibrate, "inspect_image", return_value=self.image), \
                    patch.object(pipeline.prepare_inputs, "convert", return_value=b"verified"), \
                    patch.object(pipeline, "image_root", return_value=data), patch("subprocess.run"):
                self.config.update(environments=[env], cases={"datree": {"template": "tpl-test"} if env == "sandbox" else {}})
                self.write_config()
                work = self.work / env
                work.mkdir()
                manifest, counts = selection.load_config(self.inputs, ready=False, arch="aarch64", image_pool=True)
                private = pipeline.prepare(self.inputs, work, manifest, counts, "aarch64")
                chosen = selection.load(private, arch="aarch64")
                self.assertEqual(chosen, selection.load(work / "prepared/prep", arch="aarch64"))
                self.assertEqual((private / "images.csv").read_text().splitlines()[1].split(",")[-1],
                                 "tpl-test" if env == "sandbox" else "")
                self.assertEqual((self.inputs / "images.csv").read_text(), "old data")
                self.assertEqual(json.loads((self.inputs / "images.aarch64.json").read_text()), self.lock)

    def test_stage_order_and_failure_stop(self):
        with patch.object(pipeline, "stage") as stage, patch.object(pipeline.calibrate, "approve") as approve:
            pipeline.execute(self.work, self.inputs, "rev", [12, 34])
            self.assertEqual([c.args[2] for c in stage.call_args_list], ["check", "calibrate", "trial", "measure", "analyze"])
            for c in stage.call_args_list[:-1]:
                self.assertEqual(c.args[-3:], ("--qemu", "12", "34"))
            approve.assert_called_once_with(self.work, "rev", automatic=True)
            stage.reset_mock()
            approve.side_effect = ValueError("changed evidence")
            with self.assertRaisesRegex(ValueError, "changed evidence"):
                pipeline.execute(self.work, self.inputs, "rev", None)
            self.assertEqual(stage.call_count, 2)

    def test_stage_keeps_failure_log(self):
        script = self.root / "fail.py"
        script.write_text("print('failed probe')\nraise SystemExit(12)")
        with self.assertRaises(subprocess.CalledProcessError) as caught:
            pipeline.stage(self.work, os.environ, "probe", script)
        self.assertEqual(caught.exception.returncode, 12)
        self.assertIn("failed probe", (self.work / "probe.log").read_text())
