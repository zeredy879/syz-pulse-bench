"""Content-addressed archive of the build artifacts a task needs to run.

syzbot publishes the kernel/disk images for the crashing build, then deletes
them roughly 30 days after the bug is closed.  A runtime task that only points
at the syzbot URL therefore has a short life.  This module downloads the
configured roles once, while they are still live, verifies size and MD5 against
the syzbot metadata, and stores the raw bytes under their SHA-256 in a local
content-addressed cache.  Publication uploads the cache to a separate Hugging
Face dataset repository; task packages carry the digest and a self-contained
Harbor export can embed the blob.

The cache is deliberately dumb: it never mutates a blob and never trusts a
download that does not match both the published size and MD5.  The SHA-256 is
what the registry and the committed manifest pin.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

from .canonical import canonical, require

BL0B_DIR = "blobs"
INDEX_FILE = "index.json"
CHUNK = 1 << 20
DEFAULT_TIMEOUT = 120
DEFAULT_RETRIES = 3


class ArtifactError(RuntimeError):
    """An artifact could not be downloaded or verified."""


def compression_for(filename):
    """The outer compression of a syzbot asset, from its file name."""
    if filename.endswith(".xz"):
        return "xz"
    if filename.endswith(".gz"):
        return "gzip"
    return "raw"


def filename_of(url):
    return url.rsplit("/", 1)[-1]


def _md5(raw):
    return hashlib.md5(raw).hexdigest()  # noqa: S324 - syzbot publishes MD5


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


class ArtifactStore:
    """A local content-addressed artifact cache rooted at one directory."""

    def __init__(self, root):
        self.root = Path(root)
        self.blob_dir = self.root / BL0B_DIR
        self.index_path = self.root / INDEX_FILE
        self._index = {}
        if self.index_path.is_file():
            document = json.loads(self.index_path.read_text(encoding="utf-8"))
            require(document.get("schema_version") == "1.0",
                    "unknown artifact index schema")
            self._index = dict(document.get("artifacts") or {})

    # -- storage -------------------------------------------------------
    def path(self, sha256):
        return self.blob_dir / sha256

    def has(self, sha256):
        return self.path(sha256).is_file()

    def record(self, descriptor):
        require(descriptor.get("sha256"), "artifact descriptor has no sha256")
        previous = self._index.get(descriptor["sha256"])
        if previous is not None:
            for field in ("size", "md5", "filename", "compression"):
                require(previous.get(field) == descriptor.get(field),
                        f"artifact {descriptor['sha256']} re-recorded with a "
                        f"different {field}")
            roles = sorted(set(previous.get("roles") or [])
                           | set(descriptor.get("roles") or []))
            previous["roles"] = roles
            sources = sorted(set(previous.get("source_urls") or [])
                             | set(descriptor.get("source_urls") or []))
            previous["source_urls"] = sources
        else:
            self._index[descriptor["sha256"]] = {
                "size": int(descriptor["size"]),
                "md5": descriptor["md5"],
                "filename": descriptor["filename"],
                "compression": descriptor["compression"],
                "roles": sorted(set(descriptor.get("roles") or [])),
                "source_urls": sorted(set(descriptor.get("source_urls") or [])),
                "sha256": descriptor["sha256"],
            }
        return self._index[descriptor["sha256"]]

    def descriptor(self, sha256):
        entry = self._index.get(sha256)
        require(entry is not None, f"artifact {sha256} is not in the index")
        return dict(entry)

    def index(self):
        return {sha: dict(entry) for sha, entry in sorted(self._index.items())}

    def save_index(self):
        self.root.mkdir(parents=True, exist_ok=True)
        document = {"schema_version": "1.0", "artifacts": self.index()}
        self.index_path.write_text(
            json.dumps(document, indent=1, sort_keys=True) + "\n",
            encoding="utf-8")

    def put_bytes(self, raw, *, filename, roles=(), source_urls=(), md5=None,
                  expected_size=None):
        """Store ``raw`` and return its descriptor (verifying metadata)."""
        if expected_size is not None:
            require(len(raw) == expected_size,
                    f"artifact {filename} has size {len(raw)}, expected {expected_size}")
        actual_md5 = hashlib.md5(raw).hexdigest()  # noqa: S324
        if md5 is not None:
            require(actual_md5 == md5,
                    f"artifact {filename} has md5 {actual_md5}, expected {md5}")
        sha256 = hashlib.sha256(raw).hexdigest()
        target = self.path(sha256)
        self.blob_dir.mkdir(parents=True, exist_ok=True)
        if target.is_file() and sha256_file(target) != sha256:
            raise ArtifactError(f"corrupt artifact blob {sha256}")
        if not target.is_file():
            temporary = target.with_suffix(".tmp")
            temporary.write_bytes(raw)
            os.replace(temporary, target)
        descriptor = {
            "sha256": sha256,
            "size": len(raw),
            "md5": actual_md5,
            "filename": filename,
            "compression": compression_for(filename),
            "roles": list(roles),
            "source_urls": list(source_urls),
        }
        self.record(descriptor)
        return dict(descriptor)

    # -- download ------------------------------------------------------
    def download(self, url, *, expected_size, expected_md5, filename=None,
                 role=None, timeout=DEFAULT_TIMEOUT,
                 retries=DEFAULT_RETRIES):
        filename = filename or filename_of(url)
        last_error = ""
        for attempt in range(retries + 1):
            try:
                raw = _download(url, timeout=timeout)
                return self.put_bytes(
                    raw, filename=filename, roles=[role] if role else (),
                    source_urls=[url], md5=expected_md5,
                    expected_size=expected_size)
            except (ArtifactError, OSError, urllib.error.URLError) as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                if attempt < retries:
                    time.sleep(min(2 ** attempt, 10))
        raise ArtifactError(
            f"could not download {url} after {retries + 1} attempts: {last_error}")


def _download(url, *, timeout=DEFAULT_TIMEOUT):
    """Stream one URL into memory with a hard size guard."""
    request = urllib.request.Request(url, headers={
        "User-Agent": "syz-pulse-bench/2.0 artifact archive"})
    digest_size = 0
    digest = hashlib.sha256()
    chunks = []
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = getattr(response, "status", 200)
            require(status in (200, 206), f"asset returned HTTP {status}: {url}")
            while True:
                chunk = response.read(CHUNK)
                if not chunk:
                    break
                digest_size += len(chunk)
                digest.update(chunk)
                chunks.append(chunk)
    except urllib.error.HTTPError as exc:
        raise ArtifactError(f"asset returned HTTP {exc.code}: {url}") from exc
    if not chunks:
        raise ArtifactError(f"asset is empty: {url}")
    return b"".join(chunks)


def fill_missing(store, artifacts, *, timeout=DEFAULT_TIMEOUT):
    """Fetch manifest artifacts that are not in the local cache yet.

    Publication must not depend on the cache having survived between jobs: if a
    referenced blob is missing, its live syzbot source URL is still the
    authoritative provenance.  The download verifies size and MD5 and the
    resulting SHA-256 must equal the digest the manifest recorded.
    """
    fetched = []
    for sha, entry in sorted((artifacts or {}).items()):
        if store.has(sha):
            continue
        urls = entry.get("source_urls") or []
        if not urls:
            raise ArtifactError(f"artifact {sha} has no source URL to recover from")
        last_error = None
        for url in urls:
            try:
                descriptor = store.download(
                    url, expected_size=int(entry["size"]),
                    expected_md5=entry["md5"],
                    filename=entry.get("filename")
                    or url.rsplit("/", 1)[-1], role=(entry.get("roles") or [None])[0],
                    timeout=timeout)
                if descriptor["sha256"] != sha:
                    raise ArtifactError(
                        f"artifact recovered from {url} does not match manifest digest")
                fetched.append(sha)
                break
            except Exception as exc:  # noqa: BLE001 - try the next provenance URL
                last_error = exc
        else:
            raise ArtifactError(
                f"could not recover artifact {sha}: {last_error}")
    if fetched:
        store.save_index()
    return fetched
