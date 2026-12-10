"""Thin Hugging Face dataset storage helpers.

All durable binary/material storage lives in HF dataset repositories; GitHub
only carries code, the catalog and release metadata.  Uploads are incremental:
existing paths are never rewritten, so a captured task's artifacts stay
immutable and content-addressed.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

from .canonical import ContractError, require


class HfError(RuntimeError):
    """An HF operation failed or the hub client is unavailable."""


def hf_available():
    try:
        import huggingface_hub  # noqa: F401
    except ImportError:
        return False
    return True


def token_from_env():
    return os.environ.get("HF_TOKEN") or os.environ.get("HUGGING_FACE_HUB_TOKEN")


def _api(token=None):
    if not hf_available():
        raise HfError("huggingface_hub is not installed")
    import huggingface_hub
    return huggingface_hub.HfApi(token=token or token_from_env())


def ensure_repo(repo_id, *, token=None, private=False):
    require(isinstance(repo_id, str) and "/" in repo_id, f"invalid repository id: {repo_id!r}")
    api = _api(token)
    try:
        api.create_repo(repo_id=repo_id, repo_type="dataset", private=private,
                        exist_ok=True)
    except Exception as exc:  # noqa: BLE001 - surface a clean storage error
        raise HfError(f"cannot create {repo_id}: {exc}") from exc
    return repo_id


def remote_files(repo_id, *, token=None, revision="main"):
    api = _api(token)
    try:
        tree = api.list_repo_tree(repo_id=repo_id, repo_type="dataset",
                                  revision=revision, recursive=True)
        return {item.path: getattr(item, "size", None) for item in tree
                if getattr(item, "size", None) is not None}
    except Exception as exc:  # noqa: BLE001
        raise HfError(f"cannot list {repo_id}: {exc}") from exc


def upload_files(repo_id, files, *, token=None, commit_message, private=False):
    """Upload a mapping ``path -> bytes``; return the new repository revision."""
    require(isinstance(files, dict) and files, "no files to upload")
    ensure_repo(repo_id, token=token, private=private)
    api = _api(token)
    revision = None
    for path in sorted(files):
        require(not path.startswith("/") and ".." not in path.split("/"),
                f"unsafe upload path: {path!r}")
        try:
            commit = api.upload_file(
                path_or_fileobj=files[path], path_in_repo=path,
                repo_id=repo_id, repo_type="dataset", revision="main",
                commit_message=commit_message, run_as_future=False)
            revision = getattr(commit, "oid", None) or getattr(commit, "commit_id", None) or revision
        except Exception as exc:  # noqa: BLE001
            raise HfError(f"cannot upload {path} to {repo_id}: {exc}") from exc
    return revision


def upload_tree(repo_id, files, *, token=None, commit_message, private=False):
    """Upload a file mapping as one atomic folder commit."""
    require(isinstance(files, dict) and files, "no files to upload")
    import tempfile
    ensure_repo(repo_id, token=token, private=private)
    api = _api(token)
    with tempfile.TemporaryDirectory(prefix="spb-upload-") as tmp:
        root = Path(tmp)
        for path in files:
            require(not path.startswith("/") and ".." not in path.split("/"),
                    f"unsafe upload path: {path!r}")
            target = root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(files[path])
        try:
            commit = api.upload_folder(
                folder_path=str(root), repo_id=repo_id, repo_type="dataset",
                revision="main", commit_message=commit_message)
        except Exception as exc:  # noqa: BLE001
            raise HfError(f"folder upload to {repo_id} failed: {exc}") from exc
    return getattr(commit, "oid", None) or getattr(commit, "commit_id", None)


def download_file(repo_id, path, destination, *, token=None, revision="main"):
    """Download one file and return its SHA-256 after verifying size > 0."""
    if not hf_available():
        raise HfError("huggingface_hub is not installed")
    import huggingface_hub
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        local = huggingface_hub.hf_hub_download(
            repo_id=repo_id, filename=path, repo_type="dataset",
            revision=revision, token=token or token_from_env(),
            local_dir=str(destination.parent))
    except Exception as exc:  # noqa: BLE001
        raise HfError(f"cannot download {repo_id}/{path}: {exc}") from exc
    source = Path(local)
    if source != destination:
        destination.write_bytes(source.read_bytes())
    return sha256_file(destination)


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_remote_files(repo_id, expected, *, token=None, revision="main"):
    """Download every expected file and compare its SHA-256."""
    findings = []
    for path, sha256 in sorted(expected.items()):
        try:
            actual = download_file(repo_id, path, Path("/tmp") / "spb-verify" / path,
                                   token=token, revision=revision)
        except HfError as exc:
            findings.append({"path": path, "reason": str(exc)})
            continue
        if actual != sha256:
            findings.append({"path": path, "reason": "sha256-mismatch"})
    return {"ok": not findings, "findings": findings}


__all__ = ["HfError", "download_file", "ensure_repo", "hf_available",
           "remote_files", "sha256_file", "token_from_env", "upload_files",
           "verify_remote_files"]
