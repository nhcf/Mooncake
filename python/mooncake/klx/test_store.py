#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import argparse
import json
import logging
import os
import sys
import time
import traceback
from dataclasses import dataclass
from typing import Optional

import numpy as np
import torch
from mooncake.store import MooncakeDistributedStore, ReplicateConfig


def init_logger(name, level):
    handler = colorlog.StreamHandler()
    handler.setFormatter(
        colorlog.ColoredFormatter('%(log_color)s%(levelname)s:%(name)s:%(message)s')
    )
    logger = colorlog.getLogger(name)
    logger.addHandler(handler)
    logger.setLevel(level)
    return logger


try:
    import colorlog
    logger = init_logger('mooncake-store-main-test', logging.INFO)
except ImportError:
    logger = logging.getLogger(__name__)

# test data
TEST_DATA_SMALL = b"small_test_data"
TEST_DATA_LARGE = (
    b"large_test_data_"
    + b"x" * 100 * 1024 * 212
    + b"y" * 100 * 1024 * 410
    + b"z" * 100 * 1024 * 402
)  # 100 MiB
TEST_PARTS = [b"part_x", b"part_y", b"part_z"]
EXPECTED_PARTS_VALUE = b"".join(TEST_PARTS)


@dataclass
class MooncakeStoreConfig:
    local_hostname: str
    metadata_server: str
    global_segment_size: int
    local_buffer_size: int
    protocol: str
    device_name: str
    master_server_address: str
    transfer_timeout: int

    @staticmethod
    def from_file(file_path: str) -> "MooncakeStoreConfig":
        """Load the config from a JSON file."""
        with open(file_path) as fin:
            config = json.load(fin)
        return MooncakeStoreConfig(
            local_hostname=config.get("local_hostname"),
            metadata_server=config.get("metadata_server"),
            global_segment_size=config.get("global_segment_size", 3355443200),
            local_buffer_size=config.get("local_buffer_size", 1073741824),
            protocol=config.get("protocol", "tcp"),
            device_name=config.get("device_name", ""),
            master_server_address=config.get("master_server_address"),
            transfer_timeout=config.get("transfer_timeout", 1),
        )

    @staticmethod
    def load_from_env() -> "MooncakeStoreConfig":
        """Load config from a file specified in the environment variable."""
        config_file_path = os.getenv("MOONCAKE_CONFIG_PATH")
        if config_file_path is not None:
            return MooncakeStoreConfig.from_file(config_file_path)
        logger.warning("The environment variable 'MOONCAKE_CONFIG_PATH' is not set.")
        return MooncakeStoreConfig(
            local_hostname=os.getenv("LOCAL_HOSTNAME", "localhost"),
            metadata_server=os.getenv("MC_METADATA_SERVER"),
            global_segment_size=3355443200,
            local_buffer_size=1073741824,
            protocol=os.getenv("PROTOCOL", "tcp"),
            device_name=os.getenv("DEVICE_NAME", ""),
            master_server_address=os.getenv("MASTER_SERVER"),
            transfer_timeout=1,
        )


class MooncakeDistributedStoreTest:

    def __init__(self, role: str):
        self.role = role
        self.store: Optional[MooncakeDistributedStore] = None
        self.config: Optional[MooncakeStoreConfig] = None
        self.test_keys = []
        self.buffer_handles = {}

    def _allocate_buffer(self, size: int, init_bytes: Optional[bytes] = None):
        try:
            if init_bytes is not None:
                arr = np.frombuffer(init_bytes, dtype=np.uint8).copy()
                tensor = torch.from_numpy(arr).to('cuda', non_blocking=True)
            else:
                tensor = torch.empty(size, dtype=torch.uint8, device='cuda')
            ptr = tensor.data_ptr()
            return ptr, size, tensor
        except Exception as e:
            raise RuntimeError(f"[{self.role}] Allocate GPU buffer failed ({e})") from e

    def _read_buffer_bytes(self, handle, size: int) -> bytes:
        assert isinstance(handle, torch.Tensor), f"[{self.role}] handle must be a torch tensor"
        return handle.detach().cpu().numpy().tobytes()[:size]

    def setup_store(self):
        try:
            self.store = MooncakeDistributedStore()
            self.config = MooncakeStoreConfig.load_from_env()

            ret = self.store.setup(
                self.config.local_hostname,
                self.config.metadata_server,
                self.config.global_segment_size,
                self.config.local_buffer_size,
                self.config.protocol,
                self.config.device_name,
                self.config.master_server_address,
            )

            assert ret == 0, f"store.setup failed: ret={ret}"
            logger.info(f"[{self.role}] Store setup completed successfully")
            
        except Exception as e:
            logger.error(f"[{self.role}] Setup failed: {e}")
            logger.error(traceback.format_exc())
            raise
    def test_get_hostname(self):
        try:
            hostname = self.store.get_hostname()
            logger.info(f"[{self.role}] get_hostname returned: {hostname}")

            assert hostname and ':' in hostname, f"Invalid hostname format: {hostname}"
            
        except Exception as e:
            logger.error(f"[{self.role}] get_hostname test failed: {e}")
            raise
    def test_buffer_register(self):
        try:
            buffer_size = 1024 * 1024  # 1MB
            buffer_ptr, buffer_size, handle = self._allocate_buffer(buffer_size)

            ret = self.store.register_buffer(buffer_ptr, buffer_size)
            assert ret == 0, f"register_buffer failed: ret={ret}"

            logger.info(f"[{self.role}] Buffer registered successfully")
            self.buffer_handles[buffer_ptr] = handle  # keep reference for memory

            ret = self.store.unregister_buffer(buffer_ptr)
            assert ret == 0, f"unregister_buffer failed: ret={ret}"

            logger.info(f"[{self.role}] Buffer unregistered successfully")
            del self.buffer_handles[buffer_ptr]
            
        except Exception as e:
            logger.error(f"[{self.role}] Buffer registration test failed: {e}")
            raise

    def test_basic_operations(self, key_prefix: str):
        try:
            test_key = f"{key_prefix}_basic_test"
            self.test_keys.append(test_key)

            exists = self.store.is_exist(test_key)
            if exists != 0:
                logger.warning(f"[{self.role}] Key {test_key} unexpectedly exists: {exists}")
            else:
                logger.info(f"[{self.role}] is_exist correctly returned 0 for non-existent key")
            
        except Exception as e:
            logger.error(f"[{self.role}] Basic operations test failed: {e}")
            raise
    def run_producer_tests(self, key_prefix: str):
        try:
            # Test 1: put_parts
            parts_key = f"{key_prefix}_parts"
            self.test_keys.append(parts_key)

            ret = self.store.put_parts(parts_key, *TEST_PARTS)
            assert ret == 0, f"put_parts failed: ret={ret}"

            self._wait_for_key_exist(parts_key, should_exist=True)

            # Test 2: put_from
            from_key = f"{key_prefix}_from"
            self.test_keys.append(from_key)

            # allocate the buffer
            test_data = TEST_DATA_LARGE
            buffer_size = len(test_data)
            buffer_ptr, buffer_size, handle = self._allocate_buffer(
                buffer_size, init_bytes=test_data
            )

            # register the buffer
            ret = self.store.register_buffer(buffer_ptr, buffer_size)
            assert ret == 0, f"Failed to register buffer for put_from: ret={ret}"

            try:
                replica_config = ReplicateConfig()
                replica_config.replica_num = 1
                replica_config.preferred_segment = self.store.get_hostname()

                ret = self.store.put_from(from_key, buffer_ptr, buffer_size, replica_config)
                assert ret == 0, f"put_from failed: ret={ret}"

                self._wait_for_key_exist(from_key, should_exist=True)

            finally:
                self.store.unregister_buffer(buffer_ptr)
                # release tensor
                handle = None

            logger.info(f"[{self.role}] Producer tests completed successfully")
            
        except Exception as e:
            logger.error(f"[{self.role}] Producer tests failed: {e}")
            logger.error(traceback.format_exc())
            raise
    def run_consumer_tests(self, key_prefix: str, timeout_sec: int = 60):
        try:
            parts_key = f"{key_prefix}_parts"
            from_key = f"{key_prefix}_from"

            # wait key exists
            self._wait_for_key_exist(parts_key, should_exist=True, timeout=timeout_sec)
            self._wait_for_key_exist(from_key, should_exist=True, timeout=timeout_sec)

            # Test 1: batch_get_buffer
            keys = [parts_key, from_key]

            buffers = self.store.batch_get_buffer(keys)
            assert buffers and len(buffers) == 2, "batch_get_buffer failed or returned wrong count"

            # verify data
            parts_data = bytes(buffers[0]) if buffers[0] else None
            from_data = bytes(buffers[1]) if buffers[1] else None

            assert parts_data == EXPECTED_PARTS_VALUE, "Parts data mismatch"
            assert from_data == TEST_DATA_LARGE, "From data mismatch"
            
            logger.info(f"[{self.role}] batch_get_buffer verification successful")
            # Test 2: batch_get_into (zero-copy)
            # allocate the buffer
            buffer1_size = len(EXPECTED_PARTS_VALUE)
            buffer2_size = len(TEST_DATA_LARGE)

            buffer1_ptr, buffer1_size, handle1 = self._allocate_buffer(buffer1_size)
            buffer2_ptr, buffer2_size, handle2 = self._allocate_buffer(buffer2_size)

            # register the buffer
            self.store.register_buffer(buffer1_ptr, buffer1_size)
            self.store.register_buffer(buffer2_ptr, buffer2_size)

            try:
                # run batch_get_into
                buffer_ptrs = [buffer1_ptr, buffer2_ptr]
                sizes = [buffer1_size, buffer2_size]

                results = self.store.batch_get_into(keys, buffer_ptrs, sizes)
                assert isinstance(results, (list, tuple)) and len(results) == len(keys), \
                    f"batch_get_into returned invalid results: {results}"
                
                # verify that the number of bytes read for each object is positive and matches the expected size
                expected_sizes = sizes
                for i, (res, exp) in enumerate(zip(results, expected_sizes)):
                    assert res > 0, f"batch_get_into failed for index={i}, ret={res}"
                    assert res == exp, f"batch_get_into size mismatch at index={i}, expected={exp}, got={res}"

                # verify data
                retrieved_parts = self._read_buffer_bytes(handle1, buffer1_size)
                retrieved_from = self._read_buffer_bytes(handle2, buffer2_size)

                assert retrieved_parts == EXPECTED_PARTS_VALUE, "batch_get_into parts data mismatch"
                assert retrieved_from == TEST_DATA_LARGE, "batch_get_into from data mismatch"

                logger.info(f"[{self.role}] batch_get_into verification successful")

            finally:
                self.store.unregister_buffer(buffer1_ptr)
                self.store.unregister_buffer(buffer2_ptr)
                # release tensor
                handle1 = None
                handle2 = None

            logger.info(f"[{self.role}] Consumer tests completed successfully")
            
        except Exception as e:
            logger.error(f"[{self.role}] Consumer tests failed: {e}")
            logger.error(traceback.format_exc())
            raise
    def test_close(self):
        try:
            self.store.close()
            logger.info(f"[{self.role}] Store closed successfully")
            
        except Exception as e:
            logger.error(f"[{self.role}] Close failed: {e}")
            raise
    def _wait_for_key_exist(self, key: str, should_exist: bool, timeout: int = 30):
        deadline = time.time() + timeout
        expected_value = 1 if should_exist else 0

        while time.time() < deadline:
            try:
                exists = self.store.is_exist(key)
                if exists == expected_value:
                    logger.info(f"[{self.role}] Key {key} existence check passed: {exists}")
                    return
                elif exists == -1:
                    logger.warning(f"[{self.role}] is_exist returned error for {key}")
                else:
                    logger.warning(f"[{self.role}] Key {key} existence: {exists}, waiting...")
            except Exception as e:
                logger.warning(f"[{self.role}] is_exist error for {key}: {e}")

            time.sleep(1.0)

        raise TimeoutError(f"Timeout waiting for key {key} existence: {expected_value}")
    def run_full_test(self, key_prefix: str, interactive: bool = False):
        try:
            # 1. setup store
            self.setup_store()

            # 2. test basic operations
            self.test_get_hostname()
            self.test_buffer_register()
            self.test_basic_operations(key_prefix)

            # 3. produce / consume
            if self.role == "producer":
                self.run_producer_tests(key_prefix)
            else:
                self.run_consumer_tests(key_prefix)

            logger.info(f"[{self.role}] All tests completed successfully!")
            if interactive:
                input("Press any key to exit...")
            
        except Exception as e:
            logger.error(f"[{self.role}] Test failed: {e}")
            logger.error(traceback.format_exc())
            raise
        finally:
            # 4. close store
            try:
                if self.store:
                    self.test_close()
            except Exception as e:
                logger.error(f"[{self.role}] Cleanup error (ignored): {e}")

def main():
    parser = argparse.ArgumentParser(
        description="Comprehensive two-node E2E test for MooncakeDistributedStore covering all 11 interfaces."
    )
    parser.add_argument(
        "--role",
        choices=["producer", "consumer"],
        required=True,
        help="Run as producer or consumer.",
    )
    parser.add_argument(
        "--key-prefix", type=str, default="vllm_api_test", help="The key prefix to use for test."
    )
    parser.add_argument(
        "--timeout", type=int, default=60, help="Timeout in seconds for waiting operations."
    )
    parser.add_argument("--no-interactive", action="store_true", help="Disables interactive mode.")
    args = parser.parse_args()

    test = MooncakeDistributedStoreTest(args.role)

    try:
        test.run_full_test(args.key_prefix, interactive=not args.no_interactive)
        logger.info(f"[{args.role}] Test completed successfully!")
        sys.exit(0)
    except Exception as e:
        logger.error(f"[{args.role}] Test failed!")
        sys.exit(1)


if __name__ == "__main__":
    main()
