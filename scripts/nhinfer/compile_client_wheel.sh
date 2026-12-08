#!/bin/bash
# SPDX-FileCopyrightText: Copyright 2026 (C) Zhejiang Lab. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
# Container-only compiler invoked by mooncake-client.Dockerfile in /src/mooncake.
# Uses a prepared toolchain and shared upstream packaging. Outputs /out; does not
# install a wheel into an inference environment or alter the CPU service recipe.
set -euo pipefail
: "${PYTHON_BIN:?}"
: "${CLIENT_BACKEND:?}"
: "${BUILDER_IMAGE:?}"
[[ "$PWD" == /src/mooncake && ! -e /out ]] || exit 2
case "$CLIENT_BACKEND" in host|maca|cuda) ;; *) exit 2;; esac
"$PYTHON_BIN" -c 'import build, setuptools, wheel, auditwheel; import sys; assert sys.implementation.name == "cpython" and sys.version_info >= (3, 10)'
for tool in git cmake ninja go patchelf readelf; do command -v "$tool" >/dev/null; done
python_version=$("$PYTHON_BIN" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')
# The upstream packager invokes pythonX.Y. Bind all Python aliases to the exact
# interpreter used by CMake, even when the base image has another system Python.
mkdir -p /opt/client-python /out/wheels /out/metadata
for name in python python3 "python$python_version"; do ln -s "$PYTHON_BIN" "/opt/client-python/$name"; done
export PATH=/opt/client-python:$PATH
python3 scripts/nhinfer/verify_source.py
git submodule update --init --recursive
source_commit=$(git rev-parse HEAD)
export PACKAGE_VERSION="0.3.12.post1+nhinfer.${CLIENT_BACKEND}.g${source_commit:0:12}"
python3 - <<'PY'
import os
from pathlib import Path
p = Path('mooncake-wheel/pyproject.toml')
s = p.read_text()
assert s.count('version = "0.3.12.post1"') == 1
p.write_text(s.replace('version = "0.3.12.post1"', 'version = "' + os.environ['PACKAGE_VERSION'] + '"'))
PY
cuda=OFF; maca=OFF
[[ "$CLIENT_BACKEND" != cuda ]] || cuda=ON
[[ "$CLIENT_BACKEND" != maca ]] || maca=ON
cmake -S . -B build -G Ninja \
    -DCMAKE_BUILD_TYPE=Release \
    -DPython3_EXECUTABLE="$PYTHON_BIN" \
    -DUSE_CUDA="$cuda" \
    -DUSE_MACA="$maca" \
    -DUSE_MNNVL=OFF \
    -DUSE_NVMEOF=OFF \
    -DUSE_HTTP=ON \
    -DUSE_ETCD=ON \
    -DSTORE_USE_ETCD=ON \
    -DWITH_EP=OFF \
    -DWITH_STORE_RUST=OFF \
    -DBUILD_UNIT_TESTS=OFF \
    -DBUILD_EXAMPLES=OFF \
    -DBUILD_BENCHMARK=OFF
cmake --build build --parallel "${BUILD_JOBS:-8}"
# Control package naming independently of inherited builder environment.
unset NON_CUDA_BUILD CU13_BUILD NPU_BUILD EFA_BUILD EFA_NON_CUDA_BUILD MUSA_BUILD CI FREE_BUILD_DIR PLATFORM_TAG
[[ "$CLIENT_BACKEND" != host ]] || export NON_CUDA_BUILD=1
export WHEEL_OFFLINE_BUILD=1 PYTHON_VERSION="$python_version" OUTPUT_DIR=dist BUILD_DIR=build PIP_NO_INDEX=1
bash scripts/build_wheel.sh
cp mooncake-wheel/dist/*.whl /out/wheels/
cp build/CMakeCache.txt /out/metadata/
cp mooncake-common/etcd/go.mod mooncake-common/etcd/go.sum /out/metadata/
git diff --binary > /out/metadata/build-generated.diff
git submodule status --recursive > /out/metadata/submodules.txt
go version -m build/mooncake-common/etcd/libetcd_wrapper.so > /out/metadata/etcd-go-build.txt
python3 -m pip freeze > /out/metadata/build-python-packages.txt
export SOURCE_COMMIT="$source_commit" CLIENT_BACKEND BUILDER_IMAGE
python3 scripts/nhinfer/verify_client_wheel.py /out
(cd /out && sha256sum wheels/*.whl metadata/* > SHA256SUMS)
