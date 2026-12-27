import hashlib
import json
from pathlib import Path
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"examples"))
import ops_fixtures
from psm.ops_snapshot import validate, contract

class SyntheticOnly(unittest.TestCase):
    def test_first_joint_replay(self):
        """Match the independent first reply without needing a sibling checkout."""
        bundle = ops_fixtures.bundle()
        fixtures = Path(__file__).parent / "fixtures" / "l5"
        expected = json.loads((fixtures / "expected.json").read_bytes())
        raw = (fixtures / "diagnoses.jsonl").read_bytes().replace(b"\r\n", b"\n")
        for data, pin in (
            (bundle["contract.json"].encode(), "201151d4deac1939e4f45aa7913558723cdb8ad4f41348d2db6996dfea21144f"),
            (bundle["cases.jsonl"].encode(), "be9218c53d5dd6892a27a23a0caf54ef9785791ea5c7b9bb4b539216777aad2d"),
            (raw, "833d02c7321cda93830fae075346b4fc8461da2abc9075a8600e0d8d13d3cd32"),
        ):
            self.assertEqual(hashlib.sha256(data).hexdigest(), pin)
        ids = [json.loads(line)["case_id"] for line in bundle["cases.jsonl"].splitlines()]
        self.assertEqual(set(ids), set(expected))
        self.assertEqual(len(set(expected.values())), 17)
        self.assertEqual([json.loads(line) for line in raw.splitlines()], [
            {"case_id": key, "code": expected[key], "execute": False, "version": "v1"}
            for key in ids
        ])

    def test_reproducible_unlabelled_contract(self):
        first=ops_fixtures.bundle()
        self.assertEqual(first,ops_fixtures.bundle())
        cases=[json.loads(line) for line in first['cases.jsonl'].splitlines()]
        self.assertEqual(len({c["case_id"] for c in cases}),len(cases))
        self.assertFalse(contract()["output"]["required"]["execute"])
        for row in cases:
            self.assertNotIn("code",validate(row))
            self.assertNotIn("https:",json.dumps(row))
    def test_unknown_zero_and_false_are_distinct(self):
        for value in ("unknown","na","unobserved",0):
            self.assertEqual(validate(ops_fixtures.case(1,retrieval=dict(inflight=value)))["retrieval"]["inflight"],value)
        for incorrect in (dict(case_id="a real identifier"),dict(generation=0),dict(host=dict(online=0)),
                        dict(progress=dict(raw="forbidden")),dict(evidence=dict(items=False)),
                        dict(as_of="2025-10-01T11:00:00Z"),dict(extra=1)):
            with self.assertRaises(ValueError):ops_fixtures.case(2,**incorrect)
