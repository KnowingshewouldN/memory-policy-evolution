import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from runtime import native, fact_values, text_limits
from runtime.gateway import BudgetLedger, BudgetBlocked
from optimization import optimizer
from proposal_feedback_compat import JointEngine
from proposal_prompts import ManagedPolicy, apply_edits
from proposal_joint_main import generate
from selection import local_decision, select, transitions
from feedback import select_examples
from scoring import reference_evidence_checks


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.base = ManagedPolicy(optimizer.ANCHOR, synthetic=True)
        self.engine = JointEngine(self.base)

    def test_budget_retains_unknown(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger"
            ledger = BudgetLedger(path, 10, 20, 3)
            ledger.begin("a", 6, 4)
            ledger.unknown("a")
            reopened = BudgetLedger(path, 10, 20, 3)
            with self.assertRaises(BudgetBlocked):
                reopened.begin("b", 5, 1)
            with self.assertRaises(BudgetBlocked):
                reopened.begin("a", 1, 1)
            reopened.begin("c", 4, 1)
            reopened.settle("c", 3, 1)

    def test_protected_prompt(self):
        candidate = apply_edits(self.engine, self.base,
                                [dict(op="append", target="", content="Rule A")], ())
        self.assertTrue(candidate.full.startswith(self.base.prefix))
        self.assertTrue(candidate.full.endswith(self.base.suffix))
        with self.assertRaises(optimizer.Invalid):
            apply_edits(self.engine, self.base,
                        [dict(op="append", target="", content="</editable_rules>")], ())

    def test_joint_edit(self):
        def reply(stage, system, user):
            self.assertIn("X0", user)
            return '{"mechanism":{"X0":"a"},"preserve":{"Y0":"b"},"edits":[{"op":"append","target":"policy","content":"Rule B"}]}'
        examples = [dict(case="X0", label="ERROR"), dict(case="Y0", label="SUCCESS")]
        with tempfile.TemporaryDirectory() as tmp, patch("proposal_prompts.manager_template", return_value="template"):
            candidate, _ = generate(self.engine, reply, 1, self.base, examples, [], "",
                                    lambda: None, (), Path(tmp))
            self.assertEqual(candidate.zone.strip(), "Rule B")
            self.assertEqual(self.base.zone, "")

    def test_abstention(self):
        items, audit = select_examples([(0, {}, '{"verdict":"abstain"}')], self.base, {})
        self.assertEqual(items, [])
        self.assertEqual(audit[0]["reason"], "abstain")

    def test_unknown_not_repair(self):
        rows = [dict(i=0, j=0, before="unknown", after="positive")]
        result = local_decision(rows, {(0, 0): "unknown"})
        self.assertFalse(result["eligible"])
        self.assertEqual(result["repaired"], 0)

    def test_gate(self):
        other = ManagedPolicy(optimizer.ANCHOR, zone="x", synthetic=True)
        rows = dict.fromkeys(range(10), "fail")
        def stats(p):
            return dict(split="V", policy_sha=p.sha, n=10, completed=10,
                        manifest_sha="x", passed=0, judgeable=10)
        points = dict.fromkeys(range(120), "unknown")
        for label, expected in [("fail", self.base), ("pass", other)]:
            decision, active = select(self.base, other, stats(self.base), stats(other),
                                      points, {**points, 0: label}, rows, rows)
            self.assertIs(active, expected)
            self.assertEqual(sum(decision["points"].values()), 120)
        with self.assertRaises(ValueError):
            transitions({0:"pass"}, {1:"pass"}, 1)

    def test_wire_types(self):
        self.assertEqual(fact_values.literal(False), "false")
        self.assertIsNone(fact_values.literal(float("inf")))
        self.assertEqual(native.illegal_existing_actions([dict(event="UPDATE", id="2")], ["1"]), ["A1"])
        self.assertEqual(text_limits.input_bytes({"text": "€"}), 3)
        self.assertEqual(len(reference_evidence_checks.fingerprint()), 64)

    def test_reject_duplicate_keys(self):
        with self.assertRaises(optimizer.Invalid):
            optimizer.strict_json('{"a":1,"a":2}')


if __name__ == "__main__":
    unittest.main()
