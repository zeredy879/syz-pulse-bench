"""Offline tests for native Harbor dataset materialization and publication state."""

from __future__ import annotations

import datetime as dt
import json
import tempfile
import tomllib
import unittest
from pathlib import Path

import fake_upstream
from spb.capture import capture
from spb.config import load_config
from spb.harbor_publish import (compute_task_digest, dataset_content_hash,
                                materialize, publish)
from spb.audit import audit
from spb.harbor_publish import load_state
from spb.release import release
from spb.snapshots import (load_reference, snapshot_document, write_reference,
                           write_snapshot)


class HarborPublishTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="spb-harbor-"))
        self.config = load_config()
        self.catalog = self.tmp / "catalog" / "tasks.jsonl"
        self.screens = self.tmp / "catalog" / "screens.jsonl"
        self.release_path = self.tmp / "catalog" / "release.json"
        self.store = fake_upstream.FakeArtifactStore(self.tmp / "artifacts")
        self.source = fake_upstream.FakeSource()
        now = dt.datetime(2026, 12, 11, tzinfo=dt.timezone.utc)
        self.capture = capture(
            self.config, source=self.source, store=self.store,
            catalog_path=self.catalog, screen_path=self.screens, now=now)
        self.record = self.capture.records[0]
        uploads = self.capture.uploads
        self.text_cache = {
            "report": uploads[self.record["texts"]["report"]["path"]].decode(),
            "config": uploads[self.record["texts"]["config"]["path"]].decode(),
        }
        self.released = release(
            self.config, catalog_path=self.catalog, release_path=self.release_path,
            upload=False, text_cache=self.text_cache,
            package_cache=self.tmp / "packages")
        self.release_document = json.loads(self.release_path.read_text())

    def test_release_is_content_addressed_and_idempotent(self):
        first = self.release_path.read_bytes()
        again = release(
            self.config, catalog_path=self.catalog, release_path=self.release_path,
            upload=False, text_cache=self.text_cache,
            package_cache=self.tmp / "packages")
        self.assertFalse(again["changed"])
        self.assertEqual(self.released["release_id"], again["release_id"])
        self.assertEqual(first, self.release_path.read_bytes())

    def test_materialize_writes_harbor_dataset(self):
        build = self.tmp / "harbor"
        result = materialize(self.config, self.release_document, build,
                             package_cache=self.tmp / "packages")
        self.assertEqual(result["tasks"][self.record["task_id"]]["harbor_name"],
                         f"zeredy879/{self.record['task_id']}")
        manifest = tomllib.loads((build / "dataset.toml").read_text())
        self.assertEqual(manifest["dataset"]["name"], "zeredy879/syz-pulse-bench")
        self.assertEqual(len(manifest["tasks"]), 1)
        task_ref = manifest["tasks"][0]
        self.assertEqual(task_ref["name"], f"zeredy879/{self.record['task_id']}")
        self.assertRegex(task_ref["digest"], r"^sha256:[0-9a-f]{64}$")
        expected = dataset_content_hash(
            [result["tasks"][self.record["task_id"]]["harbor_digest"]])
        self.assertEqual(result["dataset_content_hash"], expected)
        task_dir = build / self.record["task_id"]
        task_config = tomllib.loads((task_dir / "task.toml").read_text())
        self.assertEqual(task_config["task"]["name"], f"zeredy879/{self.record['task_id']}")
        self.assertEqual(compute_task_digest(task_dir),
                         result["tasks"][self.record["task_id"]]["harbor_digest"])

    def test_missing_credentials_records_pending_state(self):
        state_path = self.tmp / "catalog" / "harbor-publication.json"
        result = publish(
            self.config, self.release_document,
            build_dir=self.tmp / "harbor-pending",
            package_cache=self.tmp / "packages",
            state_path=state_path, allow_missing_credentials=True)
        self.assertEqual(result["status"], "pending")
        self.assertEqual(result["exit_code"], 0)
        state = json.loads(state_path.read_text())
        self.assertEqual(state["status"], "pending")
        self.assertIn("credentials-missing", state["error"])
        self.assertIn(self.record["task_id"], state["tasks"])

    def test_audit_reports_pending_harbor_state(self):
        state_path = self.tmp / "catalog" / "harbor-publication.json"
        publish(
            self.config, self.release_document,
            build_dir=self.tmp / "harbor-audit",
            package_cache=self.tmp / "packages",
            state_path=state_path, allow_missing_credentials=True)
        state = load_state(state_path)
        materialized = materialize(self.config, self.release_document,
                                   self.tmp / "harbor-audit2",
                                   package_cache=self.tmp / "packages")
        document = snapshot_document(
            self.config, self.release_document, materialized["tasks"],
            materialized["dataset_content_hash"], state,
            catalog_path=self.catalog,
            created_at=self.release_document["created_at"])
        snapshot_dir = self.tmp / "catalog" / "snapshots"
        write_snapshot(document, snapshot_dir)
        reference = self.tmp / "catalog" / "reference-snapshot.json"
        write_reference(document, reference)
        ref_doc = json.loads(reference.read_text())
        ref_doc["snapshot_path"] = str(snapshot_dir / f"{document['release_id']}.json")
        reference.write_text(json.dumps(ref_doc, sort_keys=True, indent=1) + "\n")
        report = audit(
            self.config, catalog_path=self.catalog, release_path=self.release_path,
            remote=False, harbor=True, state_path=state_path,
            snapshot_dir=snapshot_dir, reference_file=reference)
        self.assertTrue(report["ok"], report["findings"])
        self.assertEqual(report["harbor"]["state"]["status"], "pending")
        self.assertTrue(any("HARBOR_API_KEY" in warning
                            for warning in report["warnings"]))

    def test_snapshot_and_reference(self):
        build = self.tmp / "harbor-snap"
        materialized = materialize(self.config, self.release_document, build,
                                   package_cache=self.tmp / "packages")
        state = {"status": "pending", "tags": ["latest", self.release_document["release_id"]]}
        document = snapshot_document(
            self.config, self.release_document, materialized["tasks"],
            materialized["dataset_content_hash"], state,
            catalog_path=self.catalog,
            created_at=self.release_document["created_at"])
        path, created = write_snapshot(document, self.tmp / "catalog" / "snapshots")
        self.assertTrue(created)
        self.assertTrue(path.is_file())
        _, created_again = write_snapshot(document, self.tmp / "catalog" / "snapshots")
        self.assertFalse(created_again)
        changed = dict(document, task_count=0)
        with self.assertRaises(Exception):
            write_snapshot(changed, self.tmp / "catalog" / "snapshots")
        reference_path = self.tmp / "catalog" / "reference-snapshot.json"
        write_reference(document, reference_path)
        reference = load_reference(reference_path)
        self.assertEqual(reference["snapshot_id"], document["snapshot_id"])


if __name__ == "__main__":
    unittest.main()
