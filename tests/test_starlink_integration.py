"""Guard the post-research export path, trial masking and migrated evidence."""
import json
import tempfile
import unittest
from zipfile import ZipFile
from pathlib import Path

from protocols.starlink_ku.final_ledger import export_bundle, materialize
from protocols.starlink_ku.research_v1.evidence_registry import Registry, NoFreshHoldout
from protocols.starlink_ku.research_v1.history import import_baseline_claims
from protocols.starlink_ku.research_v1.policy import freeze_policy
from protocols.starlink_ku.research_v1.test_evidence_registry import CAP, pieces


class StarlinkIntegrationTests(unittest.TestCase):
    def setUp(self):
        context = tempfile.TemporaryDirectory()
        self.addCleanup(context.cleanup)
        self.run = Path(context.name)
        self.manifest = {
            "capture": {"input_level": "raw_iq", "sha256": CAP},
            "options": {"hide_mcs": [10]},
        }

    def test_construct_and_migrate_share_one_frozen_mask_per_run(self):
        policy = freeze_policy(self.manifest, self.run)
        self.assertIn(39, policy["hide_mcs"])
        self.assertEqual(policy["groups"]["39"], "construction")
        self.assertEqual(policy, freeze_policy(self.manifest, self.run))
        self.manifest["options"]["groups"] = {"10": "migration"}
        with self.assertRaisesRegex(ValueError, "policy changed"):
            freeze_policy(self.manifest, self.run)
        migration = self.run / "migration"
        migration.mkdir()
        policy = freeze_policy(self.manifest, migration)
        self.assertEqual(policy["hide_mcs"], [10])

    def test_ambiguous_and_inapplicable_trials_fail_before_reception(self):
        self.manifest["options"] = {"hide_mcs": [10, 39], "groups": {"39": "migration"}}
        with self.assertRaisesRegex(ValueError, "share a code space"):
            freeze_policy(self.manifest, self.run)
        self.manifest["capture"]["input_level"] = "observed_frequency_grid"
        with self.assertRaisesRegex(ValueError, "time-domain"):
            freeze_policy(self.manifest, self.run)

    def test_historical_claims_remain_spent_after_migration(self):
        examples = pieces()[:4]
        legacy = Registry(self.run / "legacy.sqlite3")
        try:
            legacy.reserve("past", CAP, 5, iter(examples))
            legacy.opened("past")
        finally:
            legacy.close()
        current = Registry(self.run / "current.sqlite3")
        self.addCleanup(current.close)
        for _ in range(2):
            import_baseline_claims(current, legacy.path)
        self.assertEqual(current.describe("past")["fresh_count"], 0)
        self.assertEqual(current.db.execute("SELECT count(*) FROM claims").fetchone()[0], 4)
        with self.assertRaises(NoFreshHoldout):
            current.reserve("new", CAP, 5, iter(examples))

    def make_word(self):
        (self.run / "receiver").mkdir()
        (self.run / "research").mkdir()
        key = dict(frame_id="T00", header_group="first", allocation_id=0, word_ordinal=0, mcs=10)
        ledger = dict(
            frames=[{"frame_id": "T00"}], allocations=[], counts={"declared": 1},
            words=[dict(key, decode_status="unresolved", reason="unknown profile")],
        )
        (self.run / "receiver/result.json").write_text(json.dumps(ledger))
        (self.run / "research/info.bin").write_bytes(b"i")
        (self.run / "research/full.bin").write_bytes(b"ii")
        return dict(key, decode_status="decoded", codeword_ref="full.bin", info_ref="info.bin",
                    codeword_bit_length=16, info_bit_length=8, evidence_role="holdout")

    def test_merge_keeps_original_and_requires_exact_identity(self):
        word = self.make_word()
        original = (self.run / "receiver/result.json").read_bytes()
        ledger = materialize(self.run, {"words": [word]})
        result = ledger["words"][0]
        self.assertEqual(result["origin_stage"], "research")
        self.assertEqual(result["evidence_role"], "holdout")
        self.assertEqual(ledger["counts"]["research_restored"], 1)
        self.assertEqual((self.run / "final" / result["info_ref"]).read_bytes(), b"i")
        self.assertEqual((self.run / "receiver/result.json").read_bytes(), original)
        for rows in ([word, word], [dict(word, mcs=39)], [dict(word, header_group="second")]):
            with self.assertRaises(ValueError):
                materialize(self.run, {"words": rows})

    def test_unconfirmed_candidate_does_not_fill_gap(self):
        word = self.make_word()
        word["decode_status"] = "candidate_only"
        ledger = materialize(self.run, {"words": [word]})
        self.assertEqual(ledger["counts"]["decoded"], 0)
        self.assertEqual(ledger["words"][0]["research_status"], "candidate_only")
        self.assertNotIn("info_ref", ledger["words"][0])

    def test_corrupt_bit_export_is_rejected(self):
        word = self.make_word()
        word["info_bit_length"] = 16
        with self.assertRaisesRegex(ValueError, "invalid info length"):
            materialize(self.run, {"words": [word]})

    def test_zip_contains_only_ledger_named_files_and_public_metadata(self):
        word = self.make_word()
        ledger = materialize(self.run, {"words": [word]})
        ledger["input"] = {"sha256": CAP, "hidden_mcs": [10]}
        final = self.run / "final"
        (final / "result.json").write_text(json.dumps(ledger))
        (final / "mac_summary.json").write_text("{}")
        (final / "bits/unrelated.bin").write_bytes(b"private")
        export_bundle(final)
        with ZipFile(final / "exports.zip") as archive:
            metadata = json.loads(archive.read("result.json"))
            self.assertEqual(metadata["input"], {"sha256": CAP})
            row = metadata["words"][0]
            self.assertEqual(row["bit_order"], "msb0")
            self.assertEqual(archive.read(row["info_ref"]), b"i")
            self.assertEqual(archive.read(row["codeword_ref"]), b"ii")
            self.assertNotIn("bits/unrelated.bin", archive.namelist())
