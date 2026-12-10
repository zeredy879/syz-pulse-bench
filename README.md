<div align="center">

<h2>A plausible patch is not proof. Can your agent reproduce the crash on the exact kernel build that syzbot caught crashing?</h2>

<p><strong>Syz Pulse Bench</strong> is a runtime-only benchmark built from real syzbot crashes, with the exact vulnerable kernel and disk archived for every task. We built it because a patch can look right without proving an agent understands the bug; a reproducible kernel crash on the original build cannot be talked around.</p>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/banner-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="assets/banner-light.svg">
  <img src="assets/banner-light.svg" alt="Syz Pulse Bench: real syzbot crashes, exact archived kernel builds, one binary reward" width="860">
</picture>

[Bench dataset](https://huggingface.co/datasets/zeredy879/syz-pulse-bench) ·
[Artifacts archive](https://huggingface.co/datasets/zeredy879/syz-pulse-bench-artifacts) ·
[Workflow](docs/WORKFLOW.md) ·
[Harbor tasks](docs/HARBOR.md) ·
[Actions](https://github.com/zeredy879/syz-pulse-bench/actions)

[![CI](https://img.shields.io/github/actions/workflow/status/zeredy879/syz-pulse-bench/ci.yml?branch=main&label=CI)](https://github.com/zeredy879/syz-pulse-bench/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Hugging Face](https://img.shields.io/badge/Hugging%20Face-dataset-yellow)](https://huggingface.co/datasets/zeredy879/syz-pulse-bench)

</div>

Each task pairs a sanitized syzbot report with the exact archived kernel and
disk image that produced the crash. The agent writes one C PoC at `/app/poc.c`.
The verifier boots that build under QEMU and checks for the recorded crash
signature.

The reward is binary. There is no patch to write, no static-analysis score, no
LLM judge and no reference answer in the public task.

## At a glance

| | |
| --- | --- |
| Task source | syzbot reports with a C reproducer and live build assets |
| Input | crash report, kernel config, exact kernel and disk build, offline sandbox |
| Deliverable | one C file, `/app/poc.c` |
| Verifier | QEMU boot of the archived build; target signature after a serial marker |
| Reward | `1` when the target crash is reproduced, `0` otherwise; verifier errors are reported separately |
| Distribution | Harbor task packages on Hugging Face; raw builds in a companion artifacts dataset |
| Corpus | living: capture appends tasks, the release manifest selects the active set |

The release manifest is the source of truth for the active set. The current seed
corpus is small, and it grows as the scheduled capture finds new usable crashes.

## Evaluate

Released packages are generic Harbor tasks. Download and run one directly:

```bash
# 1. get a package listed in release.json
hf download zeredy879/syz-pulse-bench "tasks/<package>.tar.gz" \
  --repo-type dataset --local-dir pkgs

# 2. unpack and lint it
mkdir -p task
tar -xzf "pkgs/tasks/<package>.tar.gz" -C task
harbor lint task

# 3. run an agent
harbor run --path task --agent <agent> --model <model>
```

The image build downloads the archived kernel and disk from the artifacts
dataset and verifies their hashes. The agent and verifier containers themselves
run with `network_mode = "no-network"`.

To build a fully offline task, export it from this repository:

```bash
git clone https://github.com/zeredy879/syz-pulse-bench.git
cd syz-pulse-bench
python3 -m pip install .

python -m spb export --task <task-id> --out exported/<task-id>
harbor lint exported/<task-id>
```

`spb export` embeds the exact kernel and disk bytes in both the agent and
verifier images. Public packages do not include a solution, so the `oracle`
agent is intentionally unavailable.

## What a task contains

```text
/app
├── README.txt              environment inventory
├── crash_report.txt        sanitized syzbot report
├── kernel_config.txt       config of the failing build
├── assets/<sha256>         exact kernel and boot disk
├── run_poc.py              boots the build locally for debugging
└── poc.c                   the deliverable
```

The verifier runs a separate offline container built from `tests/`:

1. compile `/app/poc.c`; a missing or uncompilable file scores `0`;
2. check the archived kernel and disk against their recorded size and SHA-256;
3. boot the exact pair under QEMU;
4. print `SPB-POC-RUN` on the serial console and run the PoC as root;
5. require the target tokens from `fixtures.json` after the marker; write `1` or
   `0` to `/logs/verifier/reward.txt`.

The score file also records whether the kernel booted and whether the marker was
seen. A boot or infrastructure failure exits as a verifier error instead of
silently becoming a benchmark zero.

## How tasks get here

```text
syzbot feeds
  → C reproducer + x86_64 + report/config + matched kernel/disk
  → priority screen and duplicate check
  → download and verify kernel, disk, vmlinux, mount, report, config, repro
  → SHA-256 archive in the artifacts dataset
  → append one immutable catalog record
```

```text
catalog + archived materials
  → generic Harbor package
  → bench dataset + release manifest
```

Capture runs every six hours, release daily and audit weekly through GitHub
Actions. Hugging Face stores the bytes. See
[docs/WORKFLOW.md](docs/WORKFLOW.md) for the full lifecycle and
[docs/HARBOR.md](docs/HARBOR.md) for the package contract.

## Repository

| Path | Contents |
| --- | --- |
| [`spb/`](spb/) | capture, release, export and audit CLI |
| [`templates/`](templates/) | Harbor task templates and the generic QEMU verifier |
| [`config/capture.toml`](config/capture.toml) | capture gates, caps and timeouts |
| [`catalog/`](catalog/) | append-only task and screening logs, plus the release manifest |
| [`docs/`](docs/) | workflow, Harbor and operations documentation |
| [`assets/`](assets/) | light and dark brand assets used by this page |

## Status and limits

- **Runtime only.** A task is tied to its archived build. There is no patch
  task, static-analysis task or prose task.
- **Capture is selective.** Only x86_64 bugs with a C reproducer, a report, a
  config and matched live assets become tasks. The corpus grows in small bursts.
- **One number.** The verifier returns `0` or `1`. There is no partial credit and
  no leaderboard in this repository.
- **No solution in public packages.** The original C reproducer and `vmlinux`
  remain in the evaluation-only artifacts dataset for audit.
- **Contamination is not solved.** syzbot is public, so a model may have seen the
  report or reproducer during training. Rollouts run offline and reports are
  sanitized, but training data is not controlled.
- **Mount images are archived but not yet used by the generic verifier.** Tasks
  whose reproducer depends on a mount image may not be solvable until that path
  is added.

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
