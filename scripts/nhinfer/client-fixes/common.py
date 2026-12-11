#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright 2026 (C) Zhejiang Lab. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Mooncake-owned package/ELF/C-ABI checks; no integration-repository imports."""
import hashlib
import importlib.metadata as metadata
import importlib.machinery
import json
import os
from pathlib import Path
import re
import subprocess
import sys

PACKAGES = {"mooncake": ("mooncake-transfer-engine", "mooncake-transfer-engine-non-cuda")}

ETCD_EXPORTS = """
NewEtcdClient EtcdPutWrapper EtcdGetWrapper
EtcdDeleteWrapper EtcdCloseWrapper NewStoreEtcdClient
EtcdStoreResetClientWrapper NewSnapshotEtcdClient EtcdStoreGetWrapper
EtcdStoreGrantLeaseWrapper EtcdStoreRevokeLeaseWrapper EtcdStoreCreateWithLeaseWrapper
EtcdStoreWatchUntilDeletedWrapper EtcdStoreCancelWatchWrapper EtcdStoreKeepAliveWrapper
EtcdStoreCancelKeepAliveWrapper EtcdStoreWaitKeepAliveReadyWrapper EtcdStorePutWrapper
EtcdStoreCreateWrapper EtcdStoreBatchCreateWrapper EtcdStoreGetWithPrefixWrapper
EtcdStoreGetRangeAsJsonWrapper EtcdStoreGetFirstKeyWithPrefixWrapper EtcdStoreGetLastKeyWithPrefixWrapper
EtcdStoreDeleteRangeWrapper EtcdStoreWatchWithPrefixFromRevisionWrapper EtcdStoreWaitWatchWithPrefixStoppedWrapper
EtcdStoreCancelWatchWithPrefixWrapper SnapshotStorePutWrapper SnapshotStoreGetWrapper
SnapshotStoreDeleteWrapper
""".split()


def public_version(value):
    try:
        from packaging.version import Version
    except ImportError:
        from pip._vendor.packaging.version import Version
    return Version(Version(value).public)

def sha(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()

def snapshot(names):
    state = {}
    for name in names:
        try:
            dist = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            state[name] = None
            continue
        files = {}
        for member in dist.files or []:
            path = Path(dist.locate_file(member))
            if path.is_file() and path.suffix != ".pyc":
                files[str(path)] = sha(path)
        if not files:
            raise ValueError(f"保护包缺少文件清单: {name}")
        state[name] = {"version": dist.version, "files": files}
    return state

def check_native_dependencies(paths):
    """Resolve actual ELF dependencies in the target image, including executables."""
    result = {}
    for path in sorted(set(map(Path, paths))):
        if not path.is_file():
            continue
        with path.open("rb") as stream:
            if stream.read(4) != b"\x7fELF":
                continue
        probe = subprocess.run(["ldd", str(path)], capture_output=True, text=True,
                               env={**os.environ, "LC_ALL": "C"})
        output = (probe.stdout + probe.stderr).strip()
        static = probe.returncode == 1 and output in ("not a dynamic executable", "statically linked")
        if "not found" in output or (probe.returncode and not static):
            raise ValueError(f"原生库依赖检查失败: {path}\n{output}\n"
                             "请核对目标镜像的系统及设备运行库；目标运行环境需提供系统依赖与设备运行库")
        result[str(path)] = output
    return result

def check_extension_files(dist):
    """Resolve extension filenames without importing the package or its drivers."""
    owned = {Path(dist.locate_file(f)).resolve() for f in dist.files or []}
    package = Path(dist.locate_file('mooncake')).resolve()
    found = {}
    for name in ('engine', 'store'):
        spec = importlib.machinery.PathFinder.find_spec('mooncake.' + name, [str(package)])
        if spec is None or not isinstance(spec.loader, importlib.machinery.ExtensionFileLoader):
            raise ValueError('Missing native Mooncake extension: ' + name)
        path = Path(spec.origin).resolve()
        if path not in owned or path.parent != package:
            raise ValueError('Extension resolved outside the selected wheel: ' + str(path))
        with path.open('rb') as stream:
            if stream.read(4) != b'\x7fELF':
                raise ValueError('Invalid extension ELF: ' + str(path))
        found[name] = str(path)
    return found

def probe_wrapper(path):
    """Run in a fresh process; exercise C ABI without contacting an etcd server."""
    import ctypes
    lib = ctypes.CDLL(str(path))
    for name in ETCD_EXPORTS:
        getattr(lib, name)  # Missing symbols fail even if the library loads.
    for name in ('NewEtcdClient', 'NewStoreEtcdClient', 'NewSnapshotEtcdClient',
                 'EtcdStoreResetClientWrapper'):
        call = getattr(lib, name)
        call.argtypes = [ctypes.c_char_p, ctypes.POINTER(ctypes.c_char_p)]
        call.restype = ctypes.c_ssize_t  # GoInt in the generated c-shared header.
        error = ctypes.c_char_p()
        code = call(b'', ctypes.byref(error))
        if code != -1 or error.value != b'no valid endpoints provided':
            raise ValueError(f'{name}: unexpected empty-endpoint result {code}, {error.value!r}')
    return {'load': 'PASS', 'symbols': ETCD_EXPORTS, 'empty_endpoint_calls': 'PASS'}

def check_wrappers(paths):
    paths = sorted(set(map(Path, paths)))
    if not paths or any(not p.is_file() for p in paths):
        raise ValueError('Missing installed etcd wrapper')
    native = check_native_dependencies(paths)
    probes = {}
    for path in paths:
        probe = subprocess.run([sys.executable, str(Path(__file__).resolve()),
                                '--check-wrapper', str(path)],
                               capture_output=True, text=True, timeout=30)
        if probe.returncode:
            raise ValueError(f'Wrapper C ABI check failed: {path}\n{probe.stdout}{probe.stderr}')
        probes[str(path)] = json.loads(probe.stdout)
    return native, probes

def etcd_members(dist, require_wrapper=True):
    files = list(dist.files or [])
    wrappers = [f for f in files if re.fullmatch(r'libetcd_wrapper(?:-[\w]+)?\.so(?:\.[\d.]+)?', Path(f).name)]
    records = [f for f in files if str(f).endswith('.dist-info/RECORD')]
    if len(records) != 1 or not Path(dist.locate_file(records[0])).is_file():
        raise ValueError(f'Mooncake {dist.version} lacks a wheel RECORD; '
                         'restore the package file manifest before replacing or repairing it')
    if require_wrapper and not wrappers:
        raise ValueError(f'Mooncake {dist.version} lacks an etcd wrapper required by this repair')
    return files, wrappers, records

if __name__ == "__main__":
    if sys.argv[1] != "--check-wrapper":
        raise SystemExit("Expected --check-wrapper")
    print(json.dumps(probe_wrapper(Path(sys.argv[2]).resolve())))
