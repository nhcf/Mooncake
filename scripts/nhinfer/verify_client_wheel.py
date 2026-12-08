#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright 2026 (C) Zhejiang Lab. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Check a freshly built client wheel and write its artifact manifest.

Called inside the selected builder after compile_client_wheel.sh. Requires
SOURCE_COMMIT, PACKAGE_VERSION, CLIENT_BACKEND and BUILDER_IMAGE. Checks wheel
identity, Python tags, RECORD hashes and required payload; records ELF dependency
requirements. Does not claim device execution, HA or target-image compatibility.
"""
import base64
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import zipfile
from email.parser import BytesParser

from packaging.tags import sys_tags
from packaging.utils import canonicalize_name, parse_wheel_filename


def verify(root):
    wheels = list((root / 'wheels').glob('*.whl'))
    if len(wheels) != 1:
        raise ValueError(f'Expected exactly one wheel, got {len(wheels)}')
    wheel = wheels[0]
    backend = os.environ['CLIENT_BACKEND']
    expected_name = 'mooncake-transfer-engine-non-cuda' if backend == 'host' else 'mooncake-transfer-engine'
    name, version, _, tags = parse_wheel_filename(wheel.name)
    if name != expected_name or str(version) != os.environ['PACKAGE_VERSION']:
        raise ValueError('Wheel distribution/version does not match build identity')
    if not tags.intersection(sys_tags()):
        raise ValueError('Wheel tags do not match the build interpreter/platform')
    elf = {}
    with zipfile.ZipFile(wheel) as z, tempfile.TemporaryDirectory() as tmp:
        names = z.namelist()
        if len(names) != len(set(names)):
            raise ValueError('Duplicate wheel entries')
        for name in names:
            if name.startswith('/') or '..' in Path(name).parts:
                raise ValueError('Unsafe wheel entry: ' + name)
        metadata_files = [n for n in names if n.endswith('.dist-info/METADATA')]
        if len(metadata_files) != 1:
            raise ValueError('Expected one distribution metadata file')
        meta = BytesParser().parsebytes(z.read(metadata_files[0]))
        if canonicalize_name(meta['Name']) != expected_name or meta['Version'] != str(version):
            raise ValueError('Wheel metadata does not match filename')
        record = metadata_files[0].rsplit('/', 1)[0] + '/RECORD'
        listed = set()
        for path, checksum, size in csv.reader(io.StringIO(z.read(record).decode())):
            listed.add(path)
            data = z.read(path)
            if path == record and not checksum:
                continue
            algorithm, encoded = checksum.split('=', 1)
            actual = base64.urlsafe_b64encode(hashlib.new(algorithm, data).digest()).rstrip(b'=').decode()
            if encoded != actual or int(size) != len(data):
                raise ValueError('Invalid RECORD entry: ' + path)
        if {n for n in names if not n.endswith('/')} != listed:
            raise ValueError('RECORD does not cover the complete payload')
        for required in ('engine.so', 'store.so', 'mooncake_master', 'mooncake_client'):
            if 'mooncake/' + required not in names:
                raise ValueError('Missing payload: ' + required)
        if not any('libetcd_wrapper' in n for n in names):
            raise ValueError('Missing etcd wrapper')
        z.extractall(tmp)
        for n in names:
            p = Path(tmp) / n
            if not p.is_file() or p.read_bytes()[:4] != b'\x7fELF':
                continue
            output = subprocess.check_output(['readelf', '-d', str(p)], text=True)
            lines = [l.strip() for l in output.splitlines() if any(k in l for k in ('NEEDED', 'RPATH', 'RUNPATH'))]
            if any('/src/' in l or '/work/' in l or '/build/' in l for l in lines):
                raise ValueError('Build-directory ELF dependency: ' + n)
            if backend == 'host' and any(k in '\n'.join(lines).lower() for k in ('libcuda', 'libmaca', 'libmc_runtime', 'libtorch')):
                raise ValueError('Device dependency in Host wheel: ' + n)
            elf[n] = lines
    result = {
        'schema_version': 1,
        'source_commit': os.environ['SOURCE_COMMIT'],
        'builder_image': os.environ['BUILDER_IMAGE'],
        'backend': backend,
        'python': platform.python_version(),
        'architecture': platform.machine(),
        'glibc': platform.libc_ver(),
        'distribution': expected_name,
        'version': str(version),
        'wheel': str(wheel.relative_to(root)),
        'sha256': hashlib.sha256(wheel.read_bytes()).hexdigest(),
        'requires_dist': meta.get_all('Requires-Dist', []),
        'elf_dependencies': elf,
        'checks': {'artifact': 'PASS', 'target_runtime': 'NOT_RUN', 'device_transfer': 'NOT_RUN'},
    }
    (root / 'metadata' / 'component-result.json').write_text(json.dumps(result, indent=2) + '\n')
    print('PASS: wheel identity, ABI tags, RECORD and ELF payload; target-runtime tests required')


if __name__ == '__main__':
    verify(Path(sys.argv[1]))
