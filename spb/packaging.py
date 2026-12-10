"""Deterministic packaging for task directories.

A rendered task is a mapping of relative paths to bytes.  Packing is a pure
function of that mapping (fixed tar metadata, sorted paths, gzip mtime 0), so a
task digest and package digest are content addresses that any third party can
recompute.
"""

from __future__ import annotations

import gzip
import io
import tarfile
from pathlib import Path
from string import Template

from .canonical import ContractError, require, sha256_hex, tree_digest

TEMPLATES = Path(__file__).resolve().parent / "templates"


class PackagingError(RuntimeError):
    """A package is structurally invalid or cannot be packed."""


def load_template(relative):
    path = TEMPLATES / relative
    require(path.is_file(), f"missing template: {relative}")
    return path.read_text(encoding="utf-8")


def substitute(text, values, what):
    try:
        return Template(text).substitute(values)
    except KeyError as exc:
        raise PackagingError(f"template {what} uses unknown placeholder {exc}") from exc


def pack(files):
    """Deterministic gzip-compressed tar archive of a task package."""
    require(isinstance(files, dict) and files, "cannot pack an empty package")
    buffer = io.BytesIO()
    with gzip.GzipFile(fileobj=buffer, mode="wb", mtime=0, compresslevel=9) as zipped:
        with tarfile.open(fileobj=zipped, mode="w", format=tarfile.PAX_FORMAT) as archive:
            for path in sorted(files, key=lambda item: item.encode("utf-8")):
                raw = files[path]
                require(isinstance(raw, (bytes, bytearray)), f"package file is not bytes: {path}")
                raw = bytes(raw)
                info = tarfile.TarInfo(path)
                info.size = len(raw)
                info.mtime = 0
                info.mode = 0o644
                info.uid = info.gid = 0
                info.uname = info.gname = ""
                archive.addfile(info, io.BytesIO(raw))
    return buffer.getvalue()


def unpack(blob):
    """Inverse of :func:`pack`; returns a relative-path -> bytes mapping."""
    require(isinstance(blob, (bytes, bytearray)), "package must be bytes")
    files = {}
    try:
        with tarfile.open(fileobj=io.BytesIO(bytes(blob)), mode="r:gz") as archive:
            for member in archive.getmembers():
                require(member.isfile(), f"package contains a non-file member: {member.name}")
                require(not member.name.startswith("/")
                        and ".." not in member.name.split("/"),
                        "package contains an unsafe path")
                extracted = archive.extractfile(member)
                require(extracted is not None,
                        f"cannot read package member: {member.name}")
                files[member.name] = extracted.read()
    except tarfile.TarError as exc:
        raise ContractError(f"package is not a valid tar archive: {exc}") from exc
    return files


def digest(files):
    return tree_digest(files)


def write_package(files, root, name="task"):
    root = Path(root) / name
    for relative, raw in files.items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
    return root


def write_archive(files, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    blob = pack(files)
    path.write_bytes(blob)
    return blob


def sha256(data):
    return sha256_hex(data)


__all__ = [
    "PackagingError",
    "TEMPLATES",
    "digest",
    "load_template",
    "pack",
    "sha256",
    "substitute",
    "unpack",
    "write_archive",
    "write_package",
]
