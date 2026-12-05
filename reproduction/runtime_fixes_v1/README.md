# A-3 运行时小修（基于 C0）

2026-12-05。[路线计划](../../research/免训练提分路线.md) A-3 的两处正确性修正，叠加在校验值固定的 [C0 overlay](../clean_ranking_v1/) 上，只改 C0 的 `agent.py`。改动见 [A3.patch](A3.patch)，校验值见 [manifest.json](manifest.json)。

| 改动 | C0 行为 | 修正后 | 依据 |
|---|---|---|---|
| 反馈 metric | 只接受 float；整数被当作缺失，节点判为 buggy | 有限的 int 或 float 一律保留为 float；bool、字符串、NaN / inf 视为缺失 | 本项目 Cactus 12 小时运行中，两份训练完成的提交因 `metric: 1` 被判 buggy |
| 提示中的可用核数 | 可见核数 // 6 | min(可见核数 // 6, 可用核数)，至少 1；可用核数取 CPU 亲和掩码，再按 cgroup v2 `cpu.max` 或 v1 `cpu.cfs_quota_us / cpu.cfs_period_us` 封顶 | 128 核主机、15 核配额的容器原来被告知可用 21 核；无配额时与 C0 相同 |

两项作为正确性修正单独归因，不属于方法改动。

## 构建、测试、安装

```sh
python3 -B reproduction/runtime_fixes_v1/build.py
python3 -B reproduction/runtime_fixes_v1/test_runtime_fixes.py
python3 -B reproduction/runtime_fixes_v1/install.py <已装 C0 的独立作者检出>
```

- `build.py` 先按 C0 的 manifest 核对 C0 `agent.py` 的 SHA-256，三处替换各须恰好匹配一次，编译通过后写出 `overlay/agent.py`、`A3.patch` 与 `manifest.json`。
- `test_runtime_fixes.py` 共 18 项，离线运行，不导入 aide、不用 GPU 与网络：
  - 构建可复现；C0 中只改动预期的 5 行，另加两个辅助函数；
  - metric 的保留与缺失情形；
  - cgroup v2 / v1 配额、无配额、文件损坏，以及模拟的 128 核主机；
  - 安装只接受精确的 C0、只装一次、拒绝冻结源码目录。
- 测试能发现四种故意改坏的情形：忽略配额、跳过 v1、接受 bool、接受 NaN。
- `install.py` 只装到已有 C0（`C0_MANIFEST.json` 存在且 `agent.py` 与 C0 一致）的独立检出，写入 `RUNTIME_FIXES_MANIFEST.json`，不触碰冻结的作者源码。

## 范围

只做了离线单元测试，尚未在在线运行中使用。Linux 下的亲和掩码路径由模拟主机覆盖，实际容器中的数值待首次在线运行时从日志核对。
