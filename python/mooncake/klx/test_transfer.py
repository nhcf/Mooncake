import os

if "MC_CUSTOM_TOPO_JSON" not in os.environ:
    os.environ["MC_CUSTOM_TOPO_JSON"] = "nic_priority_matrix.json"
os.environ["CUDA_ENABLE_P2P_NO_UVA"] = "1"

import argparse
import asyncio
import hashlib
import socket
import time
from concurrent.futures import ThreadPoolExecutor

import torch
from aiohttp import ClientSession, web
from mooncake.engine import TransferEngine


def init_te(device: str, host: str) -> TransferEngine:
    """
    初始化并返回配置好设备的 TransferEngine 实例
    """
    if device.startswith("cuda"):
        torch.cuda.set_device(device)

    te = TransferEngine()

    P2PHANDSHAKE = "P2PHANDSHAKE"
    metadata_server = os.getenv("MC_METADATA_SERVER", P2PHANDSHAKE)
    if metadata_server == P2PHANDSHAKE:
        hostname = host
    else:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(("", 0))
        port = sock.getsockname()[1]
        hostname = f"{host}:{port}"

    assert te.initialize(hostname, metadata_server, "rdma", "") == 0, "Engine initialization failed"

    if metadata_server == P2PHANDSHAKE:
        port = te.get_rpc_port()
        hostname = f"{host}:{port}"

    return te, hostname


def compute_sha256(arr: torch.Tensor) -> str:
    """
    计算给定 Tensor 数据的 SHA256 哈希，返回 16 进制字符串
    """
    data_bytes = arr.cpu().numpy().tobytes()
    return hashlib.sha256(data_bytes).hexdigest()


async def run_sender(peer: str, buf_len: int, device: str, iters: int, parallel: int, batch: int, host: str) -> None:
    url = f"http://{peer}"

    te, _ = init_te(device, host)

    # 预分配并注册缓冲区
    arrs = [torch.empty(buf_len, dtype=torch.float16, device=device) for _ in range(parallel * batch)]
    ptrs = [a.data_ptr() for a in arrs]
    nbytes = arrs[0].nbytes
    ret = te.batch_register_memory(ptrs, [nbytes] * len(ptrs))
    assert ret == 0, "batch register memory failed"

    async with ClientSession() as session:
        # 握手，获取对端 RPC 端口与远端缓冲区地址
        resp = await session.post(f"{url}/start", json={"buffer_len": buf_len, "parallel": parallel, "batch": batch})
        info = await resp.json()
        if resp.status != 200:
            raise RuntimeError(f"/start failed {resp.status} {info}")
        dest = info['session_id']
        peer_addrs = [int(x, 16) for x in info["peer_bufs"]]
        if len(peer_addrs) < parallel * batch:
            raise RuntimeError("peer buffers not enough")

        executor = ThreadPoolExecutor(max_workers=3)

        async def xfer(i: int):
            loop = asyncio.get_running_loop()
            if batch == 1:
                ret = await loop.run_in_executor(executor, lambda: te.transfer_sync_write(dest, ptrs[i], peer_addrs[i], nbytes))
            else:
                bptrs = [ptrs[j] for j in range(i*batch, (i + 1)*batch)]
                bpeers = [peer_addrs[j] for j in range(i*batch, (i + 1)*batch)]
                bnbytes = [nbytes for _ in range(batch)]
                ret = await loop.run_in_executor(executor, lambda: te.batch_transfer_sync_write(dest, bptrs, bpeers, bnbytes))
            if ret != 0:
                raise RuntimeError(f"transfer failed batch size={batch} index={i} code={ret}")

        try:
            for r in range(iters):
                # 准备数据与哈希
                for a in arrs:
                    a.uniform_()
                sha_list = [compute_sha256(a) for a in arrs]

                # 并发传输 统计纯传输耗时
                t0 = time.perf_counter()
                await asyncio.gather(*[asyncio.create_task(xfer(i)) for i in range(parallel)])
                t1 = time.perf_counter()
                elapsed_ms = (t1 - t0) * 1000
                gbps = parallel * batch * nbytes / max(t1 - t0, 1e-9) / 1e9 * 8
                print(f"[Sender] 轮次 {r+1} 完成 用时 {elapsed_ms:.3f} ms 速率 {gbps:.3f} Gbps")

                # 轮次校验
                rresp = await session.post(f"{url}/complete", json={"round": r, "sha256": sha_list})
                if rresp.status != 200:
                    raise RuntimeError(f"/complete failed {rresp.status} {await rresp.text()}")
                await rresp.text()
        finally:
            executor.shutdown(wait=True)
            # 释放注册
            for p in ptrs:
                te.unregister_memory(p)

            # 结束会话
            sresp = await session.post(f"{url}/shutdown")
            if sresp.status != 200:
                raise RuntimeError(f"/shutdown failed {sresp.status} {await sresp.text()}")
            await sresp.text()


async def run_receiver(device: str, port: int, host: str) -> None:
    te, session_id = init_te(device, host)

    active = False
    arrs: list[torch.Tensor] = []
    ptrs: list[int] = []

    app = web.Application()

    async def handle_start(request: web.Request):
        nonlocal active, arrs, ptrs
        if active:
            return web.json_response({"error": "active session exists"}, status=409)
        data = await request.json()
        buf_len = int(data.get("buffer_len", 0))
        parallel = int(data.get("parallel", 1))
        batch = int(data.get("batch", 1))
        if buf_len <= 0 or parallel <= 0:
            return web.json_response({"error": "invalid buffer_len or parallel"}, status=400)
        arrs = [torch.zeros(buf_len, dtype=torch.float16, device=device) for _ in range(parallel * batch)]
        ptrs = [a.data_ptr() for a in arrs]
        nbytes = arrs[0].nbytes
        te.batch_register_memory(ptrs, [nbytes] * len(ptrs))
        active = True
        rpc_port = te.get_rpc_port()
        print(f"[Receiver] 启动 {batch=} {parallel=} {buf_len=} {rpc_port=}")
        return web.json_response({"session_id": session_id, "peer_bufs": [hex(p) for p in ptrs]})

    async def handle_complete(request: web.Request):
        nonlocal active, arrs
        if not active:
            return web.json_response({"error": "no active session"}, status=400)
        data = await request.json()
        sha_list = list(data.get("sha256", []))
        if len(sha_list) != len(arrs):
            return web.json_response({"error": "sha length mismatch"}, status=400)
        ok = True
        for i, a in enumerate(arrs):
            if compute_sha256(a) != sha_list[i]:
                ok = False
                print(f"[Receiver] 校验失败 {i=} {compute_sha256(a)} != {sha_list[i]}")
        if ok:
            print("[Receiver] 本轮校验通过")
            return web.json_response({"ok": True})
        else:
            return web.json_response({"error": "sha mismatch"}, status=400)

    async def handle_shutdown(request: web.Request):
        nonlocal active, arrs, ptrs
        if not active:
            return web.json_response({"ok": True, "message": "no active session"})
        for p in ptrs:
            te.unregister_memory(p)
        arrs, ptrs = [], []
        active = False
        print("[Receiver] 测试结束")
        return web.json_response({"ok": True})

    app.router.add_post('/start', handle_start)
    app.router.add_post('/complete', handle_complete)
    app.router.add_post('/shutdown', handle_shutdown)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, '0.0.0.0', port)
    await site.start()
    print(f"[Receiver] HTTP server listening on 0.0.0.0:{port}")

    try:
        while True:
            await asyncio.sleep(3600)
    finally:
        await runner.cleanup()


def main() -> None:
    cuda_device_order = os.environ.get('CUDA_DEVICE_ORDER')
    if cuda_device_order != "OAM_ID":
        print(f"WARNING: Environment variable CUDA_DEVICE_ORDER is {cuda_device_order}")

    parser = argparse.ArgumentParser(description='Kunlun P2P Transfer (sender/receiver)')
    parser.add_argument('--port', type=int, default=8081, help='Receiver service port')
    parser.add_argument('--peer', help='Receiver HTTP service host')
    parser.add_argument('--host', default=socket.gethostname(), help='Local host name or IP address')
    parser.add_argument('--buf-len', type=int, default=4096*576, help='Number of float16 elements to transfer')
    parser.add_argument('--device', type=str, default='cuda:1', help='Device to use (e.g. "cuda:0", "cpu")')
    parser.add_argument('--iter', type=int, default=2, help='Number of test round')
    parser.add_argument('--parallel', type=int, default=61, help='Number of parallel transferring buffers')
    parser.add_argument('--batch-size', type=int, default=1, help='Batch size of transferring buffers in each single parallel')
    args = parser.parse_args()

    if args.peer:
        print("[Sender] Sender mode")
        peer = f"{args.peer}:{args.port}"
        asyncio.run(run_sender(peer, args.buf_len, args.device, args.iter, args.parallel, args.batch_size, args.host))
    else:
        print("[Receiver] Receiver mode")
        asyncio.run(run_receiver(args.device, args.port, args.host))


if __name__ == '__main__':
    main()
