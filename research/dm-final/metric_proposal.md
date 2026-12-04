# DM Final — primary metric and target (PROPOSAL, awaiting user confirmation)

Branch `claude/dm-final`, written 2026-12-05. Nothing below is locked until the user confirms; after confirmation this file is frozen and copied to `locked_metric.md`.

## Facts this proposal relies on (with sources)

| Fact | Source |
|---|---|
| ForeAgent paper metric is mean Beat Ratio over 5 tasks × 3 runs (AIDE 0.695 → ForeAgent 0.739, SD ≈ 0.3) | `research/phase1/independent_proposal.md` §1 (public paper, not yet checked against code) |
| 15 public ForeAgent search trees (Cactus, Histopathologic, Stanford, Statoil, Ventilator; 3 runs each) are archived locally with SHA-256 | `experiments/historical-v1/source_manifest.json`, `data/historical/source_records/*/journal.json.gz` |
| Journals keep each node's code, validation metric, bug flag and `exec_time`, but no test predictions | node keys read from the journals (`code, metric, is_buggy, exec_time, …`) |
| Validation top-5 nodes per tree take 0.5–408 min each to execute (Histopathologic and Ventilator dominate) | `exec_time` read from the 15 journals, 2026-12-05 |
| Pilot: validation-top-3 equal-weight ensemble on our two own 12 h runs improved native scores (Stanford 0.26640 → 0.25458, Cactus AUC 0.99994 → 0.99996) but Beat Ratio did not move because both were at ceiling | `experiments/final-top3-ensemble-v1/README.md`, `results.json` |
| Offline 850-match environment: C0 regret 0.2642 (DeepSeek) / 0.2725 (GPT pooled) | `experiments/execution-memory-v1/README.md` |

## Recommended primary metric (Option A)

**Task-equal mean Beat Ratio of the final submission on the 15 public ForeAgent search trees**, scored with the pinned MLE-bench grader against the Kaggle private leaderboard snapshot.

- **Control A0:** ForeAgent's own final choice (best-validation node), re-executed in our environment.
- **Treatment A1:** one final-submission policy that uses only what the agent has at the end of its run (validation metrics, code, logs). Default candidate: validation-top-k ensemble with format checks and fallback to A0. Exactly one primary policy is frozen and registered before any test score of these 15 trees is computed.
- **Paired design:** same trees, same candidate nodes, same execution environment; only the final-submission step differs. This removes the ≈0.3 between-run SD that makes unpaired 3-seed comparisons uninformative.

**Target (pass if all hold):**
1. A1 − A0 ≥ **+0.030** task-equal mean Beat Ratio;
2. 95% paired bootstrap interval (resampling runs within task, 10,000 draws) has lower bound > 0;
3. no task's mean Beat Ratio drops by more than 0.02.

Also reported, not gating: native scores, above-median, any-medal, and the paper's 0.739 as an external reference.

**Honest odds.** Cactus and Stanford are near ceiling (pilot above), so the gain must come from Statoil, Ventilator and Histopathologic, ≈ +0.05 on those three. I estimate a 50–60% chance of passing. If it fails, the result is still reported as measured.

**Cost.** Zero LLM API. GPU ≈ 35 GPU-hours on 3090/4090 for re-executing validation top-3 of all 15 trees (estimate from journal `exec_time`). Runs execute on the GPU host under `tmux`/`nohup`, so they continue when the desktop app is closed.

**Needed from the user:** 2–3 GPU instances with SSH (AutoDL as in earlier runs); Kaggle data for `histopathologic-cancer-detection` and `ventilator-pressure-prediction` (competition rules accepted by the user); confirmation of this metric.

## Fallback (Option B): offline selection regret

Task-equal normalised selection regret on the frozen 26-task / 425-pool / 850-match environment. Target: ≤ 0.234 on both DeepSeek and GPT-pooled banks (≥ 0.03 below C0), 95% task-cluster interval above zero, any learned component evaluated leave-one-task-out. CPU-only and fast, but it measures selection quality on a proxy, not an MLE-bench submission. Note: the uncommitted `experiments/execution-memory-v1` arm B already reaches +0.068 using other solutions' **test** scores as memory; under Option B such test-score memory would be disallowed (a live agent only sees validation metrics), so that result would not count.
