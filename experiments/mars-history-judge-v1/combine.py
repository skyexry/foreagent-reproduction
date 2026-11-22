"""Compare the prespecified expansion subset and the complete evaluable cohort."""

from collections import defaultdict
import csv
import statistics

from history import HERE
from report import ROOT, read, verify

source = read(ROOT / "experiments/coverage_manifest.json")["groups"]
truth = {f"{r['task']}/{r['source_group_index']}": r["best_index"] for r in source}
scores = {}
split = {}
summaries = {}
for stage in ("pilot", "expansion"):
    verify(stage, False)
    summaries[stage] = read(HERE / (stage + "-summary.json"))
    records = defaultdict(dict)
    with (HERE / (stage + "-calls.csv")).open() as f:
        for r in csv.DictReader(f):
            key = r["pair_id"]
            records[key][r["arm"]] = int(
                r["valid"] == "True" and int(r["winner_slot"]) == truth[key]
            )
    assert not records.keys() & scores.keys()
    scores.update(records)
    split.update(dict.fromkeys(records, stage))

excluded = sorted(truth.keys() - scores.keys())
for r in source:
    if f"{r['task']}/{r['source_group_index']}" in excluded:
        paths = [
            ROOT / "data/reward-model/corpus-6b322cb-raw-v1" / v for v in r["paths"]
        ]
        assert paths[0].read_bytes() == paths[1].read_bytes()
pilot_tasks = {k.split("/")[0] for k in scores if split[k] == "pilot"}
views = {
    "首轮": [k for k in scores if split[k] == "pilot"],
    "新增样本": [k for k in scores if split[k] == "expansion"],
    "仅首轮以外的任务": [k for k in scores if k.split("/")[0] not in pilot_tasks],
    "全部可评样本": list(scores),
}
rows = [
    "| 数据 | 任务 | 方案对 | A 正确率 | B 正确率 | C 正确率 | B−A | B 改对 / 改错 |",
    "|---|---:|---:|---:|---:|---:|---:|---:|",
]
diagnostics = {}
for title, ids in views.items():
    tasks = defaultdict(list)
    for key in ids:
        tasks[key.split("/")[0]].append(scores[key])
    means = {
        a: statistics.mean(statistics.mean(v[a] for v in rr) for rr in tasks.values())
        for a in "ABC"
    }
    delta = means["B"] - means["A"]
    fixed = sum(scores[k]["B"] > scores[k]["A"] for k in ids)
    broken = sum(scores[k]["B"] < scores[k]["A"] for k in ids)
    gaps = {t: statistics.mean(v["B"] - v["A"] for v in rr) for t, rr in tasks.items()}
    top = max(gaps, key=gaps.get)
    diagnostics[title] = dict(
        wins=sum(v > 0 for v in gaps.values()),
        ties=sum(v == 0 for v in gaps.values()),
        losses=sum(v < 0 for v in gaps.values()),
        top=top,
        loo=statistics.mean(v for t, v in gaps.items() if t != top),
    )
    rows.append(
        f"| {title} | {len(tasks)} | {len(ids)} | {means['A']:.2%} | {means['B']:.2%} | {means['C']:.2%} | {delta*100:+.2f} pp | {fixed}/{broken} |"
    )
new = diagnostics["新增样本"]
cost = sum(s["known_estimated_cny"] for s in summaries.values())
(HERE / "comparison.md").write_text(f"""# 跨任务复核

每个任务等权，B−A 以百分点计算。新增样本在首轮冻结之后单独评价，表中最后一行是描述性合并。

{chr(10).join(rows)}

新增样本中，B 相对 A 在 {new['wins']} 个任务提高、{new['ties']} 个持平、{new['losses']} 个下降。移除增幅最大的 {new['top']} 后，差值为 {new['loo']*100:+.2f} 个百分点。C 交换了同一代码修改所对应的两个历史验证分数，判断它与 B 的差距时还需考虑单次 LLM 采样波动。

新增阶段各题的剩余样本数不同，单对判断与任务等权结果的权重不同。例如 Spooky 在剩下的两对上从 0/2 变为 2/2。新增样本的净改善只有一对，方向性门槛已通过；首轮以外任务的平均结果、最大贡献任务移除后的结果，以及合并样本中 B 和 C 的关系，尚不足以归因给真实验证反馈。保留原裁判作为默认版本，本轮止于已完成的离线扩大复核。下一项候选是 AIRA 生成与调试规则的 CPU 试跑。

原始清单共 {len(truth)} 对，其中 {len(scores)} 对纳入；其余 {len(excluded)} 对两份候选代码逐字节相同，按事前去重规则排除。排除项为 {', '.join(excluded)}。八个首轮任务之外的任务也是已有开发语料，测试的是对当前改动的复核，而非全新 benchmark。

两阶段共 {sum(s['completed'] for s in summaries.values())} 次 API 请求（有效 {sum(s['valid'] for s in summaries.values())}），估算 ¥{cost:.4f}，GPU 0。当前实验度量裁判正确率，端到端提分需要独立运行验证。

[首轮报告](README.md) · [新增样本逐任务报告](expansion-report.md) · [复核规则](expansion-protocol.md)
""")
print((HERE / "comparison.md").read_text())
