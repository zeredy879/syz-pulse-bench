"""End-to-end offline test: capture -> release -> export with embedded assets.

The released bench package carries only pointers to the evaluation-only
artifact dataset; ``spb export`` downloads the exact blobs and plants them in
both the agent environment and the verifier so that the exported task no longer
needs the artifact dataset at build time.  This test runs the whole pipeline
against ``tests/fake_upstream.py`` (no syzbot, no Hugging Face, no Docker) and
checks the resulting task directory and the package it came from.
"""

from __future__ import annotations

import datetime
import io
import json
import shutil
import tarfile
import tempfile
import tomllib
import unittest
from pathlib import Path

import fake_upstream
from spb.canonical import ContractError
from spb.capture import capture
from spb.config import load_config
from spb.export import export
from spb.harbor import package_digest
from spb.release import release

NOW = datetime.datetime(2026, 12, 11, tzinfo=datetime.timezone.utc)
#: Trees that receive an embedded copy of every public asset on export.
ASSET_TREES = ("environment", "tests")


class ExportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="spb-export-"))
        cls.config = load_config()
        cls.catalog = cls.tmp / "catalog" / "tasks.jsonl"
        cls.screens = cls.tmp / "catalog" / "screens.jsonl"
        cls.release_path = cls.tmp / "catalog" / "release.json"
        cls.package_cache = cls.tmp / "packages"
        cls.store = fake_upstream.FakeArtifactStore(cls.tmp / "artifacts")
        cls.source = fake_upstream.FakeSource()

        cls.capture = capture(
            cls.config, source=cls.source, store=cls.store,
            catalog_path=cls.catalog, screen_path=cls.screens, now=NOW)
        assert len(cls.capture.records) == 1, cls.capture.summary()
        cls.record = cls.capture.records[0]
        cls.task_id = cls.record["task_id"]
        # Release consumes the archived material bytes through the text cache;
        # no artifact or bench upload is involved in this test.
        cls.text_cache = {
            role: cls.capture.uploads[cls.record["texts"][role]["path"]].decode()
            for role in ("report", "config")
        }
        cls.released = release(
            cls.config, catalog_path=cls.catalog, release_path=cls.release_path,
            upload=False, dry_run=False, text_cache=cls.text_cache,
            package_cache=cls.package_cache)
        cls.package_bytes = cls._package_bytes()
        cls.out = cls.tmp / "exported"
        cls.exported = export(
            cls.config, cls.task_id, cls.out,
            release_path=cls.release_path, catalog_path=cls.catalog,
            package_cache=cls.package_cache, artifact_cache=cls.tmp / "artifacts")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    @classmethod
    def _package_bytes(cls):
        manifest = json.loads(cls.release_path.read_text(encoding="utf-8"))
        package_name = manifest["tasks"][cls.task_id]["package"]
        return (cls.package_cache / package_name).read_bytes()

    def _package_members(self):
        with tarfile.open(fileobj=io.BytesIO(self.package_bytes),
                          mode="r:gz") as archive:
            return {member.name: member for member in archive.getmembers()}

    def _package_file(self, name):
        with tarfile.open(fileobj=io.BytesIO(self.package_bytes),
                          mode="r:gz") as archive:
            extracted = archive.extractfile(name)
            self.assertIsNotNone(extracted, name)
            return extracted.read()

    def _public_roles(self):
        return [role for role in self.record["assets"] if role != "vmlinux"]

    # ------------------------------------------------------------------
    # The released (bench) package is pointer-only
    # ------------------------------------------------------------------
    def test_release_packages_the_expected_digest(self):
        manifest = json.loads(self.release_path.read_text(encoding="utf-8"))
        entry = manifest["tasks"][self.task_id]
        self.assertEqual(entry["sha256"], package_digest(self.package_bytes))
        self.assertEqual(entry["size"], len(self.package_bytes))

    def test_bench_package_contains_no_binaries_or_solution(self):
        members = self._package_members()
        self.assertLess(len(self.package_bytes), 64 * 1024)
        self.assertEqual(
            sorted(name for name in members if "/assets/" in name),
            ["environment/assets/.keep", "tests/assets/.keep"])
        for role in self._public_roles():
            sha = self.record["assets"][role]["sha256"]
            for tree in ASSET_TREES:
                self.assertNotIn(f"{tree}/assets/{sha}", members, role)
        self.assertFalse(any(name.startswith("solution/") for name in members))
        self.assertFalse(any(name.endswith("solve.sh") for name in members))

    def test_bench_package_references_the_archived_assets(self):
        fixtures = json.loads(
            self._package_file("tests/fixtures.json").decode("utf-8"))
        self.assertEqual(set(fixtures["assets"]), set(self._public_roles()))
        for role in self._public_roles():
            entry = fixtures["assets"][role]
            self.assertEqual(entry["sha256"],
                             self.record["assets"][role]["sha256"], role)
            self.assertEqual(entry["repo"], self.config.storage.artifacts_repo)
            self.assertTrue(entry["path"].startswith("assets/"))

    # ------------------------------------------------------------------
    # Export embeds the exact archived bytes
    # ------------------------------------------------------------------
    def test_export_embeds_every_public_asset_in_both_trees(self):
        self.assertEqual(self.exported["task_id"], self.task_id)
        self.assertEqual(sorted(self.exported["assets"]), sorted(self._public_roles()))
        for role in self._public_roles():
            sha = self.record["assets"][role]["sha256"]
            source = self.store.path(sha)
            self.assertTrue(source.is_file(), role)
            raw = source.read_bytes()
            for tree in ASSET_TREES:
                target = self.out / tree / "assets" / sha
                self.assertTrue(target.is_file(), f"{tree}/{role}")
                self.assertEqual(target.read_bytes(), raw, f"{tree}/{role}")
                self.assertEqual(target.stat().st_size,
                                 self.record["assets"][role]["size"], role)

    def test_export_keeps_vmlinux_archive_only(self):
        vmlinux = self.record["assets"]["vmlinux"]["sha256"]
        for tree in ASSET_TREES:
            self.assertFalse((self.out / tree / "assets" / vmlinux).exists(), tree)
            self.assertTrue((self.out / tree / "assets" / ".keep").is_file(), tree)

    def test_exported_fixtures_and_workspace_pointers_agree(self):
        fixtures = json.loads(
            (self.out / "tests" / "fixtures.json").read_text(encoding="utf-8"))
        workspace = json.loads(
            (self.out / "environment" / "workspace" / "assets.json")
            .read_text(encoding="utf-8"))
        self.assertEqual(fixtures["target"], self.record["target"])
        self.assertEqual(fixtures["task_id"], self.task_id)
        self.assertEqual(workspace["assets"], fixtures["assets"])
        self.assertEqual(set(fixtures["assets"]), set(self._public_roles()))
        for role, entry in fixtures["assets"].items():
            for tree in ASSET_TREES:
                path = self.out / tree / "assets" / entry["sha256"]
                self.assertTrue(path.is_file(), f"{tree}/{role}")

    def test_exported_material_text_matches_the_archive(self):
        self.assertEqual(
            (self.out / "environment" / "workspace" / "crash_report.txt")
            .read_bytes(), self.text_cache["report"].encode("utf-8"))
        self.assertEqual(
            (self.out / "environment" / "workspace" / "kernel_config.txt")
            .read_bytes(), self.text_cache["config"].encode("utf-8"))

    # ------------------------------------------------------------------
    # The exported task is self-contained, offline and solution-free
    # ------------------------------------------------------------------
    def test_exported_task_toml_is_offline_and_separate(self):
        data = tomllib.loads((self.out / "task.toml").read_text(encoding="utf-8"))
        self.assertEqual(data["schema_version"], "1.4")
        self.assertEqual(data["artifacts"], ["/app/poc.c"])
        self.assertEqual(data["environment"]["network_mode"], "no-network")
        self.assertEqual(data["verifier"]["environment_mode"], "separate")
        self.assertEqual(data["verifier"]["environment"]["network_mode"],
                         "no-network")
        self.assertEqual(_values_for(data, "network_mode"),
                         ["no-network", "no-network"])

    def test_exported_task_is_solution_free(self):
        self.assertFalse((self.out / "solution").exists())
        self.assertEqual(list(self.out.rglob("solve.sh")), [])
        instruction = (self.out / "instruction.md").read_text(encoding="utf-8")
        self.assertIn("/app/poc.c", instruction)

    def test_export_restores_executable_script_modes(self):
        for script in self.out.rglob("*.sh"):
            self.assertEqual(script.stat().st_mode & 0o777, 0o755, script.name)
        self.assertEqual(
            (self.out / "tests" / "test.sh").stat().st_mode & 0o777, 0o755)

    def test_exported_assets_are_verified_before_use(self):
        # The verifier re-checks size and SHA-256 when it prepares the blobs;
        # the exported task therefore fails closed if an embedded blob is
        # corrupted between export and verification.
        runner = (self.out / "tests" / "poc_runner.py").read_text(encoding="utf-8")
        self.assertIn("sha256 mismatch", runner)
        self.assertIn("size mismatch", runner)

    # ------------------------------------------------------------------
    # Export refusal paths
    # ------------------------------------------------------------------
    def test_export_rejects_an_inactive_task(self):
        with self.assertRaises(ContractError):
            export(self.config, "spb-000000000000", self.tmp / "inactive",
                   release_path=self.release_path, catalog_path=self.catalog,
                   package_cache=self.package_cache,
                   artifact_cache=self.tmp / "artifacts")

    def test_export_rejects_a_non_empty_output_directory(self):
        with self.assertRaises(ContractError):
            export(self.config, self.task_id, self.out,
                   release_path=self.release_path, catalog_path=self.catalog,
                   package_cache=self.package_cache,
                   artifact_cache=self.tmp / "artifacts")


def _values_for(document, key):
    """All values stored under ``key`` in a nested TOML/JSON document."""
    found = []
    if isinstance(document, dict):
        for name, value in document.items():
            if name == key:
                found.append(value)
            else:
                found.extend(_values_for(value, key))
    elif isinstance(document, list):
        for value in document:
            found.extend(_values_for(value, key))
    return found


if __name__ == "__main__":
    unittest.main()
