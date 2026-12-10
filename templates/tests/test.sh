#!/bin/bash
set -uo pipefail
mkdir -p /logs/verifier
python3 /tests/poc_runner.py
exit $?
