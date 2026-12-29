"""Offline coverage for the public, manifest-driven entry points."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import experiment
import prepare_inputs
import run
import selection


class SelectionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.inputs = self.root / "inputs"
        self.inputs.mkdir()
        self.prep = self.root / "runners/density-native/prep"
        self.prep.mkdir(parents=True)
        self.work = self.root / "perf-results/test"
        self.work.mkdir(parents=True)
        (self.work / "preflight.json").write_text("{}")
        self.manifest = {
            "sucrase": {"template": "tpl-ts", "image": "ts@sha256:" + "a"*64},
            "jdbc": {"template": "tpl-jdbc"},
            "httpexpect": {"template": "tpl-go", "image": "go@sha256:" + "b"*64},
        }
        for directory in (self.inputs, self.prep):
            (directory / "cases.json").write_text(json.dumps(self.manifest))

    def test_default_six_projects_allow_blanks_only_in_preview(self):
        defaults = experiment.ROOT / "configs/single"
        self.assertEqual(selection.load(defaults, ready=False),
                         {"datree": {}, "konstraint": {}, "urql": {}, "happy-dom": {},
                          "jdbc": {}, "refine": {}})
        with self.assertRaisesRegex(ValueError, "immutable"):
            selection.load(defaults)
        for name, workdir in (("kong", "/kong"), ("zod", "/ts-to-zod")):
            self.assertEqual(selection.CATALOG[name]["workdir"], workdir)
            (self.inputs / "cases.json").write_text(json.dumps({name: {"image": "demo@sha256:" + "a"*64,
                                                                     "template": ""}}))
            with self.assertRaisesRegex(ValueError, "template"):
                selection.load(self.inputs)

    def test_duplicate_unknown_or_empty_manifest(self):
        for text in ('{}', '[]', '{"missing":{}}', '{"jdbc":{}, "jdbc":{}}', '{"refine":{"typo":1}}'):
            (self.inputs / "cases.json").write_text(text)
            with self.assertRaises(ValueError):
                selection.load(self.inputs, ready=False)

    def test_mixed_projects_in_order_and_changed_manifest_rejected(self):
        with patch.object(experiment, "ROOT", self.root), patch.object(subprocess, "run") as call:
            run.run("check", self.work, self.inputs)
            self.assertEqual([c.args[0][4] for c in call.call_args_list], list(self.manifest))
            self.assertEqual(selection.load(self.work), self.manifest)
            (self.inputs / "cases.json").write_text(json.dumps(dict(reversed(self.manifest.items()))))
            with self.assertRaisesRegex(ValueError, "changed"):
                run.run("trial", self.work, self.inputs)
            self.assertEqual(call.call_count, 3)

    def test_stop_after_first_failure(self):
        with patch.object(experiment, "ROOT", self.root), patch.object(subprocess, "run") as call:
            call.side_effect = subprocess.CalledProcessError(1, "worker")
            with self.assertRaises(subprocess.CalledProcessError):
                run.run("check", self.work, self.inputs)
            call.assert_called_once()

    def test_only_selected_projects_are_prerequisites(self):
        inputs = dict.fromkeys(experiment.SHARED)
        inputs["projects"] = ["sucrase"]
        with patch.object(experiment, "require_stage") as stage:
            experiment.require_previous(self.work / "raw", "calibrate", "sucrase", inputs)
            stage.assert_called_once_with(self.work / "raw", "check", "sucrase", inputs)

    def test_mixed_input_catalog_and_extraction(self):
        for name in self.manifest:
            key = selection.CATALOG[name]["instance_id"]
            (self.inputs / (key + ".replay.json")).write_text("{}")
        with patch.object(prepare_inputs, "convert", return_value=b"fixture"), \
                patch.object(prepare_inputs, "stage") as stage, patch.object(subprocess, "run") as call, \
                patch.object(sys, "argv", ["prepare_inputs.py", str(self.inputs), "--extract"]), \
                patch.object(prepare_inputs.os, "uname") as host, patch.object(prepare_inputs.os, "umask"):
            host.return_value.machine = "aarch64"
            prepare_inputs.main()
            ids = [selection.CATALOG[n]["instance_id"] for n in self.manifest]
            self.assertEqual(call.call_count, 2)
            for proc in call.call_args_list:
                self.assertEqual(proc.args[0][-3:], ids)
            files = stage.call_args.args[3]
            catalog = json.loads(files[prepare_inputs.BASE / "prep/catalog.json"])
            self.assertEqual(set(catalog), set(ids))
            self.assertEqual([catalog[k]["language"] for k in ids], ["ts", "java", "go"])
