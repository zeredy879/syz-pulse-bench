"""Canonical encoding, hashing and small filesystem helpers.

All persisted benchmark objects are JSON documents encoded with the single
canonical form implemented here, and every digest in the benchmark is a SHA-256
over such bytes.  Parsing rejects duplicate object keys and non-finite numbers
so that two readers can never disagree about the content of a document.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = 1
TREE_DOMAIN = b"syzpulsebench/tree/v1\n"
CATALOG_TAG_PREFIX = "spb-catalog-v1-"
UTC_Z = "Z"


class ContractError(ValueError):
    """A persisted object or upstream document violates its contract."""


def require(condition, message):
    if not condition:
        raise ContractError(message)


def _reject_constant(value):
    raise ContractError(f"non-finite JSON constant: {value}")


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, f"duplicate JSON key: {key}")
        result[key] = value
    return result


def parse_json(raw, what="document"):
    """Parse untrusted JSON bytes with duplicate-key and non-finite rejection."""
    require(isinstance(raw, (bytes, bytearray)), f"{what} is not bytes")
    try:
        return json.loads(
            bytes(raw),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
    except ContractError:
        raise
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ContractError(f"{what} is not valid JSON: {exc}") from exc


def canonical(value):
    """Canonical JSON bytes for hashing (no trailing newline)."""
    try:
        text = json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise ContractError(f"value is not canonical JSON encodable: {exc}") from exc
    return text.encode("ascii")


def canonical_text(value):
    """Canonical JSON bytes as stored in files (one trailing newline)."""
    return canonical(value) + b"\n"


def sha256_hex(data):
    require(isinstance(data, (bytes, bytearray)), "hashing requires bytes")
    return hashlib.sha256(bytes(data)).hexdigest()


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def tree_digest(files):
    """Digest a relative-path -> bytes mapping independently of dictionary order.

    The encoding is ``TREE_DOMAIN`` followed by, for each path in byte order,
    ``sha256(content) TAB byte-length TAB path LF``.  Paths must be normalized
    relative POSIX paths (the generator only ever produces those).
    """
    require(isinstance(files, dict) and files, "tree digest requires files")
    digest = hashlib.sha256()
    digest.update(TREE_DOMAIN)
    for path in sorted(files, key=lambda item: item.encode("utf-8")):
        require(isinstance(path, str) and path and not path.startswith("/")
                and ".." not in path.split("/") and "\\" not in path,
                f"invalid tree path: {path!r}")
        raw = files[path]
        require(isinstance(raw, (bytes, bytearray)), f"tree file is not bytes: {path}")
        raw = bytes(raw)
        digest.update(sha256_hex(raw).encode("ascii"))
        digest.update(b"\t")
        digest.update(str(len(raw)).encode("ascii"))
        digest.update(b"\t")
        digest.update(path.encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()


def utc(value):
    """Parse an ISO-8601 instant with an offset and return canonical UTC."""
    require(isinstance(value, str) and 20 <= len(value) <= 40, "invalid timestamp")
    try:
        instant = datetime.fromisoformat(value.replace(UTC_Z, "+00:00"))
    except ValueError as exc:
        raise ContractError(f"invalid timestamp: {value!r}") from exc
    require(instant.tzinfo is not None, "timestamp is missing an offset")
    return instant.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def stamp(value):
    """Validate a value that is already in canonical UTC form."""
    require(utc(value) == value, f"timestamp is not canonical UTC: {value!r}")
    return value


def date_only(value):
    """Validate a YYYY-MM-DD date string."""
    require(isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value),
            f"invalid date: {value!r}")
    return value


def utc_now():
    return utc(datetime.now(timezone.utc).isoformat())


def is_utc(value):
    try:
        return utc(value) == value
    except ContractError:
        return False


def slug(text, limit=48):
    """A lowercase ASCII slug no longer than ``limit`` characters."""
    words = [part for part in re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).split("-")
             if part]
    kept = []
    for word in words:
        candidate = "-".join(kept + [word])
        if len(candidate) > limit:
            break
        kept.append(word)
    return "-".join(kept) or "task"


def log_safe(value, limit=300):
    """Render untrusted text for a log line without control characters."""
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", str(value))
    return text[:limit]


def read_bytes(path, limit=None):
    data = Path(path).read_bytes()
    if limit is not None:
        require(len(data) <= limit, f"file exceeds {limit} bytes: {path}")
    return data


def write_bytes(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def atomic_write(path, data):
    """Write bytes to ``path`` atomically within its directory."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def directory_files(root):
    """Read every regular file under ``root`` into a relative-path -> bytes map."""
    root = Path(root)
    require(root.is_dir(), f"not a directory: {root}")
    files = {}
    for path in sorted(root.rglob("*")):
        if path.is_file():
            relative = path.relative_to(root).as_posix()
            files[relative] = path.read_bytes()
    require(bool(files), f"directory is empty: {root}")
    return files
