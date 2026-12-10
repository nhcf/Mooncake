# Mooncake 客户端 Python：xsglang v0.5.10-v4-rc1

本分支 `v0.3.10.post2-xsglang0510-client` 归档 xsglang 推理镜像中的 Mooncake Python 文件。`client` 表示客户端集成用途；包内保留了部分服务入口和工具。完整原生源码及构建由对应的 `v*-nhinfer-fix` 分支维护。

## 来源

| 项目 | 内容 |
| --- | --- |
| 镜像 | `10.200.53.208/public/xsglang:v0.5.10-v4-rc1` |
| Mooncake 完整版本 | `0.3.10.post2+g026519874` |
| Python / wheel ABI | `3.10.14` / `cp310-cp310-manylinux_2_35_x86_64` |
| 采集日期 | 2026-12-10 |

镜像内原始目录：

```text
/root/miniconda/envs/python310_torch25_cuda/lib/python3.10/site-packages/mooncake/
```

镜像中的 `mooncake/klx/detect_nic.py` 对应本仓库的 `python/mooncake/klx/detect_nic.py`。镜像 digest、解释器路径和逐文件 SHA256 记录在 `manifest.json`。

## 目录

```text
python/mooncake/     # 原始 Python 文件，保持包内相对路径和字节内容
metadata/           # 原 dist-info 元数据：METADATA、WHEEL、RECORD 等
manifest.json       # 镜像身份、包版本、文件校验及二进制产物信息
comparison.json     # 源码对比基线与文件分类
comparisons/        # 官方 release 基线到镜像 Python 文件的差异
scripts/archive.py  # 重新提取与校验工具
```

## 对比与使用

对比基线为 `nhcf/Mooncake` 的 `v0.3.10.post2` 分支，该分支同步自官方 release `v0.3.10.post2`。本轮已核对分支与官方 tag 的 commit 相同，固定为 `e1d6d6f6f49fbbd77b7ee6e5d0c77349f341b3e3`。

比较该基线与镜像中的 Python 文件：13 个共有文件逐字节一致，镜像额外包含 6 个文件：`async_store.py`、`klx/detect_nic.py`、`klx/sender.py`、`klx/test_store.py`、`klx/test_transfer.py`、`klx/test_transfer_pull_mode.py`。详细分类保存在 `comparison.json`。

厂商元数据还记录了源码 commit `02651987420d1bba331226764f568769dd836853`，本地源码对象库尚未解析到该对象。

Python 文件一致性只覆盖封装层。`TransferEngine` 和 Store 核心接口分别由 `engine.so`、`store.so` 提供；这些二进制和设备运行库仍需由匹配的环境提供。此分支用于代码归档及补丁审阅，不能单独重建完整 wheel。

完整安装目录另存为 `xsglang-v0.5.10-v4-rc1.tar.gz`，其 SHA256 和内容范围记录在 `manifest.json`。Git 保留 Python 和元数据；`.so` 不放入 Git。原安装过程记录的 wheel 文件在镜像对应路径下已不存在。

本快照 63 个文件已通过镜像到压缩包的 SHA256 校验；目录简化后再次校验 Python 与元数据未变。设备传输、PD 和 HA 验证尚未执行。

重新提取可运行 `python3 scripts/archive.py --help` 查看参数。`--output` 必须指向新的快照目录，输出同样采用 `python/mooncake/` 层级；`--artifacts` 指定数据盘上的二进制压缩包目录。运行需要本地 Docker 镜像及用于比较的 Git commit 对象。对比参数使用 `--ref e1d6d6f6f49fbbd77b7ee6e5d0c77349f341b3e3`，固定到本次官方 release 基线。
