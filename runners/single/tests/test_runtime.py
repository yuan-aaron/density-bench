"""Offline regression tests for per-image runtime checks."""
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SINGLE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SINGLE))
import experiment
import payload


class RuntimeTests(unittest.TestCase):
    def test_python_marker_follows_trace(self):
        for command, required in (("go test ./...", False), ("cat python3.txt", False),
                                  ("cd src && python3 -c 'print(1)'", True),
                                  ("/usr/bin/python3 script.py", True)):
            with self.subTest(command=command), tempfile.TemporaryDirectory() as tmp:
                trace = dict(language="go", workdir="/demo", steps=[dict(action=command)])
                root = payload.prepare(Path(tmp), trace, {}, meter=Path(__file__))
                self.assertEqual((root / "needs-python3").exists(), required)

    @unittest.skipUnless(shutil.which("node"), "Node required")
    def test_quota_across_node_versions(self):
        for available, expected in (("undefined", 2), ("() => 8", 2), ("() => 1", 1)):
            js = """
                const os = require("os");
                os.cpus = () => Array(8);
                os.availableParallelism = %s;
                require("./quota.cjs");
                if (os.cpus().length !== 2 || os.availableParallelism() !== %d) process.exit(1);
            """ % (available, expected)
            subprocess.run(["node", "-e", js], cwd=SINGLE, check=True)

    def test_original_workspace_is_bound_to_exact_image_and_contents(self):
        spec = experiment.check_replay.CATALOG["vuex-smart-module"]
        digest, state = next(iter(spec["initial_workspace"].items()))
        experiment.verify_workspace(spec, digest, state)
        for field in ("workspace_sha256", "git_status_sha256"):
            with self.assertRaisesRegex(ValueError, field):
                experiment.verify_workspace(spec, digest, state | {field: "changed"})
        with self.assertRaisesRegex(ValueError, "dirty"):
            experiment.verify_workspace(spec, "other", state)
        experiment.verify_workspace(spec, "other", {"git_status_sha256": hashlib.sha256(b"").hexdigest()})

    def test_single_seed_preserves_image_jdk(self):
        path = SINGLE.parent / "density-native/suite/seed.py"
        spec = importlib.util.spec_from_file_location("test_seed", path)
        seed = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(seed)
        with tempfile.TemporaryDirectory() as tmp, patch.object(seed, "allow"):
            seed.root = root = Path(tmp)
            (root / "prep/ready").mkdir(parents=True)
            (root / "suite").mkdir()
            (root / "suite/settings.xml").write_text("<settings/>")
            repo = root / "bases/demo/root/.m2/repository"
            repo.mkdir(parents=True)
            (repo / "lib.jar").touch()
            info = dict(instance_id="demo", workdir="/demo", language="java",
                        env={"JAVA_HOME": "/opt/custom-jdk", "JAVA_VERSION": "custom"})
            (root / "prep/ready/demo.json").write_text(json.dumps(info))
            seed.prepare("demo", keep_image_jdk=True)
            self.assertEqual(json.loads((root / "prep/configured/demo.json").read_text()), info)
