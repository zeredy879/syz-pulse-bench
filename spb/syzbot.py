"""The only network client of the benchmark: syzbot and its object storage.

Design rules:

* requests are paced, bounded and retried; a response that changes shape raises
  :class:`SourceSchemaChanged` instead of silently producing empty candidates;
* redirects are refused across hosts, and only the two syzbot feeds, bug pages,
  ``/text`` artifacts and ``storage.googleapis.com/syzbot-assets`` objects are
  ever requested;
* every response body can be cached and replayed offline, which is how the unit
  tests and the local smoke test work without touching the network.
"""

from __future__ import annotations

import base64
import hashlib
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import timezone
from pathlib import Path

from .canonical import (
    ContractError,
    atomic_write,
    canonical,
    parse_json,
    require,
    sha256_hex,
    utc,
    utc_now,
)
from .model import ASSET_URL_RE, BUG_ID_RE, COMMIT_RE

USER_AGENT = "syz-pulse-bench/2.0 (+https://github.com/zeredy879/syz-pulse-bench)"
FEED_LINK_RE = re.compile(r"/bug\?(extid|id)=([0-9a-f]{20}(?:[0-9a-f]{20})?)")
TEXT_REF_RE = re.compile(r"/text\?tag=(?:CrashReport|KernelConfig|ReproC|ReproSyz)&x=[0-9a-f]+")
HTML_BYTES_LIMIT = 8 * 1024 * 1024


class SourceError(RuntimeError):
    """An upstream response could not be used."""

    code = "source-error"


class SourceSchemaChanged(SourceError):
    code = "source-schema-changed"


class SourceUnavailable(SourceError):
    code = "source-unavailable"


class AssetUnavailable(SourceError):
    code = "asset-unavailable"


@dataclass(frozen=True)
class Response:
    url: str
    status: int
    content_type: str
    fetched_at: str
    body: bytes


class ResponseCache:
    """File-backed URL -> response cache used for offline replay and tests."""

    def __init__(self, root, offline=False):
        self.root = Path(root)
        self.offline = offline
        self.index_path = self.root / "index.json"
        self.bin_dir = self.root / "bin"
        self.bin_dir.mkdir(parents=True, exist_ok=True)
        self.entries = {}
        if self.index_path.is_file():
            document = parse_json(self.index_path.read_bytes(), "response cache")
            require(document.get("version") == 1, "unknown response cache version")
            entries = document.get("entries")
            require(isinstance(entries, dict), "invalid response cache index")
            for url, record in entries.items():
                require(isinstance(url, str) and isinstance(record, dict), "bad cache entry")
                self.entries[url] = record

    def get(self, url):
        record = self.entries.get(url)
        if record is None:
            return None
        raw = (self.bin_dir / record["file"]).read_bytes()
        require(sha256_hex(raw) == record["file"], f"corrupt cache entry for {url}")
        return Response(url=url, status=int(record["status"]),
                        content_type=record["content_type"],
                        fetched_at=record["fetched_at"], body=raw)

    def put(self, response):
        digest = sha256_hex(response.body)
        atomic_write(self.bin_dir / digest, response.body)
        self.entries[response.url] = {
            "file": digest,
            "size": len(response.body),
            "status": response.status,
            "content_type": response.content_type,
            "fetched_at": response.fetched_at,
        }

    def save(self):
        document = {"version": 1, "entries": self.entries}
        atomic_write(self.index_path, canonical(document) + b"\n")


class _SameHostRedirect(urllib.request.HTTPRedirectHandler):
    """Allow redirects only to the same host, so a source cannot leak elsewhere."""

    def redirect_request(self, request, fp, code, msg, headers, newurl):
        old = urllib.parse.urlsplit(request.full_url)
        new = urllib.parse.urlsplit(newurl)
        if (new.scheme, new.netloc) != (old.scheme, old.netloc):
            return None
        return super().redirect_request(request, fp, code, msg, headers, newurl)


def _decode_md5(header_values):
    parts = []
    for value in header_values or []:
        parts.extend(item.strip() for item in value.split(","))
    for part in parts:
        if not part.startswith("md5="):
            continue
        try:
            raw = base64.b64decode(part[4:], validate=True)
        except (ValueError, base64.binascii.Error) as exc:
            raise SourceSchemaChanged("invalid md5 in x-goog-hash") from exc
        require(len(raw) == 16, "invalid md5 length in x-goog-hash")
        return raw.hex()
    return None


class Syzbot:
    """Paced, bounded, cache-aware reader for the public syzbot dashboard."""

    def __init__(self, settings, cache=None):
        self.settings = settings
        self.cache = cache
        self._opener = urllib.request.build_opener(_SameHostRedirect())
        self._last_request = 0.0
        self.requests_made = 0

    @property
    def offline(self):
        return self.cache is not None and self.cache.offline

    def close(self):
        if self.cache is not None:
            self.cache.save()

    # -- low-level ---------------------------------------------------------
    def _pause(self):
        interval = self.settings.min_interval_seconds
        if interval <= 0:
            return
        wait = interval - (time.monotonic() - self._last_request)
        if wait > 0:
            time.sleep(wait)

    def _fetch(self, url, accept):
        attempts = self.settings.retries + 1
        last_error = None
        for attempt in range(attempts):
            self._pause()
            request = urllib.request.Request(
                url, headers={"Accept": accept, "User-Agent": USER_AGENT})
            try:
                with self._opener.open(
                        request, timeout=self.settings.timeout_seconds) as response:
                    body = response.read(self.settings.max_response_bytes + 1)
                    require(len(body) <= self.settings.max_response_bytes,
                            "response exceeds the configured size limit")
                    content_type = response.headers.get_content_type()
                    self._last_request = time.monotonic()
                    self.requests_made += 1
                    return body, content_type
            except urllib.error.HTTPError as error:
                self._last_request = time.monotonic()
                self.requests_made += 1
                if error.code == 404:
                    raise SourceUnavailable(f"not found: {url}") from error
                if error.code not in (429, 500, 502, 503, 504):
                    raise SourceUnavailable(f"HTTP {error.code}: {url}") from error
                retry_after = error.headers.get("Retry-After") if error.headers else None
                delay = _retry_delay(attempt, retry_after)
                last_error = f"HTTP {error.code}"
            except (urllib.error.URLError, TimeoutError, OSError) as error:
                self._last_request = time.monotonic()
                self.requests_made += 1
                delay = _retry_delay(attempt, None)
                last_error = f"{type(error).__name__}: {error}"
            if attempt + 1 < attempts:
                time.sleep(delay)
        raise SourceUnavailable(f"source unavailable ({last_error}): {url}")

    def _response(self, url, accept):
        if self.cache is not None:
            cached = self.cache.get(url)
            if cached is not None:
                return cached
        if self.cache is not None and self.cache.offline:
            raise SourceUnavailable(f"offline cache miss: {url}")
        body, content_type = self._fetch(url, accept)
        response = Response(url=url, status=200, content_type=content_type,
                            fetched_at=utc_now(), body=body)
        if self.cache is not None:
            self.cache.put(response)
        return response

    def _head(self, url):
        key = "HEAD " + url
        if self.cache is not None:
            cached = self.cache.get(key)
            if cached is not None:
                return parse_json(cached.body, "cached asset metadata")
        if self.cache is not None and self.cache.offline:
            raise AssetUnavailable(f"offline cache miss for asset: {url}")
        attempts = self.settings.retries + 1
        last_error = None
        for attempt in range(attempts):
            self._pause()
            request = urllib.request.Request(
                url, method="HEAD", headers={"Accept": "*/*", "User-Agent": USER_AGENT})
            try:
                with self._opener.open(
                        request, timeout=self.settings.timeout_seconds) as response:
                    headers = response.headers
                    self._last_request = time.monotonic()
                    self.requests_made += 1
                    metadata = _asset_metadata(url, headers)
                    if self.cache is not None:
                        self.cache.put(Response(
                            url=key, status=200,
                            content_type="application/x-spb-asset-head",
                            fetched_at=utc_now(), body=canonical(metadata)))
                    return metadata
            except urllib.error.HTTPError as error:
                self._last_request = time.monotonic()
                self.requests_made += 1
                if error.code in (404, 410):
                    raise AssetUnavailable(f"asset is gone: {url}") from error
                if error.code not in (429, 500, 502, 503, 504):
                    raise AssetUnavailable(f"HTTP {error.code}: {url}") from error
                last_error = f"HTTP {error.code}"
                delay = _retry_delay(attempt, error.headers.get("Retry-After")
                                     if error.headers else None)
            except (urllib.error.URLError, TimeoutError, OSError) as error:
                self._last_request = time.monotonic()
                self.requests_made += 1
                last_error = f"{type(error).__name__}: {error}"
                delay = _retry_delay(attempt, None)
            if attempt + 1 < attempts:
                time.sleep(delay)
        raise SourceUnavailable(f"asset metadata unavailable ({last_error}): {url}")

    # -- public API --------------------------------------------------------
    def observation(self):
        """Read both feeds once; returns (observation, per-feed order, titles)."""
        entries = {}
        order = {}
        titles = {}
        for feed in ("open", "fixed"):
            url = self.settings.feed_open if feed == "open" else self.settings.feed_fixed
            response = self._response(url, "application/json")
            require(response.content_type == "application/json",
                    f"syzbot {feed} feed is not JSON")
            feed_entries, feed_order, feed_titles = parse_feed(response.body, feed)
            overlap = set(entries) & set(feed_entries)
            if overlap:
                raise SourceUnavailable(
                    f"syzbot feeds disagree about {len(overlap)} issue(s); retry later")
            entries.update(feed_entries)
            order[feed] = feed_order
            titles.update(feed_titles)
        observation = {
            "schema_version": 1,
            "observed_at": utc_now(),
            "entries": entries,
        }
        return observation, order, titles

    def bug(self, extid):
        require(isinstance(extid, str) and BUG_ID_RE.fullmatch(extid),
                f"invalid syzbot issue id: {extid!r}")
        prefix, identifier = extid.split(":", 1)
        url = f"{self.settings.base_url}/bug?{prefix}={identifier}&json=1"
        response = self._response(url, "application/json")
        return parse_bug(response.body)

    def bug_html(self, extid):
        require(isinstance(extid, str) and BUG_ID_RE.fullmatch(extid),
                f"invalid syzbot issue id: {extid!r}")
        prefix, identifier = extid.split(":", 1)
        url = f"{self.settings.base_url}/bug?{prefix}={identifier}"
        response = self._response(url, "text/html")
        require(response.content_type == "text/html", "bug page is not HTML")
        require(len(response.body) <= HTML_BYTES_LIMIT, "bug page is too large")
        text = response.body.decode("utf-8", "replace")
        return text, sorted(set(ASSET_URL_RE.findall(text)))

    def text(self, ref, limit):
        require(isinstance(ref, str) and TEXT_REF_RE.fullmatch(ref),
                f"unexpected syzbot text reference: {ref!r}")
        response = self._response(self.settings.base_url + ref, "text/plain")
        require(response.content_type in ("text/plain", "text/x-markdown", "application/octet-stream"),
                "syzbot text artifact has an unexpected content type")
        require(len(response.body) <= limit, "syzbot text artifact exceeds the size limit")
        return response.body.decode("utf-8", "replace")

    def asset_meta(self, url):
        require(isinstance(url, str) and ASSET_URL_RE.fullmatch(url),
                f"unexpected asset URL: {url!r}")
        return self._head(url)


def _retry_delay(attempt, retry_after):
    if retry_after:
        try:
            return min(float(retry_after), 120.0)
        except ValueError:
            pass
    return min(2.0 ** attempt, 30.0)


def _asset_metadata(url, headers):
    size = headers.get("Content-Length") or headers.get("x-goog-stored-content-length")
    require(size is not None, "asset has no Content-Length")
    try:
        size = int(size)
    except ValueError as exc:
        raise SourceSchemaChanged("invalid asset Content-Length") from exc
    md5 = _decode_md5(headers.get_all("x-goog-hash"))
    require(md5 is not None, "asset has no md5 in x-goog-hash")
    generation = headers.get("x-goog-generation") or (headers.get("ETag") or "").strip('"')
    require(bool(generation), "asset has no generation identity")
    return {"url": url, "size": size, "md5": md5, "generation": generation[:40]}


def parse_feed(body, feed):
    """Validate one syzbot feed and return (entries, order, titles)."""
    document = parse_json(body, f"syzbot {feed} feed")
    require(isinstance(document, dict) and document.get("version") == 1,
            "unknown syzbot feed version")
    rows = document.get("Bugs")
    require(isinstance(rows, list) and rows, "syzbot feed is empty or malformed")
    entries = {}
    order = []
    titles = {}
    for row in rows:
        require(isinstance(row, dict), "invalid syzbot feed row")
        title = row.get("title")
        link = row.get("link")
        require(isinstance(title, str) and title, "invalid syzbot feed title")
        require(isinstance(link, str), "invalid syzbot feed link")
        matched = FEED_LINK_RE.fullmatch(link)
        require(matched is not None, "unexpected syzbot feed link")
        extid = f"{matched.group(1)}:{matched.group(2)}"
        require(extid not in entries, "duplicate issue in syzbot feed")
        fixes = {}
        if feed == "fixed":
            commits = row.get("fix-commits", [])
            require(isinstance(commits, list), "invalid fix-commits list")
            for commit in commits:
                require(isinstance(commit, dict), "invalid fix commit record")
                revision = commit.get("hash")
                if not revision:
                    continue
                require(isinstance(revision, str) and COMMIT_RE.fullmatch(revision),
                        "invalid fix commit hash")
                date = commit.get("date")
                fixes[revision] = utc(date) if date else None
        entries[extid] = {"feed": feed, "fix_commits": fixes}
        order.append(extid)
        titles[extid] = title
    return entries, order, titles


def parse_bug(body):
    """Validate and normalize one bug page JSON document."""
    document = parse_json(body, "syzbot bug page")
    require(isinstance(document, dict), "bug page is not an object")
    require(document.get("version") == 1, "unknown bug page version")
    title = document.get("title")
    status = document.get("status")
    require(isinstance(title, str) and title, "bug page has no title")
    require(isinstance(status, str), "bug page has no status")
    fix_time = document.get("fix-time")
    normalized = {
        "id": document.get("id"),
        "title": title,
        "status": status,
        "first_crash": _optional_instant(document.get("first-crash")),
        "last_crash": _optional_instant(document.get("last-crash")),
        "fix_time": _optional_instant(fix_time),
        "fix_commits": [],
        "crashes": [],
    }
    fix_records = document.get("fix-commits", [])
    require(isinstance(fix_records, list), "bug page fix-commits is not a list")
    for record in fix_records:
        require(isinstance(record, dict), "invalid bug page fix commit")
        fix_hash = record.get("hash")
        if fix_hash is not None:
            require(isinstance(fix_hash, str)
                    and re.fullmatch(r"[0-9a-f]{8,40}", fix_hash) is not None,
                    "invalid fix commit hash length")
        normalized["fix_commits"].append({
            "hash": fix_hash,
            "title": _optional_text(record.get("title"), "fix commit title"),
            "repo": _optional_text(record.get("repo"), "fix commit repository"),
            "branch": _optional_text(record.get("branch"), "fix commit branch"),
            "date": _optional_instant(record.get("date")),
        })
    crashes = document.get("crashes")
    require(isinstance(crashes, list) and crashes, "bug page has no crash records")
    for crash in crashes:
        require(isinstance(crash, dict), "invalid crash record")
        normalized["crashes"].append({
            "title": _optional_text(crash.get("title"), "crash title"),
            "c_reproducer": _optional_ref(crash.get("c-reproducer"), "ReproC"),
            "syz_reproducer": _optional_ref(crash.get("syz-reproducer"), "ReproSyz"),
            "crash_report": _optional_ref(crash.get("crash-report-link"), "CrashReport"),
            "kernel_config": _optional_ref(crash.get("kernel-config"), "KernelConfig"),
            "kernel_commit": _optional_commit(crash.get("kernel-source-commit")),
            "kernel_source_git": _optional_text(crash.get("kernel-source-git"),
                                                "kernel source repository"),
            "arch": _arch_of(crash.get("kernel-source-git")),
            "syzkaller_commit": _optional_commit(crash.get("syzkaller-commit")),
            "repro_opts": _optional_text(crash.get("repro-opts"), "repro options"),
        })
    return normalized


def _arch_of(git_url):
    """Best-effort build architecture from the dashboard crash record."""
    if not isinstance(git_url, str) or not git_url:
        return None
    if re.search(r"(?:^|[/-])(?:arm64|aarch64)(?:[/.]|$)", git_url):
        return "arm64"
    return "x86_64"


def _optional_instant(value):
    if value is None:
        return None
    return utc(value)


def _optional_text(value, what):
    if value is None:
        return None
    require(isinstance(value, str), f"invalid {what}")
    return value


def _optional_commit(value):
    if value is None:
        return None
    require(isinstance(value, str) and COMMIT_RE.fullmatch(value),
            "invalid kernel/syzkaller commit")
    return value


def _optional_ref(value, tag):
    if value is None:
        return None
    require(isinstance(value, str) and TEXT_REF_RE.fullmatch(value),
            f"unexpected {tag} reference")
    return value


def md5_of_bytes(data):
    return hashlib.md5(data).hexdigest()


def utc_hint(value):
    """Small helper kept for callers that only need a UTC instant string."""
    return utc(value)


__all__ = [
    "AssetUnavailable",
    "Response",
    "ResponseCache",
    "SourceError",
    "SourceSchemaChanged",
    "SourceUnavailable",
    "Syzbot",
    "md5_of_bytes",
    "parse_bug",
    "parse_feed",
]
