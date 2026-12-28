import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from prepare_inputs import convert, stage


class InputTests(unittest.TestCase):
    def test_converted_bytes_preserve_command_and_delay_and_drop_submit(self):
        raw = b'{"trajectory":[{"action":"ls","delay_time":1.2},{"action":"submit"}]}'
        digest = hashlib.sha256(raw).hexdigest()
        expected = dict(id="demo", language="java", workdir="/demo", source_sha256=digest,
                        steps=[{"action": "ls", "delay_time": 1.2}])
        data = (json.dumps(expected, indent=1) + "\n").encode()
        spec = dict(instance_id="demo", workdir="/demo", steps=1, trace_sha256=hashlib.sha256(data).hexdigest())
        ref = {"source_sha256": digest}
        self.assertEqual(convert(raw, spec, ref), data)
        with self.assertRaisesRegex(ValueError, "original trace"):
            convert(raw + b" ", spec, ref)
        with self.assertRaisesRegex(ValueError, "converted trace"):
            convert(raw, dict(spec, workdir="/wrong"), ref)

    def test_conflict_does_not_write_partial_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            csv = root / "images.csv"
            csv.write_text("existing")
            cases = {"jdbc": dict(image_case="mssql", images={"x86_64": "demo@sha256:example"})}
            with self.assertRaisesRegex(ValueError, "conflicting"):
                stage(root, "x86_64", cases, {root / "trace": b"test"}, {"jdbc": "tpl-new"})
            self.assertFalse((root / "trace").exists())
            self.assertEqual(csv.read_text(), "existing")
