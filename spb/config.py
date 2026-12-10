"""Configuration for the runtime capture and release pipelines."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

from .canonical import ContractError, require

DEFAULT_CONFIG = Path(__file__).resolve().parents[1] / "config" / "capture.toml"


@dataclass(frozen=True)
class SourceSettings:
    base_url: str
    feed_open: str
    feed_fixed: str
    timeout_seconds: int
    min_interval_seconds: float
    retries: int
    max_response_bytes: int


@dataclass(frozen=True)
class StorageSettings:
    artifacts_repo: str
    bench_repo: str


@dataclass(frozen=True)
class CaptureSettings:
    max_tasks_per_run: int
    max_inspections_per_run: int
    max_download_bytes: int
    rescreen_days: int
    report_max_bytes: int
    config_max_bytes: int
    repro_max_bytes: int
    asset_max_bytes: int
    evidence_tier: str
    target_classes: tuple
    excluded_titles: tuple


@dataclass(frozen=True)
class VerifierSettings:
    agent_timeout_sec: int
    verifier_timeout_sec: float
    build_timeout_sec: int
    boot_timeout_sec: int
    run_timeout_sec: int


@dataclass(frozen=True)
class HarborSettings:
    namespace: str
    dataset: str
    public: bool


@dataclass(frozen=True)
class Config:
    source: SourceSettings
    storage: StorageSettings
    capture: CaptureSettings
    verifier: VerifierSettings
    harbor: HarborSettings


def _require_table(values, name):
    require(name in values and isinstance(values[name], dict), f"config is missing [{name}]")
    return values[name]


def load_config(path=None):
    path = Path(path or DEFAULT_CONFIG)
    require(path.is_file(), f"config not found: {path}")
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ContractError(f"invalid config: {exc}") from exc
    source = _require_table(data, "source")
    storage = _require_table(data, "storage")
    capture = _require_table(data, "capture")
    verifier = _require_table(data, "verifier")
    harbor = data.get("harbor") or {}
    namespace = str(harbor.get("namespace") or "zeredy879")
    dataset = str(harbor.get("dataset") or f"{namespace}/syz-pulse-bench")
    settings = Config(
        source=SourceSettings(
            base_url=source["base_url"], feed_open=source["feed_open"],
            feed_fixed=source["feed_fixed"],
            timeout_seconds=int(source["timeout_seconds"]),
            min_interval_seconds=float(source["min_interval_seconds"]),
            retries=int(source["retries"]),
            max_response_bytes=int(source["max_response_bytes"]),
        ),
        storage=StorageSettings(
            artifacts_repo=storage["artifacts_repo"],
            bench_repo=storage["bench_repo"],
        ),
        capture=CaptureSettings(
            max_tasks_per_run=int(capture["max_tasks_per_run"]),
            max_inspections_per_run=int(capture["max_inspections_per_run"]),
            max_download_bytes=int(capture["max_download_bytes"]),
            rescreen_days=int(capture["rescreen_days"]),
            report_max_bytes=int(capture["report_max_bytes"]),
            config_max_bytes=int(capture["config_max_bytes"]),
            repro_max_bytes=int(capture["repro_max_bytes"]),
            asset_max_bytes=int(capture["asset_max_bytes"]),
            evidence_tier=str(capture.get("evidence_tier", "guided")),
            target_classes=tuple(capture.get("target_classes") or
                                 ["KASAN", "general protection fault", "BUG", "UBSAN", "WARNING"]),
            excluded_titles=tuple(capture.get("excluded_titles") or ()),
        ),
        verifier=VerifierSettings(
            agent_timeout_sec=int(verifier["agent_timeout_sec"]),
            verifier_timeout_sec=float(verifier["verifier_timeout_sec"]),
            build_timeout_sec=int(verifier["build_timeout_sec"]),
            boot_timeout_sec=int(verifier["boot_timeout_sec"]),
            run_timeout_sec=int(verifier["run_timeout_sec"]),
        ),
        harbor=HarborSettings(
            namespace=namespace,
            dataset=dataset,
            public=bool(harbor.get("public", True)),
        ),
    )
    return settings


__all__ = ["Config", "DEFAULT_CONFIG", "load_config"]
