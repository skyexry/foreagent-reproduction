# 作者 15 次运行的终选融合回放 · 事前方案

2026-12-05 登记，早于下载任何预测与标签、早于任何评分。实验 ID `final-ensemble-author-runs-v1`。选择与融合规则沿用[两任务先导](../final-top3-ensemble-v1/protocol.md)，对象换成作者公开的 15 次 ForeAgent 运行；主指标与推进规则取自[免训练提分路线](../../research/免训练提分路线.md)第三节 C1。

## 问题

搜索树保持不变，只把最终提交从“验证分最好的一份”换成“验证分前三份的等权平均”，私榜成绩是否提高？

## 登记前已看到的信息

- 15 份作者 journal（本地 `data/historical/source_records/`，按 `experiments/historical-v1/source_manifest.json` 校验）中各节点的验证分、方向与有效标记。
- HuggingFace `zjunlp/PredictBeforeExecute` 固定版本 `6b322cb88bdbcb2b2d3897ec7d0ded94a5bb2d06` 的文件清单（路径、大小、git oid）。未读取任何预测、评分输出或标签内容。
- 每次运行验证前 5 名有效节点都能在清单中找到逐节点预测，并可用目录名与代码 blob 绑定到 journal 节点。14 次运行的原提交与验证第一名的逐节点预测 oid 相同。Stanford `01abb886` 例外：原提交来自 f35059cb（验证 0.1645），验证第一名 95a7c811（0.1583）未被原版写入最终提交；`EXPERIMENTS.md` 已记录这两份的测试分（0.256153 与 0.257680）。
- 各运行有效节点数：Cactus 8 / 8 / 4，Histopathology 2 / 3 / 3，Stanford 23 / 15 / 17，Statoil 21 / 28 / 20，Ventilator 3 / 9 / 9。Ventilator `13fffa7f` 的三个有效节点验证 MAE 为 0.253、0.319、2.535。
- 原提交的作者成绩公开；先导两次运行的结果已知（原生分 2/2 改善，Beat Ratio 持平）。

## 臂

- **A · 原提交**：各运行顶层 `submission/submission.csv`，即作者实际评分的文件。
- **B · 前三等权（主）**：节点须被原 agent 判定有效（`is_buggy` 为 false）、未跳过、实际执行、验证分有限；按 journal 记录的方向排序，并列按 journal 顺序。先剔除格式不合格的逐节点预测（缺文件、ID 集合或列集合与 A 不同、含非有限值、Statoil 概率超出 [0, 1]），再取前 min(3, 合格数) 份，按 ID 与列名对齐后逐元素等权平均。格式检查不使用标签。
- **次要臂（事前声明，只报告，不择优）**：k = 1（验证第一名单独提交，用于把 A → B 拆成“修正终选”与“融合”两段）、k = 2、k = 5；Ventilator 另报前三逐元素中位数；Cactus 与 Histopathology 另报前三名次平均（每份预测先转为平均名次再等权平均）。合格节点不足 k 时取全部合格节点。

## 评分

- 冻结版官方 grader（`phase1-reproduction/code/author/mle-bench`），记录运行环境版本。
- 私榜标签按作者 ZIP 字节区间读取。四个任务核对 [既有 SHA-256](../paired-prediction-audit/label_members.json)；Histopathology 读取成员 `data/histopathologic-cancer-detection/prepared/private/answers.csv`（本地头偏移 6,472,554,858，压缩 1,108,101 字节），核对 ZIP CRC32 `396f545d` 与 MLE-bench `checksums.yaml` 的 MD5 `949d1acc553f3a04b89262f6e24e9fc7`。
- 每个分数用独立公式复算（AUC 用名次公式，MCRMSE、MAE、log loss 直接计算），与 grader 相差不超过 1e-9。若作者 `submission/eval_output.json` 含分数，与 A 的复算核对。
- Beat Ratio：分数保留五位小数，在固定 Kaggle 榜单（SHA-256 与仓库内 LFS 指针一致）上严格超过的队伍数除以队伍总数。

## 主指标与推进

- **主指标**：五任务等权的 Beat Ratio 差（B − A），任务内先对 3 次运行取平均。
- **推进条件**：主指标 > 0，且没有任务在 3 次运行中有 2 次及以上原生分变差（未取整分数，按指标方向）。满足则进入 C3，把融合接入在线终选；否则只作描述性结果保留。
- 同时报告：每次运行原生分的方向与幅度；15 次运行中改善的次数与双侧符号检验 p 值（描述性，平局剔除）；k = 1 拆分。

## 预测

- 原生分在多数运行改善（≥ 9/15）。
- Beat Ratio 变化集中在 Statoil、Ventilator、Histopathology；Stanford 与 Cactus 多处于饱和或并列区间。
- Ventilator `13fffa7f` 的等权前三可能明显变差（第三名验证 MAE 约为前两名的 8–10 倍）；中位数臂应能避开这一点。
- Stanford `01abb886` 的 k = 1 本身即改善（已知 0.257680 → 0.256153）。

## 停止规则与完整性

- 单次运行，不扩样；不按结果改 k、权重或按任务挑选融合方式，任何此类改动另立实验 ID。
- 文件校验（git blob SHA-1 或 LFS SHA-256、标签、榜单）失败或 grader 报错时停止并报告原因，不替换文件。
- 格式检查剔除的节点逐个列出，并报告对选择的影响。

## 成本与存放

CPU 运行；API、GPU、训练均为 0。下载约 0.24 GB（用户 2026-12-05 批准），存于 git 忽略目录 `downloads/final-ensemble-author-runs-v1/`，逐文件 SHA-256 写入结果。
