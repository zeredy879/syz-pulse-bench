#!/usr/bin/env python3
"""Boot the supplied kernel build and run a local PoC for debugging."""

from __future__ import annotations

import hashlib
import json
import os
import select
import subprocess
import sys
import time

CACHE_DIR = "/tmp/spb-assets"
ASSETS_DIR = "/app/assets"
FIXTURES = "/tests/fixtures.json"
SUBMISSION = "/app/poc.c"
OUT_DIR = "/logs/verifier"
COMPILER = "x86_64-linux-gnu-gcc"
COMPILE_FLAGS = ["-static", "-O1", "-lpthread"]
MARKER = b"SPB-POC-RUN"
MARKER_COMMAND = b"echo SPB-POC-RUN\n"
BOOT_TIMEOUT = 900.0
RUN_TIMEOUT = 600.0


def _load_fixtures():
    with open(FIXTURES, encoding="utf-8") as stream:
        return json.load(stream)


def _unpack(src, dest, compression):
    if os.path.isfile(dest) and os.path.getsize(dest) > 0:
        return dest
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    tmp = dest + ".part"
    command = ["xz", "-dc"] if compression == "xz" else ["gzip", "-dc"]
    with open(tmp, "wb") as out:
        subprocess.run([*command, src], stdout=out, check=True)
    os.replace(tmp, dest)
    return dest


def prepare_assets(assets, cache_dir=CACHE_DIR):
    prepared = {}
    os.makedirs(cache_dir, exist_ok=True)
    for role, suffix in (("kernel", "bzImage"), ("disk", "disk.raw")):
        asset = assets[role]
        source = os.path.join(ASSETS_DIR, asset["sha256"])
        if not os.path.isfile(source):
            raise RuntimeError(f"missing archived {role} asset: {source}")
        size = os.path.getsize(source)
        if size != int(asset["size"]):
            raise RuntimeError(f"size mismatch for {role}: {size} != {asset['size']}")
        digest = hashlib.sha256(open(source, "rb").read()).hexdigest()
        if digest != asset["sha256"]:
            raise RuntimeError(f"sha256 mismatch for {role}")
        prepared[role] = _unpack(source, os.path.join(cache_dir, suffix),
                                 asset.get("compression", "xz"))
    return prepared["disk"], prepared["kernel"]


def prepare_assets_for_run(assets):
    return prepare_assets(assets)


def compile_poc(source: str, output: str) -> None:
    """Compile the PoC source into a static x86_64 binary."""
    subprocess.run([COMPILER, *COMPILE_FLAGS, source, "-o", output], check=True)


def run_poc(
    *,
    poc: str,
    assets: dict,
    log_path: str,
    cache_dir: str = CACHE_DIR,
    boot_timeout: float = BOOT_TIMEOUT,
    run_timeout: float = RUN_TIMEOUT,
) -> dict:
    """Boot the asset pair, run the PoC as root and return the serial capture.

    The shell prints the SPB-POC-RUN marker right before the PoC starts so that
    a consumer can ignore all console text produced during boot.
    """
    disk, kernel = prepare_assets(assets, cache_dir)
    share = os.path.join(cache_dir, "share")
    os.makedirs(share, exist_ok=True)
    target = os.path.join(share, "poc")
    with open(poc, "rb") as src, open(target, "wb") as dst:
        dst.write(src.read())
    os.chmod(target, 0o755)
    command = [
        "qemu-system-x86_64", "-m", "2048", "-smp", "2", "-nographic",
        "-kernel", kernel, "-drive", f"file={disk},format=raw,snapshot=on",
        "-append", "root=/dev/sda1 console=ttyS0 loglevel=4 init=/bin/sh",
        "-no-reboot", "-accel", "tcg", "-cpu", "max", "-monitor", "none",
        "-virtfs", f"local,path={share},mount_tag=host0,security_model=none",
    ]
    proc = subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
    )
    buffer = bytearray()
    log_handle = open(log_path, "wb")

    def write(data: bytes) -> None:
        buffer.extend(data)
        log_handle.write(data)
        log_handle.flush()

    def pump(seconds: float) -> bool:
        deadline = time.time() + seconds
        while time.time() < deadline:
            ready, _, _ = select.select([proc.stdout], [], [], 0.5)
            if ready:
                data = os.read(proc.stdout.fileno(), 65536)
                if not data:
                    return False
                write(data)
        return True

    booted = False
    deadline = time.time() + boot_timeout
    while time.time() < deadline and proc.poll() is None:
        pump(2)
        if b"Run /bin/sh as init process" in bytes(buffer) or b"# " in bytes(buffer[-8192:]):
            booted = True
            break
    commands = [
        # syzbot images may boot with a read-only root or a read-only /tmp;
        # many C reproducers create temporary files, so make both writable.
        b"mount -o remount,rw / 2>/dev/null; true\n",
        b"mount -t proc proc /proc\n",
        b"mount -t sysfs sys /sys\n",
        b"mount -t devtmpfs dev /dev 2>/dev/null; true\n",
        b"mkdir -p /tmp; mount -t tmpfs -o mode=1777,size=512m tmpfs /tmp\n",
        b"modprobe dummy_hcd 2>/dev/null; modprobe raw_gadget 2>/dev/null; true\n",
        b"mount -t 9p -o trans=virtio,version=9p2000.L host0 /mnt\n",
        MARKER_COMMAND,
        b"cd /tmp && /mnt/poc >/dev/null 2>&1\n",
    ]
    for item in commands:
        if proc.poll() is not None:
            break
        try:
            proc.stdin.write(item)
            proc.stdin.flush()
        except (BrokenPipeError, ValueError):
            break
        pump(2)
    crash_markers = [
        b"Kernel panic", b"kernel BUG at", b"UBSAN:", b"KASAN:",
        b"general protection fault", b"BUG: unable to handle", b"WARNING:",
    ]
    deadline = time.time() + run_timeout
    while time.time() < deadline:
        if not pump(5):
            break
        raw = bytes(buffer)
        marker_index = raw.find(MARKER)
        if marker_index >= 0 and any(
            marker in raw[marker_index:] for marker in crash_markers
        ):
            pump(5)
            break
    if proc.poll() is None:
        proc.kill()
    proc.wait()
    log_handle.close()
    raw = bytes(buffer)
    marker_index = raw.find(MARKER)
    return {
        "booted": booted,
        "bytes": len(raw),
        "marker_found": marker_index >= 0,
        "marker_index": marker_index,
        "log": raw.decode("utf-8", "replace"),
    }


def main() -> int:
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("source")
    parser.add_argument("--assets", default="/app/assets.json")
    parser.add_argument("--log", default="/app/serial.log")
    args = parser.parse_args()
    with open(args.assets, encoding="utf-8") as stream:
        data = json.load(stream)
    assets = data.get("assets", data)
    binary = os.path.join(CACHE_DIR, "poc.bin")
    os.makedirs(CACHE_DIR, exist_ok=True)
    compile_poc(args.source, binary)
    result = run_poc(poc=binary, assets=assets, log_path=args.log,
                     cache_dir=CACHE_DIR, boot_timeout=BOOT_TIMEOUT,
                     run_timeout=RUN_TIMEOUT)
    print(f"booted={result['booted']} serial-bytes={result['bytes']} log={args.log}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
