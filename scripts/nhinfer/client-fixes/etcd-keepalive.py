#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright 2026 (C) Zhejiang Lab. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Inspect or apply the versioned etcd keepalive client fix via protocol v1.

Read JSON from --request (default stdin), write JSON to --result (default
stdout). inspect is read-only; apply checks the artifact and installed package,
updates only wrappers/RECORD and validates without initializing any device.
All code and dependencies for this repair are owned by this source repository.
"""
import base64
import csv
import hashlib
import importlib.metadata as metadata
import json
from pathlib import Path
import shutil
import sys
import zipfile

from common import (PACKAGES, public_version, sha, snapshot,
                    check_wrappers, check_extension_files, etcd_members)

RULE = next(item for item in json.loads(Path(__file__).with_name('manifest.json').read_text())['fixes']
            if item['id'] == Path(__file__).stem)
VERSIONS = RULE['versions']
SOURCE_FILES = RULE['wheel_source_files']


def repair_etcd(root, distribution, result):
    """Preserve distribution identity and all payload except wrappers and RECORD."""
    if result.get('kind') != 'etcd':
        raise ValueError('Expected standalone etcd artifact')
    library = root / result['library']
    if library != root / 'libetcd_wrapper.so' or sha(library) != result['sha256']:
        raise ValueError('etcd library path/hash differs from the manifest')
    dist = metadata.distribution(distribution)
    site = Path(dist.locate_file('')).resolve()
    files, wrappers, records = etcd_members(dist)
    paths = {str(f): Path(dist.locate_file(f)).resolve() for f in [*wrappers, *records]}
    if any(not p.is_file() or not p.is_relative_to(site) for p in paths.values()):
        raise ValueError('Wrapper/RECORD is missing or outside the package installation')
    before = snapshot([distribution])[distribution]
    check_wrappers([library])
    changed = {}
    for f in wrappers:
        path = paths[str(f)]
        old_hash = sha(path)
        if old_hash != result['sha256']:
            shutil.copyfile(library, path)
            changed[str(path)] = {'before': old_hash, 'after': sha(path)}
    record = paths[str(records[0])]
    if changed:
        with record.open(newline='') as stream:
            rows = list(csv.reader(stream))
        wrapper_names = {str(f) for f in wrappers}
        if not wrapper_names.issubset({r[0] for r in rows}):
            raise ValueError('RECORD does not cover the installed wrappers')
        for row in rows:
            if row[0] in wrapper_names:
                path = paths[row[0]]
                encoded = base64.urlsafe_b64encode(bytes.fromhex(sha(path))).rstrip(b'=').decode()
                row[1:] = ['sha256=' + encoded, str(path.stat().st_size)]
        with record.open('w', newline='') as stream:
            csv.writer(stream).writerows(rows)
    after = snapshot([distribution])[distribution]
    allowed = set(paths.values())
    if before['version'] != after['version'] or before['files'].keys() != after['files'].keys():
        raise ValueError('Mooncake distribution identity/file list changed')
    if any(after['files'][p] != h for p, h in before['files'].items() if Path(p) not in allowed):
        raise ValueError('Mooncake files outside the etcd repair changed')
    native, wrapper_checks = check_wrappers(paths[str(f)] for f in wrappers)
    extensions = check_extension_files(dist)
    checks = {'action': 'etcd', 'version': dist.version, 'source_commit': result['source_commit'],
              'changed_files': changed, 'wrapper_sha256': result['sha256'],
              'other_mooncake_files': 'UNCHANGED',
              'validation_scope': 'device_independent',
              'wrapper_checks': wrapper_checks, 'extension_files': extensions,
              'imports': 'NOT_RUN', 'imports_reason': 'Preserved backend may require device runtime',
              'elf_files_checked': len(native), 'elf_scope': 'etcd_wrappers',
              'device_transfer_and_inference': 'NOT_RUN',
              'etcd_service_operations': 'NOT_RUN'}
    return {'status': 'applied' if changed else 'already_applied',
            'reason': '已替换 wrapper 并验收' if changed else 'wrapper 摘要一致', 'checks': checks}


def apply(root, cfg, result):
    installed = []
    for name in PACKAGES['mooncake']:
        try:
            installed.append(metadata.distribution(name))
        except metadata.PackageNotFoundError:
            pass
    if len(installed) != 1:
        raise ValueError('Repair requires exactly one Mooncake distribution')
    dist = installed[0]
    if str(public_version(dist.version)) not in VERSIONS:
        raise ValueError('Repair version mismatch: ' + dist.version)
    if result.get('kind') == 'etcd':
        return repair_etcd(root, dist.metadata['Name'], result)
    # A newly built wheel already contains this fix. Verify the selected source
    # and actual installed wrapper bytes, rather than trusting a version label.
    info = json.loads((root / 'BUILD_INFO.json').read_text())
    if any(info.get('source_files', {}).get(k) != v for k, v in SOURCE_FILES.items()):
        raise ValueError('Wheel source does not prove this repair; rebuild with the supported source')
    wheel = root / result['wheel']
    if wheel.parent != root / 'wheels' or sha(wheel) != result['sha256']:
        raise ValueError('Invalid wheel artifact for repair verification')
    if dist.version != result['version'] or dist.metadata['Name'] != result['distribution']:
        raise ValueError('Installed distribution differs from the fixed wheel')
    _, wrappers, _ = etcd_members(dist)
    with zipfile.ZipFile(wheel) as archive:
        for member in wrappers:
            expected = hashlib.sha256(archive.read(str(member))).hexdigest()
            if sha(Path(dist.locate_file(member))) != expected:
                raise ValueError('Installed wrapper differs from the fixed wheel: ' + str(member))
    native, probes = check_wrappers(dist.locate_file(f) for f in wrappers)
    return {'status': 'already_applied', 'reason': '已核验完整 wheel 包含此修复',
            'source_commit': result['source_commit'], 'wrapper_checks': probes,
            'elf_files_checked': len(native)}


def inspect(request):
    found = []
    for name in PACKAGES['mooncake']:
        try:
            found.append(metadata.distribution(name))
        except metadata.PackageNotFoundError:
            pass
    if len(found) != 1 or str(public_version(found[0].version)) not in VERSIONS:
        raise ValueError('Repair requires one supported Mooncake distribution')
    _, wrappers, _ = etcd_members(found[0], require_wrapper=False)
    present = bool(wrappers) and all(Path(found[0].locate_file(f)).is_file() for f in wrappers)
    return {'status': 'ready' if present else 'requires_upgrade',
            'reason': 'wrapper 文件存在' if present else '缺少修复所需的 wrapper；需要完整安装'}


def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['inspect', 'apply'])
    parser.add_argument('--request', default='-')
    parser.add_argument('--result', default='-')
    args = parser.parse_args()
    try:
        request = json.load(sys.stdin) if args.request == '-' else json.loads(Path(args.request).read_text())
        if request.get('schema_version') != 1 or request.get('platform') not in RULE['platforms']:
            raise ValueError('Unsupported request schema or platform')
        if args.action == 'inspect':
            result = inspect(request)
        else:
            root = Path(request['artifact']).resolve()
            import subprocess
            subprocess.run(['sha256sum', '-c', 'SHA256SUMS'], cwd=root, check=True, stdout=sys.stderr)
            artifact = json.loads((root / 'metadata/component-result.json').read_text())
            result = apply(root, request, artifact)
        result = {'schema_version': 1, **result}
    except Exception as error:
        result = {'schema_version': 1, 'status': 'failed', 'error': str(error)}
    encoded = json.dumps(result, ensure_ascii=False) + '\n'
    if args.result == '-':
        print(encoded, end='')
    else:
        Path(args.result).write_text(encoded)
    return 1 if result['status'] == 'failed' else 0


if __name__ == '__main__':
    sys.exit(main())
