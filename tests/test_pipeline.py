"""End-to-end offline test: capture -> release -> export -> audit."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import fake_upstream
from spb.capture import capture
from spb.config import load_config
from spb.export import export
from spb.release import release
from spb.catalog import load_catalog
from spb.audit import audit


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="spb-new-"))
        self.config = load_config()
        self.catalog = self.tmp / "catalog" / "tasks.jsonl"
        self.screens = self.tmp / "catalog" / "screens.jsonl"
        self.release_path = self.tmp / "catalog" / "release.json"
        self.store = fake_upstream.FakeArtifactStore(self.tmp / "artifacts")
        self.source = fake_upstream.FakeSource()

    def test_capture_release_export_audit(self):
        result = capture(
            self.config, source=self.source, store=self.store,
            catalog_path=self.catalog, screen_path=self.screens,
            now=__import__("datetime").datetime(
                2026, 12, 11, tzinfo=__import__("datetime").timezone.utc))
        self.assertEqual(len(result.records), 1)
        record = result.records[0]
        self.assertEqual(record["crash_class"], "KASAN")
        self.assertEqual(set(record["assets"]), {"kernel", "disk", "vmlinux", "mount_0"})
        self.assertTrue(record["texts"]["repro"]["path"].startswith("oracle/"))
        catalog = load_catalog(self.catalog)
        self.assertIn(record["task_id"], catalog)

        text_cache = {
            "report": record["texts"]["report"]["sha256"] and
            result.uploads[record["texts"]["report"]["path"]].decode(),
            "config": result.uploads[record["texts"]["config"]["path"]].decode(),
        }
        # release builds packages from the archived material bytes
        text_cache = {
            "report": next(raw for path, raw in result.uploads.items()
                           if path == record["texts"]["report"]["path"]).decode(),
            "config": next(raw for path, raw in result.uploads.items()
                           if path == record["texts"]["config"]["path"]).decode(),
        }
        released = release(
            self.config, catalog_path=self.catalog, release_path=self.release_path,
            upload=False, dry_run=False, text_cache=text_cache,
            package_cache=self.tmp / "packages")
        self.assertEqual(released["active_tasks"], 1)
        self.assertEqual(len(released["built"]), 1)
        manifest = json.loads(self.release_path.read_text())
        self.assertIn(record["task_id"], manifest["tasks"])

        out = self.tmp / "exported"
        exported = export(
            self.config, record["task_id"], out,
            release_path=self.release_path, catalog_path=self.catalog,
            package_cache=self.tmp / "packages",
            artifact_cache=self.tmp / "artifacts")
        self.assertEqual(exported["task_id"], record["task_id"])
        toml = (out / "task.toml").read_text()
        self.assertIn('network_mode = "no-network"', toml)
        self.assertFalse((out / "solution").exists())
        asset_hashes = {record["assets"][role]["sha256"]
                        for role in ("kernel", "disk", "mount_0")}
        present = {path.name for path in (out / "tests" / "assets").iterdir()}
        self.assertEqual(present, asset_hashes | {".keep"})

        report = audit(self.config, catalog_path=self.catalog,
                       release_path=self.release_path, remote=False, harbor=False)
        self.assertTrue(report["ok"], report["findings"])


if __name__ == "__main__":
    unittest.main()


class ReproArchTests(unittest.TestCase):
    def test_rejects_32bit_reproducer(self):
        from spb.targets import repro_targets_x86_64
        self.assertFalse(repro_targets_x86_64("int main(){return 0;}\n#define __NR_mmap2 192\n"))
        self.assertTrue(repro_targets_x86_64("#include <stdio.h>\nint main(){return 0;}\n"))

    def test_bad_catalog_line_is_rejected(self):
        from spb.catalog import read_jsonl, validate_task_record
        from spb.canonical import ContractError
        import tempfile
        from pathlib import Path
        path = Path(tempfile.mkdtemp()) / "tasks.jsonl"
        path.write_text('{"task_id":"spb-000000000000"}\n{"broken":\n')
        with self.assertRaises(ContractError):
            read_jsonl(path, validate_task_record)
