# 客户端修复协议 v1

本目录交付 Mooncake 客户端的修复规则、脚本和构建配方。调用方锁定源码 commit 后读取 `manifest.json`，按目标平台和升包后的公开版本执行匹配条目，归档逐项结果。规则新增与修订在本仓完成；固定 commit 的调用方主动更新基线。

当前 `etcd-keepalive` 匹配 `0.3.12.post1`、`xsglang` 和 `maca`，编译已修复的 Go wrapper，替换包内对应动态库并更新 RECORD，保持发行包名、版本和其他文件。验收覆盖 ELF 依赖、31 个 C 导出接口、4 个空地址调用及文件一致性。设备初始化、传输、etcd 服务读写和 HA 切换不在该验收范围。

## 职责

| 本仓负责 | 调用方负责 |
| --- | --- |
| 修复源码、适用规则、依赖、编译、应用与幂等验收 | 选择仓库/ref/commit、版本与平台政策、目标镜像和 Python |
| 声明构建环境需求及结果格式 | 提供兼容 builder、可选 SDK、缓存、镜像装配和输出标签 |
| 提供修复内的具体失败原因与检查证据 | 检查引擎受保护文件与依赖冲突，汇总状态和归档来源 |

Store/Master 服务镜像及完整 wheel 的现有构建接口继续独立使用。原位修复目录是客户端交付接口；新增平台或协议字段语义须同步核验调用方支持。

## 清单

`schema_version` 固定为 `1`，`fixes` 是按执行顺序排列的数组。

| 字段 | 要求 |
| --- | --- |
| `id` | 唯一小写字母、数字和短横线，首字符为字母；与入口文件名 stem 相同 |
| `versions` | 非空的精确 PEP 440 公开版本列表；匹配忽略已安装包的 `+local` 后缀 |
| `platforms` | 非空列表，当前支持 `xsglang`、`maca` |
| `entry` | 目录内的 `<id>.py` 相对路径；入口负责 `inspect` 和 `apply` |
| `build` | 可省略或为 null，表示无需编译产物；否则包含以下三个字段 |
| `build.dockerfile` | 本目录内 Dockerfile 的相对路径 |
| `build.target` | BuildKit 导出阶段名 |
| `build.profile` | `portable`：独立 CPU 工具环境；`maca`：目标 Python ABI 与匹配 MACA SDK |
| `wheel_source_files` | 可选的“源码相对路径 → SHA256”映射，表示完整 wheel 所需的修复源码证据 |

文件路径必须留在本目录内，目录内使用普通文件。调用方校验全部文件、拒绝符号链接，冻结目录内容并记录摘要。清单缺失、重复 ID、未知协议或无效响应均应失败。脚本是可信源码的一部分，只在构建容器或目标镜像容器执行。

## 入口请求与响应

目标环境需提供 Python 3.10+。调用形式：

```bash
python3 -B <id>.py inspect --request request.json --result result.json
python3 -B <id>.py apply --request request.json --result result.json
```

省略 `--request` 或 `--result` 时使用 stdin/stdout。stdout 仅输出 JSON，过程诊断写 stderr；错误退出码非零，错误响应包含 `status=failed`、`error`。文件形式也必须写结果文件。

请求示例：

```json
{
  "schema_version": 1,
  "platform": "xsglang",
  "version": "0.3.12.post1+vendor",
  "artifact": "/tmp/release",
  "catalog": {"repository": "<URL>", "ref": "<ref>", "commit": "<SHA>", "sha256": "<目录摘要>"}
}
```

`inspect` 在只读、断网的目标容器中执行，可省略 artifact；脚本读取实际包状态并返回 `ready` 或 `requires_upgrade` 与 reason。后者表示当前包缺少应用前提，完整升包是否允许由调用方决定。脚本应自行发现目标包路径，避免依赖调用方私有目录。

`apply` 接收只读 artifact 目录；无编译产物时为 null。入口核验安装版本、产物及必要依赖，应用修复后完成验收，返回 `applied` 或 `already_applied`、reason 和具体检查证据。重复调用应幂等；执行失败时调用方丢弃候选镜像，保留原输出标签。

```json
{"schema_version": 1, "status": "already_applied", "reason": "wrapper 摘要一致", "checks": {}}
```

调用方按序运行匹配项；无匹配项记录 `not_applicable`。后续修复以之前修复后的文件为输入，各入口负责其自身的安装前提和冲突检查。入口应在修改前检查全部必需条件。

## 编译输入与产物

修复 Dockerfile 的默认上下文是本目录，命名上下文 `source` 是锁定 commit 的完整干净源码（包含 Git 元数据）。调用方提供 `BUILDER_IMAGE`、`BUILDER_ID`、`BUILD_PYTHON_BIN`、`BUILD_JOBS`，以及可选 `APT_CACHE_ID`、`APT_HTTPS_HOSTS`、`GO_DOWNLOAD_BASE`、`PREPARED_TOOLS`。builder 架构与目标一致，glibc 不高于目标；MACA profile 还匹配 Python ABI 和 SDK。

`PREPARED_TOOLS=1` 仅声明基础工具已有 ca-certificates、curl、git、Python、gcc、libc6-dev、binutils。修复新增的其他依赖由本仓 Dockerfile 安装，不能因该标记而跳过。显式 builder 未声明准备完成时，本配方补齐基础工具。依赖安装发生在 builder 中；目标运行依赖由入口核验，需要修改时由具体修复明确实现并验收。

导出 target 交付：

```text
<artifact>/
├── 修复载荷
├── SHA256SUMS
└── metadata/
    └── component-result.json
```

`component-result.json` 至少包含 `source_commit`、`builder_image`、`architecture`；修复专用字段由入口消费。`SHA256SUMS` 覆盖载荷和 metadata，调用方核验后写入 `BUILD_INFO.json`，记录源码、builder、规则和目录摘要。当前 etcd 载荷为 `libetcd_wrapper.so`、头文件、Go 构建信息和符号表。

若完整 wheel 的 `BUILD_INFO.json.source_files` 满足 `wheel_source_files`，调用方可直接传 wheel 产物给 apply。入口仍需核验实际安装字节与 wheel 内容一致，不能只凭版本号宣称已修复。

## 扩展流程

1. 在本目录增加 `<id>.py`，实现请求、响应、幂等应用和明确的失败原因。
2. 在清单中登记适用版本、平台和顺序；有编译产物时增加配方与依赖，无产物时省略 build。
3. 对匹配、不匹配、重复应用和失败保留原镜像进行验收，提交源码和清单。
4. 调用方重新解析分支 commit 后读取新条目；使用固定 commit 的调用方更新该值。

协议 v1 内新增修复不需要调用方复制脚本或增加 ID 分支。协议不支持的新环境或执行方式应升级协议及调用方后再发布。
