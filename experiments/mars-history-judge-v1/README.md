# 历史验证经验辅助 ForeAgent 裁判 · pilot

**达到预登记的扩大门槛。** 使用真实历史经验的 B 组任务等权正确率为 54.69%，原裁判 A 为 53.12%，差值 +1.56 个百分点。交换历史分数的 C 组为 59.38%。相对 A，B 改对 6 对、改错 5 对。该结果衡量配对选择，推广到新任务和最终提交成绩需另行验证。

## 实现与对照

[MARS 原论文 §5.3、附录 H](https://arxiv.org/html/2602.02660)通过对比程序及实验结果提炼经验以指导后续生成；[作者发布的轨迹](https://github.com/jfc43/MARS/tree/7231983fff226a4d661b6fbbc2b98538924eda52/exp-logs)包含验证树和节点代码。本轮把经验提供给比较器。只读加载 ForeAgent 原始提示构造和响应解析，在数据报告末尾加一条同任务独立运行的变更摘要及当时验证分。摘要由代码差异直接截取，摘要模型调用数为零。A 与原提示逐字相同；B 与 C 只交换历史父子分数。C 是反向结果对照，每题共用一个历史案例，每次判断只采样一次。单个改动可能涉及多处代码，观察到的历史差值属于整个修改。

APTOS 的实际样例来自 [MARS 验证树](https://github.com/jfc43/MARS/blob/7231983fff226a4d661b6fbbc2b98538924eda52/exp-logs/mars_gemini-3-pro-preview_run_1/aptos2019-blindness-detection/tree.txt)。父节点 00001 到子节点 00005，骨干由 MobileNet V3 Small 变为 EfficientNet-B0，同时调整训练轮数和数据增强。B 看到 0.883565 → 0.910327，C 看到相反对应关系，A 仅看到原任务、报告和待比较代码。[证据路径与差异](evidence/aptos2019-blindness-detection.json)

## 逐任务结果

| 任务 | 对数 | A 判对 | B 判对 | C 判对 | B 改对 / 改错 |
|---|---:|---:|---:|---:|---:|
| aptos2019-blindness-detection | 8 | 4 | 4 | 6 | 1 / 1 |
| detecting-insults-in-social-commentary | 8 | 6 | 6 | 6 | 2 / 2 |
| jigsaw-toxic-comment-classification-challenge | 8 | 1 | 3 | 2 | 2 / 0 |
| leaf-classification | 8 | 6 | 5 | 5 | 0 / 1 |
| new-york-city-taxi-fare-prediction | 8 | 5 | 4 | 6 | 0 / 1 |
| plant-pathology-2020-fgvc7 | 8 | 5 | 5 | 5 | 0 / 0 |
| spooky-author-identification | 8 | 4 | 5 | 4 | 1 / 0 |
| tabular-playground-series-dec-2021 | 8 | 3 | 3 | 4 | 0 / 0 |

## 成本与核对

192 次裁判请求，有效 192 次，GPU 0。已知输入 3,220,698 token，输出 440,468 token。按仓库定价及缓存用量估算 ¥7.4192，0 次用量未知，墙钟 47.7 分钟。该数为估算，账单以服务商为准。

已从[逐请求记录](pilot-calls.csv)与原作者标签独立重算各组 macro、纠正与错改数及已知费用。[事前协议](protocol.md) · [冻结清单](pilot-manifest.json) · [机器汇总](pilot-summary.json)。在本目录运行 `python3 -B report.py pilot` 可复核 CSV 与汇总；`history.py` 恢复固定上游源文件。原始 API 响应保留于本地。
