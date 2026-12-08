#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright 2026 (C) Zhejiang Lab. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Probe a built Go wrapper with an isolated local etcd and 60s idle interval.

Inputs: --library is the exact .so under test; --etcd is a local etcd executable;
--output is a new directory for logs and identities. Uses loopback ephemeral
ports and a temporary etcd data directory; stops only its own child process.
PASS requires two missing-key reads and no too_many_pings/ENHANCE_YOUR_CALM in
either process log. This checks idle connections, not HA or GPU/RDMA transfers.
"""
import argparse
import ctypes as C
import hashlib
import json
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request


def probe(library, endpoint):
    lib = C.CDLL(library)
    err, value, size, rev = C.c_char_p(), C.c_char_p(), C.c_int(), C.c_int64()
    lib.NewStoreEtcdClient.argtypes = [C.c_char_p, C.POINTER(C.c_char_p)]
    lib.NewStoreEtcdClient.restype = C.c_int
    lib.EtcdStoreGetWrapper.argtypes = [C.c_char_p, C.c_int, C.POINTER(C.c_char_p), C.POINTER(C.c_int), C.POINTER(C.c_int64), C.POINTER(C.c_char_p)]
    lib.EtcdStoreGetWrapper.restype = C.c_int
    rc = lib.NewStoreEtcdClient(endpoint.encode(), C.byref(err))
    if rc != 0:
        raise RuntimeError((rc, err.value))
    for i in range(2):
        rc = lib.EtcdStoreGetWrapper(b'probe', 5, C.byref(value), C.byref(size), C.byref(rev), C.byref(err))
        if rc != -2:
            raise RuntimeError((rc, err.value))
        print('GET_OK missing-key', flush=True)
        if i == 0:
            time.sleep(60)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--library', required=True, type=Path)
    p.add_argument('--etcd', default='etcd')
    p.add_argument('--output', required=True, type=Path)
    args = p.parse_args()
    library = args.library.resolve(strict=True)
    executable = shutil.which(args.etcd)
    if not executable:
        p.error('etcd executable not found')
    args.output.mkdir(parents=True, exist_ok=False)
    identity = {'library': str(library), 'library_sha256': hashlib.sha256(library.read_bytes()).hexdigest(),
                'etcd_sha256': hashlib.sha256(Path(executable).read_bytes()).hexdigest(),
                'etcd_version': subprocess.check_output([executable, '--version'], text=True)}
    (args.output / 'inputs.json').write_text(json.dumps(identity, indent=2) + '\n')
    # Reserve distinct ports until immediately before etcd starts. A bind race
    # fails readiness rather than connecting to a production/default endpoint.
    with socket.socket() as a, socket.socket() as b:
        a.bind(('127.0.0.1', 0)); b.bind(('127.0.0.1', 0))
        client = f'http://127.0.0.1:{a.getsockname()[1]}'
        peer = f'http://127.0.0.1:{b.getsockname()[1]}'
    with tempfile.TemporaryDirectory() as data, (args.output / 'etcd.log').open('w') as log:
        server = subprocess.Popen([executable, '--data-dir=' + data, '--listen-client-urls=' + client,
            '--advertise-client-urls=' + client, '--listen-peer-urls=' + peer,
            '--initial-advertise-peer-urls=' + peer, '--initial-cluster=default=' + peer], stdout=log, stderr=log)
        try:
            for _ in range(100):
                if server.poll() is not None:
                    raise RuntimeError('etcd exited; inspect etcd.log')
                try:
                    with urllib.request.urlopen(client + '/health', timeout=1) as response:
                        if json.load(response).get('health') in (True, 'true'):
                            break
                except (OSError, ValueError):
                    pass
                time.sleep(.1)
            else:
                raise RuntimeError('etcd readiness timeout')
            with (args.output / 'client.log').open('w') as out:
                subprocess.run([sys.executable, str(Path(__file__).resolve()), '_probe', str(library), client.removeprefix('http://')], stdout=out, stderr=out, check=True, timeout=90)
        finally:
            server.terminate()
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill(); server.wait()
    logs = '\n'.join((args.output / n).read_text() for n in ('etcd.log', 'client.log'))
    if logs.count('GET_OK missing-key') != 2 or any(s in logs.lower() for s in ('too_many_pings', 'enhance_your_calm')):
        raise RuntimeError('Idle connection check failed; inspect logs')
    print('PASS: two reads separated by 60s, no keepalive rejection')


if __name__ == '__main__':
    if len(sys.argv) == 4 and sys.argv[1] == '_probe':
        probe(sys.argv[2], sys.argv[3])
    else:
        main()
