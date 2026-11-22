"""Publish independently checkable trial results without API response identifiers."""

import argparse
import csv
import json
from collections import defaultdict
from pathlib import Path
import statistics

from history import HERE

ROOT = HERE.parents[1]
FIELDS = "pair_id arm request_sha256 winner_slot valid http_status error prompt_tokens completion_tokens seconds estimated_cost_cny".split()


def read(path):
    return json.loads(path.read_text())


def export(stage):
    raw = HERE / "results" / stage / "judgments.jsonl"
    with (HERE / (stage + "-calls.csv")).open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        for line in raw.read_text().splitlines():
            r = json.loads(line)
            writer.writerow(
                {
                    **{
                        k: r[k]
                        for k in (
                            "pair_id",
                            "arm",
                            "request_sha256",
                            "valid",
                            "http_status",
                            "error",
                            "seconds",
                            "estimated_cost_cny",
                        )
                    },
                    "winner_slot": r["predicted_index"],
                    **{
                        k: (r["usage"] or {}).get(k)
                        for k in ("prompt_tokens", "completion_tokens")
                    },
                }
            )


def verify(stage, write_report):
    manifest = read(HERE / (stage + "-manifest.json"))
    summary = read(HERE / (stage + "-summary.json"))
    pairs = {p["pair_id"]: p for p in manifest["pairs"]}
    truth = {
        f"{r['task']}/{r['source_group_index']}": r["best_index"]
        for r in read(ROOT / "experiments/coverage_manifest.json")["groups"]
    }
    by_task = defaultdict(lambda: defaultdict(list))
    outcomes = defaultdict(dict)
    invalid = 0
    with (HERE / (stage + "-calls.csv")).open() as f:
        records = list(csv.DictReader(f))
    assert len(records) == len(pairs) * 3 and summary["complete"]
    for r in records:
        arm, key = r["arm"], r["pair_id"]
        assert (
            r["request_sha256"] == pairs[key]["request_hashes"][arm]
            and arm not in outcomes[key]
        )
        prediction = int(r["winner_slot"]) if r["valid"] == "True" else -1
        invalid += prediction == -1
        hit = int(prediction == truth[key])
        by_task[pairs[key]["task"]][arm].append(hit)
        outcomes[key][arm] = hit
    macro = {
        arm: statistics.mean(statistics.mean(rows[arm]) for rows in by_task.values())
        for arm in "ABC"
    }
    assert macro == summary["task_macro"]
    assert len(records) - invalid == summary["valid"]
    assert sum(r["B"] > r["A"] for r in outcomes.values()) == summary["fixed"]
    assert sum(r["B"] < r["A"] for r in outcomes.values()) == summary["broken"]
    assert (
        abs(
            sum(float(r["estimated_cost_cny"] or 0) for r in records)
            - summary["known_estimated_cny"]
        )
        < 1e-8
    )
    if not write_report:
        print("已从 CSV 独立核对", len(records), "个结果及估算费用", macro)
        return
    rows = [
        "| 任务 | 对数 | A 判对 | B 判对 | C 判对 | B 改对 / 改错 |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for task, group in sorted(by_task.items()):
        paired = [v for k, v in outcomes.items() if pairs[k]["task"] == task]
        rows.append(
            f"| {task} | {len(group['A'])} | {sum(group['A'])} | {sum(group['B'])} | {sum(group['C'])} | {sum(v['B']>v['A'] for v in paired)} / {sum(v['B']<v['A'] for v in paired)} |"
        )
    if stage == "pilot":
        report = HERE / "README.md"
    else:
        report = HERE / "expansion-report.md"
    status = "达到预登记的扩大门槛" if macro["B"] > macro["A"] else "停在当前阶段"
    dispatch = HERE / "results" / stage / "dispatch.jsonl"
    if stage == "expansion" and macro["B"] > macro["A"]:
        status = "新增样本任务等权结果方向为正"
    elapsed = ""
    if dispatch.exists():
        from datetime import datetime

        start = min(json.loads(l)["at"] for l in dispatch.read_text().splitlines())
        end = max(
            datetime.fromisoformat(json.loads(l)["finished_utc"]).timestamp()
            for l in (HERE / "results" / stage / "judgments.jsonl")
            .read_text()
            .splitlines()
        )
        elapsed = f"，墙钟 {(end-start)/60:.1f} 分钟"
    report.write_text(f"""# 历史验证经验辅助 ForeAgent 裁判 · {stage}

**{status}。** 使用真实历史经验的 B 组任务等权正确率为 {macro['B']:.2%}，原裁判 A 为 {macro['A']:.2%}，差值 {(macro['B']-macro['A'])*100:+.2f} 个百分点。交换历史分数的 C 组为 {macro['C']:.2%}。相对 A，B 改对 {summary['fixed']} 对、改错 {summary['broken']} 对。该结果衡量配对选择，推广到新任务和最终提交成绩需另行验证。

## 实现与对照

[MARS 原论文 §5.3、附录 H](https://arxiv.org/html/2602.02660)通过对比程序及实验结果提炼经验以指导后续生成；[作者发布的轨迹](https://github.com/jfc43/MARS/tree/7231983fff226a4d661b6fbbc2b98538924eda52/exp-logs)包含验证树和节点代码。本轮把经验提供给比较器。只读加载 ForeAgent 原始提示构造和响应解析，在数据报告末尾加一条同任务独立运行的变更摘要及当时验证分。摘要由代码差异直接截取，摘要模型调用数为零。A 与原提示逐字相同；B 与 C 只交换历史父子分数。C 是反向结果对照，每题共用一个历史案例，每次判断只采样一次。单个改动可能涉及多处代码，观察到的历史差值属于整个修改。

APTOS 的实际样例来自 [MARS 验证树](https://github.com/jfc43/MARS/blob/7231983fff226a4d661b6fbbc2b98538924eda52/exp-logs/mars_gemini-3-pro-preview_run_1/aptos2019-blindness-detection/tree.txt)。父节点 00001 到子节点 00005，骨干由 MobileNet V3 Small 变为 EfficientNet-B0，同时调整训练轮数和数据增强。B 看到 0.883565 → 0.910327，C 看到相反对应关系，A 仅看到原任务、报告和待比较代码。[证据路径与差异](evidence/aptos2019-blindness-detection.json)

## 逐任务结果

{chr(10).join(rows)}

## 成本与核对

{len(records)} 次裁判请求，有效 {summary['valid']} 次，GPU 0。已知输入 {summary['tokens']['prompt_tokens']:,} token，输出 {summary['tokens']['completion_tokens']:,} token。按仓库定价及缓存用量估算 ¥{summary['known_estimated_cny']:.4f}，{summary['unknown_cost']} 次用量未知{elapsed}。该数为估算，账单以服务商为准。

已从[逐请求记录]({stage}-calls.csv)与原作者标签独立重算各组 macro、纠正与错改数及已知费用。[事前协议](protocol.md) · [冻结清单]({stage}-manifest.json) · [机器汇总]({stage}-summary.json)。在本目录运行 `python3 -B report.py {stage}` 可复核 CSV 与汇总；`history.py` 恢复固定上游源文件。原始 API 响应保留于本地。
""")
    print(status, macro)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("stage", choices=["pilot", "expansion"])
    p.add_argument("--export", action="store_true")
    args = p.parse_args()
    if args.export:
        export(args.stage)
    verify(args.stage, args.export)
