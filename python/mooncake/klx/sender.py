import os
os.environ["MC_CUSTOM_TOPO_JSON"] = "nic_priority_matrix.json"
os.environ["CUDA_ENABLE_P2P_NO_UVA"] = "1"

import argparse
import socket
import torch
from mooncake.engine import TransferEngine

parser = argparse.ArgumentParser(description='Kunlun Sender')
parser.add_argument('session_id', help='Receiver session ID')
parser.add_argument('peer_buf_addr', help='Receiver buffer address in hex format (e.g. 0x1234abcd)')
parser.add_argument('--device', type=str, default="cuda:0",
                   help='Device to use (e.g. "cuda:0", "cpu")')
args = parser.parse_args()

SESSION_ID = args.session_id
PEER_ADDRESS = int(args.peer_buf_addr, 0)

HOST = socket.gethostname()
DEVICE = args.device
BUF_LEN = 256 * 1024
te = TransferEngine()
assert te.initialize(HOST, "P2PHANDSHAKE", "rdma", "") == 0

if DEVICE.startswith("cuda"):
    torch.cuda.set_device(DEVICE)
send_arr = torch.arange(BUF_LEN, dtype=torch.float32, device=DEVICE)
send_ptr = send_arr.data_ptr()
te.register_memory(send_ptr, send_arr.nbytes)

ret = te.transfer_sync_write(SESSION_ID, send_ptr, PEER_ADDRESS, send_arr.nbytes)
assert ret == 0, f"transfer_sync_write failed, code={ret}"
print("传输完成 ✔")

te.unregister_memory(send_ptr)
