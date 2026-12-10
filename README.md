<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/banner-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="assets/banner-light.svg">
  <img src="assets/banner-light.svg" alt="Syz Pulse Bench: real syzbot crashes, exact archived kernel builds, one binary reward" width="860">
</picture>

**A living benchmark for AI agents to reproduce real Linux kernel crashes.**

**Living. Reproducible. Runtime-verified.**

[GitHub](https://github.com/zeredy879/syz-pulse-bench) ·
[Hugging Face packages](https://huggingface.co/datasets/zeredy879/syz-pulse-bench) ·
[Hugging Face artifacts](https://huggingface.co/datasets/zeredy879/syz-pulse-bench-artifacts) ·
[Harbor Hub](https://hub.harborframework.com/datasets/zeredy879/syz-pulse-bench) ·
[Community leaderboard](leaderboard/README.md)

[![CI](https://img.shields.io/github/actions/workflow/status/zeredy879/syz-pulse-bench/ci.yml?branch=main&label=CI)](https://github.com/zeredy879/syz-pulse-bench/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Harbor](https://img.shields.io/badge/Harbor-Hub-black)](https://hub.harborframework.com/)

</div>

Syz Pulse Bench turns real syzbot reports into runtime reproduction tasks. Each
task includes a sanitized crash report, the kernel config and the exact
prebuilt kernel and disk image that produced the crash. The agent writes one C
PoC at `/app/poc.c`; the verifier boots that archived build under QEMU and
checks for the recorded crash signature.

A task is solved only when the target crash appears. There is no patch to
write, no static-analysis score, no LLM judge and no reference answer in the
public task.

## Quick Start

The native distribution is the Harbor Hub dataset
[`zeredy879/syz-pulse-bench`](https://hub.harborframework.com/datasets/zeredy879/syz-pulse-bench).
A single-task smoke test is the cheapest way to start:

```bash
# install the pinned Harbor CLI
python3 -m pip install 'harbor==0.28.0'

# one task from the rolling latest snapshot
harbor run -d zeredy879/syz-pulse-bench@latest \
  -i zeredy879/<task-id> \
  --agent <agent> --model <model>
```

Run the full active snapshot by omitting `-i`. Leaderboard results must name
the immutable snapshot in `catalog/reference-snapshot.json`; `latest` is only
for exploration. The current reference snapshot and its task list are in
[`catalog/reference-snapshot.json`](catalog/reference-snapshot.json) and
[`catalog/snapshots/`](catalog/snapshots/).

The same tasks are available as Hugging Face packages:

```bash
hf download zeredy879/syz-pulse-bench "tasks/<package>.tar.gz" \
  --repo-type dataset --local-dir pkgs

mkdir -p task
tar -xzf pkgs/tasks/<package>.tar.gz -C task
harbor lint task
harbor run --path task --agent <agent> --model <model>
```

The package references the archived kernel and disk by content hash. Image
build downloads them from the artifacts dataset and verifies SHA-256. The agent
and verifier containers run offline.

## Community Leaderboard

<!-- BEGIN LEADERBOARD -->
Community-run results for the reference snapshot `spb-6b88c902acf25101` (5 tasks). Each row is a reviewed pull request with published evidence; a score is self-reported unless the Trust column records validation.

| Agent | Model | Pass@1 | Solved/Total | Cost | Snapshot/Tag | Trust | Report |
| --- | --- | ---: | ---: | ---: | --- | --- | --- |
| — | — | — | — | — | — | — | — |

No community submissions target this snapshot yet. The list is intentionally community-run: entries appear only when a reviewed pull request adds a published evaluation report and reproducible evidence, so the placeholder is expected rather than an unpopulated pipeline. See [the submission guide](leaderboard/README.md) to add a run.

Rules and protocol: [leaderboard/README.md](leaderboard/README.md), [protocol v1](leaderboard/protocol.md).
<!-- END LEADERBOARD -->

Evaluation is decentralized. The project does not run paid model rollouts or
host a central evaluation service. Results are submitted through GitHub pull
requests with an immutable dataset revision, evaluation configuration and
result evidence. See [leaderboard/README.md](leaderboard/README.md) for the
submission format, [leaderboard/protocol.md](leaderboard/protocol.md) for the
evaluation protocol and [docs/LEADERBOARD.md](docs/LEADERBOARD.md) for
validation and trust levels.

## Benchmark Methodology

Capture watches the open and fixed syzbot feeds. A candidate becomes a task only
when all of these hold:

- there is a C reproducer, not only a syz reproducer;
- the crash was recorded on x86_64;
- the crash report and kernel config are available;
- the exact kernel and disk assets for the crashing build are still live;
- the crash class yields a deterministic target signature;
- the signature is not already represented in the catalog.

Capture downloads the kernel, disk and optional vmlinux/mount images, verifies
the syzbot size and MD5 headers, stores the bytes by SHA-256 in the artifacts
dataset, and appends one immutable record to `catalog/tasks.jsonl`. Nothing in
a task is fetched from syzbot after capture.

The corpus is living: capture keeps appending. A release manifest selects the
active set. Immutable snapshots preserve the exact task membership used by the
leaderboard even after tasks are retired from the rolling collection.

## Dataset and Task Lifecycle

```text
syzbot feeds
  → hard gates and priority screen
  → download and verify exact assets
  → SHA-256 archive
  → append catalog record

catalog + archive
  → generic Harbor task package
  → Hugging Face bench + artifacts
  → Harbor Hub dataset snapshot
  → GitHub release manifest + snapshot record
```

The lightweight task package contains `task.toml`, `instruction.md`, the agent
environment and the generic verifier. It contains no kernel, disk, vmlinux or
reference solution. Public packages reference the artifacts dataset; the
original syzbot C reproducer stays in the evaluation-only artifacts archive.

```text
/app
├── README.txt
├── crash_report.txt
├── kernel_config.txt
├── assets/<sha256>       exact kernel and boot disk
├── run_poc.py            local QEMU helper
└── poc.c                 deliverable
```

The verifier compiles `/app/poc.c`, boots the archived pair under QEMU, prints
`SPB-POC-RUN`, runs the PoC as root, and requires the target tokens after the
marker. A successful reproduction writes reward `1`; a wrong or missing PoC
writes `0`; a boot or asset failure is a verifier error, not a zero.

## Evaluation Protocol

The standard protocol is Pass@1: one independent trial per task on a named
immutable snapshot. The minimum report records:

- snapshot release id and task count;
- agent name and version;
- model provider, name and version;
- trials per task, timeout and token/cost budget;
- network policy;
- execution environment;
- verifier revision;
- per-task rewards and the aggregated `tasks_solved / tasks_total`.

`latest` results are exploratory. Leaderboard comparisons use the designated
reference snapshot, and different snapshots are never mixed in one ranking.
Full protocol and submission rules: [leaderboard/protocol.md](leaderboard/protocol.md).

## Architecture

```text
capture.yml  → syzbot, artifacts dataset, catalog
release.yml  → Hugging Face packages, Harbor Hub snapshot, release state
audit.yml    → catalog ↔ artifacts ↔ packages ↔ Harbor/snapshot consistency
ci.yml       → offline unit and contract tests
leaderboard.yml → submission validation and README leaderboard rendering
```

All automation runs on GitHub Actions. Hugging Face stores durable binary
assets. Harbor Hub distributes the native dataset. There is no dedicated
service, database or always-running worker.

Repository layout:

| Path | Contents |
| --- | --- |
| [`spb/`](spb/) | capture, release, export, audit, Harbor publication and leaderboard CLI |
| [`templates/`](templates/) | Harbor task templates and the generic QEMU verifier |
| [`config/capture.toml`](config/capture.toml) | capture gates, caps, timeouts and Harbor namespace |
| [`catalog/`](catalog/) | task/screen logs, release manifest, immutable snapshots and Harbor publication state |
| [`leaderboard/`](leaderboard/) | schema, protocol, submissions, reports and generated ranking |
| [`docs/`](docs/) | workflow, Harbor, leaderboard and operations documentation |

## Reproducibility and Limitations

- **Exact build, exact crash.** A task is tied to its archived kernel and disk.
  There is no patch task or re-basing to a newer kernel.
- **Capture is selective.** Hangs, deadlocks and bugs without a live C
  reproducer or matched assets are skipped. The corpus grows in bursts.
- **Contamination is not solved.** syzbot is public, so a model may have seen a
  report or reproducer during training. Rollouts run offline and reports are
  sanitized, but training data is not controlled.
- **The verifier runs the PoC as root.** The target signature check and marker
  prevent accidental credit, but a deliberately adversarial PoC can write to
  the kernel console. The benchmark measures reproduction, not a hardened
  sandbox escape contest.
- **Mount images are archived but not yet used by the generic verifier.** Tasks
  whose reproducer depends on a mount image may not be solvable until that path
  is implemented.
- **Hosted Harbor execution is not validated.** Self-hosted x86_64 Docker with
  QEMU TCG is the supported configuration. Registry publication and hosted
  execution are separate concerns.

## Contributing and Result Submission

Task improvements, verifier fixes and documentation corrections are welcome as
pull requests. Leaderboard submissions must include reproducible evaluation
metadata and evidence; see [leaderboard/README.md](leaderboard/README.md). Do
not submit fabricated scores, hidden human intervention, oracle lookup or
task-specific hardcoding.

## Citation

If you use this benchmark in your work, cite the repository:

```bibtex
@misc{syzpulsebench2026,
  title  = {Syz Pulse Bench: Runtime Reproduction of Real Linux Kernel Crashes},
  year   = {2026},
  url    = {https://github.com/zeredy879/syz-pulse-bench},
  note   = {Runtime-only benchmark built from syzbot reports}
}
```

## License

Benchmark metadata, task packages, verifier and documentation are released
under the [MIT license](LICENSE). Captured Linux kernel code and kernel images
remain GPL-2.0-or-later; syzbot reports, configs and disk images retain their
upstream terms.
