#!/usr/bin/env python3
"""Fetch the content-addressed task assets from the artifacts dataset.

The task package only carries pointers.  Docker builds are allowed network
access; the agent and verifier containers are not.  Every blob is verified by
SHA-256 and size before it is used.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.request

ROOT = os.environ.get("SPB_ASSET_ROOT", "/tests/assets")
DATASET = os.environ.get("SPB_ARTIFACT_REPO", "zeredy879/syz-pulse-bench-artifacts")
FIXTURES = os.environ.get("SPB_ASSET_FIXTURES", "/tests/fixtures.json")


def download(url, destination, sha256, size):
    if os.path.isfile(destination) and os.path.getsize(destination) == size:
        import hashlib
        digest = hashlib.sha256()
        with open(destination, "rb") as stream:
            for chunk in iter(lambda: stream.read(1 << 20), b""):
                digest.update(chunk)
        if digest.hexdigest() == sha256:
            return
    request = urllib.request.Request(url, headers={"User-Agent": "syz-pulse-bench/1.0"})
    with urllib.request.urlopen(request, timeout=180) as response:
        raw = response.read()
    if len(raw) != size:
        raise SystemExit(f"size mismatch for {url}: {len(raw)} != {size}")
    import hashlib
    if hashlib.sha256(raw).hexdigest() != sha256:
        raise SystemExit(f"sha256 mismatch for {url}")
    with open(destination, "wb") as stream:
        stream.write(raw)


def main():
    with open(FIXTURES, encoding="utf-8") as stream:
        fixtures = json.load(stream)
    os.makedirs(ROOT, exist_ok=True)
    wanted = ("kernel", "disk")
    for role, asset in fixtures["assets"].items():
        if role not in wanted and not role.startswith("mount_"):
            continue
        url = ("https://huggingface.co/datasets/" + asset["repo"] +
               "/resolve/main/" + asset["path"])
        download(url, os.path.join(ROOT, asset["sha256"]),
                 asset["sha256"], asset["size"])


if __name__ == "__main__":
    main()
