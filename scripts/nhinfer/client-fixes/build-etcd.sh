#!/bin/bash
# SPDX-FileCopyrightText: Copyright 2026 (C) Zhejiang Lab. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
# Build only the fixed 0.3.12.post1 Go wrapper; export the library and provenance.
# The source hash binds this recipe to the PermitWithoutStream removal and C ABI.
set -euo pipefail
: "${PYTHON_BIN:?}"
: "${BUILDER_ID:?}"
[[ "$PWD" == /src/mooncake && ! -e /out ]] || exit 2
printf '%s  %s\n' \
  8e0c8a3f06a86b3d31da07ddc43000953357e222bed6679bb096d81b349f77d8 \
  mooncake-common/etcd/etcd_wrapper.go | sha256sum -c -
mkdir -p /out/metadata
cd mooncake-common/etcd
CGO_ENABLED=1 go build -mod=readonly -buildmode=c-shared -o /out/libetcd_wrapper.so etcd_wrapper.go
cp go.mod go.sum /out/metadata/
go version -m /out/libetcd_wrapper.so > /out/metadata/etcd-go-build.txt
nm -D --defined-only /out/libetcd_wrapper.so > /out/metadata/symbols.txt
"$PYTHON_BIN" - <<'PY'
import hashlib, json, os, platform, subprocess
from pathlib import Path
root = Path('/out')
result = {
    'kind': 'etcd', 'source_commit': subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip(),
    'builder_image': os.environ['BUILDER_ID'], 'architecture': platform.machine(),
    'library': 'libetcd_wrapper.so',
    'sha256': hashlib.sha256((root / 'libetcd_wrapper.so').read_bytes()).hexdigest(),
    'fix': 'PR3144: disable keepalive PING without active streams',
}
(root / 'metadata/component-result.json').write_text(json.dumps(result, indent=2) + '\n')
PY
cd /out
sha256sum libetcd_wrapper.so libetcd_wrapper.h metadata/* > SHA256SUMS
