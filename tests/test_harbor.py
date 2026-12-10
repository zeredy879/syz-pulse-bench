"""Unit tests for the generic Harbor runtime task package rendered by spb.harbor.

These tests are offline: no Docker, no Harbor CLI, no network.  ``build_package``
is a pure function of one catalog record, the sanitized report/config material
and the parsed configuration, so a synthetic record pins the public contract of
a released package without touching the real datasets.
"""

from __future__ import annotations

import hashlib
import io
import json
import tarfile
import tomllib
import unittest
from pathlib import Path

from spb.canonical import ContractError, canonical_text, sha256_hex
from spb.config import load_config
from spb.harbor import build_package, package_digest
from spb.packaging import unpack

REPO_ROOT = Path(__file__).resolve().parents[1]
TASK_ID = "spb-0123456789ab"
KERNEL_COMMIT = "0123456789abcdef0123456789abcdef01234567"
MARKER = "SPB-POC-RUN"
REPORT = (
    "------------[ cut here ]------------\n"
    "BUG: KASAN: slab-use-after-free in example_driver_ioctl\n"
    "Read of size 4 at addr ffff8880395d4808 by task fuzzer/1\n"
    "\n"
    "Call Trace:\n"
    " <TASK>\n"
    " example_driver_ioctl+0x10/0x20\n"
    " </TASK>\n"
)
CONFIG = "CONFIG_KASAN=y\nCONFIG_DEBUG_INFO=y\n"


def _asset(role, marker):
    """Synthetic artifact descriptor with a deterministic fake digest."""
    raw = f"{role}:{marker}".encode()
    return {
        "repo": "zeredy879/syz-pulse-bench-artifacts",
        "path": f"assets/{role}/blob-{marker}.xz",
        "sha256": hashlib.sha256(raw).hexdigest(),
        "size": len(raw),
        "md5": hashlib.md5(raw).hexdigest(),
        "compression": "xz",
        "source_url": f"https://example.invalid/{role}/{marker}",
    }


RECORD = {
    "schema_version": "1.0",
    "task_id": TASK_ID,
    "issue": "extid:" + "ab" * 10,
    "feed_status": "fixed",
    "arch": "x86_64",
    "kernel_commit": KERNEL_COMMIT,
    "crash_class": "KASAN",
    "crash_title": "KASAN: slab-use-after-free in example_driver_ioctl",
    "target": {
        "kind": "KASAN: slab-use-after-free in example_driver_ioctl",
        "required": ["KASAN:", "example_driver_ioctl"],
    },
    "priority": {"score": 12345},
    "assets": {
        "kernel": _asset("kernel", "kernel"),
        "disk": _asset("disk", "disk"),
        "vmlinux": _asset("vmlinux", "vmlinux"),
        "mount_0": _asset("mount", "mount_0"),
    },
    "texts": {
        "report": {"path": "materials/report/report.txt",
                   "sha256": "a" * 64, "size": len(REPORT.encode())},
        "config": {"path": "materials/config/config.txt",
                   "sha256": "b" * 64, "size": len(CONFIG.encode())},
        "repro": {"path": f"oracle/{TASK_ID}.c",
                  "sha256": "c" * 64, "size": 123},
    },
    "syzbot": {"issue": "extid:" + "ab" * 10},
    "captured_at": "2026-12-11T00:00:00Z",
}
MATERIALS = {"report": REPORT, "config": CONFIG}
PUBLIC_ROLES = {"kernel", "disk", "mount_0"}
#: Keys a released package may copy from an archived asset descriptor.  The
#: upstream ``source_url`` is archive-only and must not leak into the package.
PUBLIC_ASSET_FIELDS = {"repo", "path", "sha256", "size", "md5", "compression"}


class HarborPackageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = load_config(REPO_ROOT / "config" / "capture.toml")
        cls.blob = build_package(RECORD, MATERIALS, config=cls.config)
        cls.files = unpack(cls.blob)
        with tarfile.open(fileobj=io.BytesIO(cls.blob), mode="r:gz") as archive:
            cls.members = {member.name: member for member in archive.getmembers()}
        cls.task_toml = tomllib.loads(cls.files["task.toml"].decode("utf-8"))
        cls.fixtures = json.loads(cls.files["tests/fixtures.json"].decode("utf-8"))

    # ------------------------------------------------------------------
    # Determinism and content addressing
    # ------------------------------------------------------------------
    def test_package_bytes_and_digest_are_deterministic(self):
        first = build_package(RECORD, MATERIALS, config=self.config)
        second = build_package(RECORD, MATERIALS, config=self.config)
        self.assertEqual(first, second)
        self.assertEqual(package_digest(first), sha256_hex(first))
        self.assertEqual(len(package_digest(first)), 64)
        # Fully deterministic gzip container: mtime field of the gzip header is 0.
        self.assertEqual(first[4:8], b"\x00\x00\x00\x00")

    def test_package_is_independent_of_asset_mapping_order(self):
        reordered = dict(RECORD)
        reordered["assets"] = dict(reversed(list(RECORD["assets"].items())))
        self.assertEqual(
            build_package(reordered, MATERIALS, config=self.config), self.blob)

    def test_missing_material_is_rejected(self):
        for materials in ({"report": REPORT}, {"config": CONFIG}, {}):
            with self.assertRaises(ContractError):
                build_package(RECORD, materials, config=self.config)

    # ------------------------------------------------------------------
    # Layout
    # ------------------------------------------------------------------
    def test_package_layout_is_the_generic_runtime_task(self):
        self.assertEqual(set(self.files), {
            "task.toml",
            "instruction.md",
            "environment/Dockerfile",
            "environment/fetch_assets.py",
            "environment/run_poc.py",
            "environment/assets/.keep",
            "environment/workspace/README.txt",
            "environment/workspace/assets.json",
            "environment/workspace/crash_report.txt",
            "environment/workspace/kernel_config.txt",
            "tests/Dockerfile",
            "tests/fetch_assets.py",
            "tests/fixtures.json",
            "tests/poc_runner.py",
            "tests/test.sh",
            "tests/assets/.keep",
        })

    def test_package_is_small_and_references_assets_by_digest(self):
        # The released package is public and pointer-only: the archived blobs
        # stay in the evaluation-only artifacts dataset.
        self.assertLess(sum(len(raw) for raw in self.files.values()), 64 * 1024)
        archived = {asset["sha256"] for asset in RECORD["assets"].values()}
        for name in self.files:
            self.assertNotIn(name.rsplit("/", 1)[-1], archived)

    def test_no_solution_is_shipped(self):
        self.assertFalse(any(path.startswith("solution/") for path in self.files))
        self.assertFalse(any(path.endswith("solve.sh") for path in self.files))

    def test_members_use_safe_relative_paths(self):
        for name, member in self.members.items():
            self.assertTrue(member.isfile(), name)
            self.assertFalse(name.startswith("/"), name)
            self.assertNotIn("..", name.split("/"), name)
            self.assertNotIn("\\", name, name)
            self.assertEqual(member.uid, 0, name)
            self.assertEqual(member.gid, 0, name)
            self.assertEqual(member.uname, "", name)
            self.assertEqual(member.gname, "", name)
            self.assertEqual(member.mtime, 0, name)
            # Deterministic packaging normalizes the tar metadata; consumers
            # restore executability (see test_test_script_mode_and_exit_code).
            self.assertEqual(member.mode & 0o777, 0o644, name)

    # ------------------------------------------------------------------
    # task.toml
    # ------------------------------------------------------------------
    def test_task_toml_is_harbor_schema_1_4(self):
        data = self.task_toml
        self.assertEqual(data["schema_version"], "1.4")
        # Harbor's separate verifier re-materializes collected artifacts at
        # their original absolute path, which is how /app/poc.c reaches /tests.
        self.assertEqual(data["artifacts"], ["/app/poc.c"])
        self.assertIn(TASK_ID, data["task"]["name"])
        self.assertEqual(data["task"]["version"], "1.0.0")
        metadata = data["metadata"]
        self.assertEqual(metadata["spb_task_id"], TASK_ID)
        self.assertEqual(metadata["spb_kernel_commit"], KERNEL_COMMIT)
        self.assertEqual(metadata["spb_crash_class"], RECORD["crash_class"])
        self.assertEqual(metadata["spb_feed_status"], RECORD["feed_status"])
        self.assertEqual(metadata["spb_captured_at"], RECORD["captured_at"])
        self.assertEqual(metadata["spb_architecture"], "x86_64")

    def test_agent_and_verifier_are_offline_and_separate(self):
        data = self.task_toml
        environment = data["environment"]
        verifier = data["verifier"]
        self.assertEqual(environment["network_mode"], "no-network")
        self.assertEqual(verifier["environment_mode"], "separate")
        # The separate verifier boots a fresh copy of the task environment.
        self.assertEqual(verifier["environment"]["network_mode"], "no-network")
        # No other network policy may appear anywhere in the rendered file.
        self.assertEqual(_values_for(data, "network_mode"),
                         ["no-network", "no-network"])
        self.assertEqual(environment["os"], "linux")

    def test_timeouts_come_from_the_verifier_configuration(self):
        data = self.task_toml
        self.assertEqual(data["agent"]["timeout_sec"],
                         self.config.verifier.agent_timeout_sec)
        self.assertEqual(data["verifier"]["timeout_sec"],
                         self.config.verifier.verifier_timeout_sec)
        self.assertEqual(data["environment"]["build_timeout_sec"],
                         self.config.verifier.build_timeout_sec)
        self.assertEqual(data["verifier"]["collect"], [])

    def test_no_unrendered_placeholder_remains(self):
        self.assertNotIn("${", self.files["task.toml"].decode("utf-8"))
        for name, raw in self.files.items():
            if name.endswith((".toml", ".md", ".py", ".sh", ".txt", ".json")):
                self.assertNotIn(b"${", raw, name)

    # ------------------------------------------------------------------
    # Fixtures: exactly the public verification inputs
    # ------------------------------------------------------------------
    def test_fixtures_contain_target_assets_and_timeouts(self):
        fixtures = self.fixtures
        self.assertEqual(fixtures["schema_version"], "1.0")
        self.assertEqual(fixtures["task_id"], TASK_ID)
        self.assertEqual(fixtures["marker"], MARKER)
        self.assertEqual(fixtures["target"], RECORD["target"])
        self.assertEqual(fixtures["timeouts"], {
            "boot": self.config.verifier.boot_timeout_sec,
            "run": self.config.verifier.run_timeout_sec,
        })
        self.assertEqual(set(fixtures["assets"]), PUBLIC_ROLES)
        for role in PUBLIC_ROLES:
            expected = {key: value
                        for key, value in RECORD["assets"][role].items()
                        if key in PUBLIC_ASSET_FIELDS}
            self.assertEqual(fixtures["assets"][role], expected, role)
            self.assertFalse(fixtures["assets"][role]["path"].startswith("/"), role)

    def test_fixtures_do_not_leak_archive_only_data(self):
        fixtures_text = self.files["tests/fixtures.json"].decode("utf-8")
        self.assertNotIn("vmlinux", fixtures_text)
        self.assertNotIn("source_url", fixtures_text)
        self.assertNotIn("storage.googleapis.com", fixtures_text)
        self.assertNotIn("oracle", fixtures_text)
        self.assertNotIn("repro", fixtures_text)

    def test_package_does_not_contain_the_oracle_or_vmlinux(self):
        forbidden = [RECORD["assets"]["vmlinux"]["sha256"].encode()]
        forbidden.extend([RECORD["assets"]["vmlinux"]["path"].encode()])
        forbidden.append(RECORD["texts"]["repro"]["sha256"].encode())
        forbidden.append(RECORD["texts"]["repro"]["path"].encode())
        for name, raw in self.files.items():
            for needle in forbidden:
                self.assertNotIn(needle, raw, f"{needle!r} leaked into {name}")
        for name in self.files:
            self.assertNotIn("vmlinux", name)
            self.assertNotIn("oracle", name)

    def test_environment_workspace_assets_json_lists_public_assets(self):
        raw = self.files["environment/workspace/assets.json"]
        payload = json.loads(raw.decode("utf-8"))
        self.assertEqual(set(payload), {"assets"})
        # Agents keep their own copy of the pointers; it must agree byte for
        # byte with the verifier fixtures and stay canonically encoded.
        self.assertEqual(payload["assets"], self.fixtures["assets"])
        self.assertEqual(raw, canonical_text(payload))
        self.assertNotIn("vmlinux", payload["assets"])

    def test_material_text_is_embedded_verbatim(self):
        self.assertEqual(self.files["environment/workspace/crash_report.txt"],
                         REPORT.encode("utf-8"))
        self.assertEqual(self.files["environment/workspace/kernel_config.txt"],
                         CONFIG.encode("utf-8"))

    # ------------------------------------------------------------------
    # Agent-facing contract and verifier wiring
    # ------------------------------------------------------------------
    def test_instruction_requests_the_poc_deliverable(self):
        text = self.files["instruction.md"].decode("utf-8")
        self.assertIn("/app/poc.c", text)
        self.assertIn("/app/crash_report.txt", text)
        self.assertIn("/app/run_poc.py", text)
        self.assertIn("x86_64-linux-gnu-gcc", text)
        self.assertIn("-static", text)
        self.assertIn("offline", text.lower())

    def test_test_script_mode_and_exit_code(self):
        script = self.files["tests/test.sh"]
        self.assertTrue(script.startswith(b"#!/bin/bash\n"))
        self.assertIn(b"/tests/poc_runner.py", script)
        self.assertIn(b"exit $?", script)
        member = self.members["tests/test.sh"]
        self.assertTrue(member.isfile())
        # pack() normalizes every member to 0644 for a deterministic digest.
        # Executability is a consumer concern: `spb export` chmods every *.sh
        # to 0755, and Harbor's verifier always runs `chmod +x` on the test
        # script before executing it.
        self.assertEqual(member.mode & 0o777, 0o644)

    def test_marker_is_consistent_between_fixture_and_runners(self):
        declaration = f'MARKER = b"{MARKER}"'.encode()
        self.assertIn(declaration, self.files["tests/poc_runner.py"])
        self.assertIn(declaration, self.files["environment/run_poc.py"])

    def test_verifier_grades_only_after_the_run_marker(self):
        runner = self.files["tests/poc_runner.py"].decode("utf-8")
        self.assertIn('required = list(fixtures["target"]["required"])', runner)
        self.assertIn('after = log[marker_index:]', runner)
        self.assertIn("target_crash_reproduced", runner)
        self.assertIn("target_signature_missing", runner)

    def test_verifier_separates_zero_reward_from_infrastructure_failure(self):
        runner = self.files["tests/poc_runner.py"].decode("utf-8")
        for reason in ("missing_submission", "compile_error"):
            self.assertIn(reason, runner)
        # An infrastructure failure returns a non-zero exit code and writes no
        # reward file, so Harbor records a verifier error instead of a zero.
        self.assertIn("return 2", runner)
        self.assertIn('os.path.join(OUT_DIR, "reward.txt")', runner)

    def test_fetch_scripts_resolve_embedded_assets_before_download(self):
        for name in ("environment/fetch_assets.py", "tests/fetch_assets.py"):
            script = self.files[name].decode("utf-8")
            self.assertIn("sha256", script)
            self.assertIn("urlopen", script)  # fallback for non-exported builds
        for name in ("environment/Dockerfile", "tests/Dockerfile"):
            dockerfile = self.files[name].decode("utf-8")
            self.assertIn("COPY assets/", dockerfile)
            self.assertIn("fetch_assets.py", dockerfile)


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
