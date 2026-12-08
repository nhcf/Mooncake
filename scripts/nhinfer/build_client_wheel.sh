#!/bin/bash
# SPDX-FileCopyrightText: Copyright 2026 (C) Zhejiang Lab. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
# Export a client wheel from clean source; never install into a runtime or push.
# Required: BUILDER_IMAGE (digest), CLIENT_BACKEND (host/maca/cuda), PYTHON_BIN
# (absolute path inside builder), OUTPUT_DIR (new directory outside the checkout).
# Builder must supply the SDK/development dependencies; unknown backends fail.
set -euo pipefail
repo_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
cd "$repo_root"
: "${BUILDER_IMAGE:?Set a prepared toolchain image pinned by digest}"
: "${CLIENT_BACKEND:?Set host, maca or cuda}"
: "${PYTHON_BIN:?Set the builder Python absolute path}"
: "${OUTPUT_DIR:?Set a new output directory outside the checkout}"
[[ "$BUILDER_IMAGE" =~ @sha256:[a-f0-9]{64}$ ]] || { echo 'Builder digest required' >&2; exit 2; }
case "$CLIENT_BACKEND" in host|maca|cuda) ;; *) echo 'Unsupported backend' >&2; exit 2;; esac
[[ "$PYTHON_BIN" == /* ]] || { echo 'PYTHON_BIN must be absolute' >&2; exit 2; }
build_jobs=${BUILD_JOBS:-8}
[[ "$build_jobs" =~ ^[1-9][0-9]*$ ]] || exit 2
output=$(realpath -m -- "$OUTPUT_DIR")
case "$output/" in "$repo_root/"*) echo 'Output must be outside checkout' >&2; exit 2;; esac
[[ ! -e "$output" ]] || { echo 'Output already exists; select a new directory' >&2; exit 2; }
[[ -d .git && -z $(git status --porcelain --untracked-files=normal) ]] || {
    echo 'Use a clean committed ordinary clone' >&2; exit 2;
}
python3 scripts/nhinfer/verify_source.py
docker buildx build \
    --file docker/mooncake-client.Dockerfile \
    --target wheel-export \
    --build-arg "BUILDER_IMAGE=$BUILDER_IMAGE" \
    --build-arg "CLIENT_BACKEND=$CLIENT_BACKEND" \
    --build-arg "PYTHON_BIN=$PYTHON_BIN" \
    --build-arg "BUILD_JOBS=$build_jobs" \
    --output "type=local,dest=$output" \
    .
(cd "$output" && sha256sum -c SHA256SUMS)
echo "PASS: client artifacts exported to $output; target-runtime validation is separate"
