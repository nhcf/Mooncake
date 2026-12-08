#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright 2026 (C) Zhejiang Lab. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Run TCP Master HA regression inside a disposable isolated network namespace.

Inputs: --etcd executable and a NEW --output directory; current Python must load
Mooncake and its packaged master binary. Uses fixed loopback ports 2379/2380,
17788-17790 and 19003-19005; run in a container with --network none, never a host
or shared Pod network. Writes temporary etcd data/logs under output and stops
only child processes. Kills the elected test Master, then requires promotion and
three exact roundtrips from the original Client/Store. Does not test etcd quorum,
GPU/RDMA, file recovery or model inference. Nonzero exit means failure.
"""
import argparse, base64, json, os, pathlib, shutil, subprocess, sys, time, urllib.request, uuid
parser = argparse.ArgumentParser(description='Run TCP HA regression in an isolated disposable network namespace (fixed loopback ports).')
parser.add_argument('--etcd', required=True)
parser.add_argument('--output', required=True, type=pathlib.Path)
args = parser.parse_args()
etcd_binary = shutil.which(args.etcd)
if not etcd_binary:
    parser.error('etcd executable not found')
cluster_id = 'mooncake-ha-' + uuid.uuid4().hex
os.environ.update(MC_STORE_CLUSTER_ID=cluster_id, MC_RPC_CONNECT_TIMEOUT_MS='1000', MC_RPC_TIMEOUT_MS='2000', MC_STORE_MEMCPY='0', MOONCAKE_ENABLE_SSD_OFFLOAD='0')
from mooncake.store import MooncakeDistributedStore
import mooncake
out = args.output.resolve()
out.mkdir(parents=True, exist_ok=False)
out.chmod(493)
http = urllib.request.build_opener(urllib.request.ProxyHandler({}))
processes = []
files = []
clients = []

def start(name, args):
    f = open(out / (name + '.log'), 'w')
    files.append(f)
    p = subprocess.Popen(args, stdout=f, stderr=subprocess.STDOUT)
    processes.append(p)
    return p

def fetch(url, data=None):
    req = urllib.request.Request(url, data=None if data is None else json.dumps(data).encode(), headers={'Content-Type': 'application/json'})
    with http.open(req, timeout=2) as r:
        return json.load(r)

def leader():
    j = fetch('http://127.0.0.1:2379/v3/kv/range', {'key': base64.b64encode(('mooncake-store/' + cluster_id + '/master_view').encode()).decode()})
    return base64.b64decode(j['kvs'][0]['value']).decode()

def wait_for(fn, seconds):
    deadline = time.monotonic() + seconds
    err = None
    while time.monotonic() < deadline:
        try:
            result = fn()
            if result:
                return result
        except Exception as e:
            err = e
        time.sleep(0.2)
    raise TimeoutError(str(err))
try:
    print('RESULT_DIR', str(out), flush=True)
    etcd_process = start('etcd', [etcd_binary, '--name=ha-test', '--data-dir=' + str(out / 'etcd'), '--listen-client-urls=http://127.0.0.1:2379', '--advertise-client-urls=http://127.0.0.1:2379', '--listen-peer-urls=http://127.0.0.1:2380', '--initial-advertise-peer-urls=http://127.0.0.1:2380', '--initial-cluster=ha-test=http://127.0.0.1:2380'])

    def etcd_ready():
        if etcd_process.poll() is not None:
            raise RuntimeError('Test etcd exited; inspect its log')
        return fetch('http://127.0.0.1:2379/health').get('health') == 'true'
    wait_for(etcd_ready, 15)
    if etcd_process.poll() is not None:
        raise RuntimeError('Test etcd exited')
    master = str(pathlib.Path(mooncake.__file__).parent / 'mooncake_master')
    masters = {}
    for i in range(3):
        addr = f'127.0.0.1:{17788 + i}'
        masters[addr] = start('master-' + str(i), [master, '--enable_ha=true', '--ha_backend_type=etcd', '--ha_backend_connstring=127.0.0.1:2379', '--cluster_id=' + cluster_id, '--rpc_address=127.0.0.1', '--rpc_port=' + str(17788 + i), '--metrics_port=' + str(19003 + i), '--default_kv_lease_ttl=1000'])

    def serving():
        addr = leader()
        i = int(addr.split(':')[1]) - 17788
        return addr if fetch(f'http://127.0.0.1:{19003 + i}/health').get('service_ready') else None
    first = wait_for(serving, 40)
    print('INITIAL_LEADER', first, flush=True)
    store_code = "\nimport pathlib, signal, sys, time\nfrom mooncake.store import MooncakeDistributedStore\ns=MooncakeDistributedStore()\nassert s.setup('127.0.0.1','P2PHANDSHAKE',128*1024**2,8*1024**2,'tcp','','etcd://127.0.0.1:2379')==0\ndef stop(*args):\n    s.close()\n    sys.exit(0)\nsignal.signal(signal.SIGTERM,stop)\npathlib.Path(sys.argv[1]).touch()\nwhile True: time.sleep(1)\n"
    store_ready = out / 'store-ready'
    store_process = start('store', [sys.executable, '-c', store_code, str(store_ready)])
    wait_for(lambda : store_ready.exists(), 30)
    client = MooncakeDistributedStore()
    clients.append(client)
    assert client.setup('127.0.0.1', 'P2PHANDSHAKE', 0, 8 * 1024 ** 2, 'tcp', '', 'etcd://127.0.0.1:2379') == 0
    prefix = 'mooncake-ha-' + uuid.uuid4().hex + '-'

    def roundtrip(i):
        value = b'HA-' + os.urandom(4096)
        key = prefix + str(i)
        rc = client.put(key, value)
        if rc:
            print('PUT_RETRY', i, rc, flush=True)
            return False
        assert client.get(key) == value, 'CONTENT_MISMATCH'
        print('ROUNDTRIP_OK', i, flush=True)
        return True
    assert roundtrip(0)
    masters[first].kill()
    masters[first].wait(timeout=5)
    t = time.monotonic()
    print('KILLED_LEADER', first, flush=True)
    new = wait_for(lambda : a if (a := serving()) != first else None, 40)
    print('NEW_LEADER', new, 'seconds', round(time.monotonic() - t, 2), flush=True)
    successes = 0
    i = 1
    deadline = t + 100
    while time.monotonic() < deadline and successes < 3:
        if roundtrip(i):
            successes += 1
        i += 1
        time.sleep(0.5)
    assert successes == 3, 'same SDK failed to recover'
    assert store_process.poll() is None, 'original Store process exited'
    time.sleep(2)
    assert client.remove_by_regex('^' + prefix + '[0-9]+$') >= 0
    assert client.remove_by_regex('^' + prefix + '[0-9]+$') == 0
    print('PASS: etcd discovery, exact TCP readback, standby promotion, same-client recovery, cleanup', flush=True)
finally:
    try:
        for c in reversed(clients):
            c.close()
    finally:
        for p in reversed(processes):
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait(timeout=5)
        for f in files:
            f.close()
