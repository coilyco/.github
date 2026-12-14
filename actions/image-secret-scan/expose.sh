#!/usr/bin/env bash
# Hands later steps the scan and its pinned trufflehog. See docs/image-secret-scan.md.
set -euo pipefail

echo "IMAGE_SCAN=${ACTION_DIR}/scan.py" >>"${GITHUB_ENV}"
echo "TRUFFLEHOG=${SCAN_BIN}/trufflehog" >>"${GITHUB_ENV}"
