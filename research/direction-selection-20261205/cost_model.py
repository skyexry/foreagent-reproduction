"""Budget model for direction-selection-20261205 (assumptions, not measurements).

Prices: DeepSeek official pricing page, read 2026-12-05, RMB per 1M tokens,
off-peak (peak hours Mon-Fri 9-12 and 14-18 Beijing time cost 2x).
Token volumes: BFCL Plain = 108.05M tokens / 800 tasks with DeepSeek-V4-Flash-0731
(LTP paper, arXiv 2611.36974, Table 2); everything else is a stated assumption.
Run: python3 -B cost_model.py
"""

PRICE = {  # (cache-hit input, cache-miss input, output), off-peak
    "flash": (0.02, 1.0, 4.0),   # deepseek-flash = DeepSeek-V4.1-Flash
    "pro": (0.15, 4.5, 13.5),    # deepseek-v4-pro
}


def cost(tokens_m, out_frac, hit, model="flash", peak=False):
    h, m, o = PRICE[model]
    inp, out = tokens_m * (1 - out_frac), tokens_m * out_frac
    c = inp * hit * h + inp * (1 - hit) * m + out * o
    return c * (2 if peak else 1)


PLAIN_800 = 108.05  # M tokens per 800 BFCL multi-turn tasks (Plain)
LTP_EXEC, LTP_PREP = 109.85 / 108.05, 8.18  # LTP execution ratio; one-off bank build (M)
OURS = 1.25  # assumption: checks are code, repair turns add ~25% tokens


def bfcl(n_tasks, ratio, out_frac=0.05, hit=0.8):
    return cost(PLAIN_800 * n_tasks / 800 * ratio, out_frac, hit)


def scenario(label, out_frac, hit, n_test=600, dev_checks=2, controls=2):
    """controls: one-rule Plain (ratio 1.0) first, then LTP + self-verify / retry (ratio OURS)."""
    print(f"\n== {label}: output share {out_frac:.0%}, cache hit {hit:.0%}, test={n_test}, "
          f"dev checks={dev_checks}, API controls={controls} ==")
    print(f"one 800-task Plain pass: {bfcl(800, 1.0, out_frac, hit):6.1f} RMB")
    prep = cost(LTP_PREP, 0.10, 0.5)
    b = lambda n, r: bfcl(n, r, out_frac, hit)
    ctrl = b(n_test, 1.0) + max(controls - 1, 0) * b(n_test, OURS) if controls else 0.0
    rows = {
        "E0 smoke+calibration (40 tasks x 3 arms, LTP bank)": b(40, 1.0) + b(40, LTP_EXEC) + b(40, OURS) + prep,
        f"E1 reproduce: Plain 800+{n_test}, LTP 800+{n_test}": b(800 + n_test, 1.0) + b(800 + n_test, LTP_EXEC),
        f"E2 dev checks on API ({dev_checks} x 200) + V4-Pro contract author": dev_checks * b(200, OURS) + cost(3.0, 0.10, 0.5, "pro"),
        f"E3 test-{n_test}: ours x2 + {controls} equal-budget controls x1": 2 * b(n_test, OURS) + ctrl,
        "E4 OOD WorkBench 210 tasks x 3 arms (~30k tok/task)": 3 * cost(210 * 0.03 * 1.1, out_frac, 0.7),
    }
    sub = sum(rows.values())
    for k, v in rows.items():
        print(f"  {k:<62s} {v:6.1f}")
    print(f"  {'subtotal':<62s} {sub:6.1f}")
    print(f"  {'with 15% reserve for failures/reruns':<62s} {sub * 1.15:6.1f}")
    return sub * 1.15


def alt_a(hit=0.8):
    eps = 164 * 3  # tau2 airline 50 + retail 114, 3 trials
    user = cost(eps * 0.0615, 1.5 / 61.5, hit)            # user sim: 60k in + 1.5k out / episode
    strong_only = cost(eps * 0.129, 9 / 129, hit)         # 120k in + 9k out (thinking) / episode
    spec = cost(eps * 0.0431, 2.1 / 43.1, hit)            # 3.1 reviews + ~1 repair / episode
    ours = 0.6 * spec                                     # assumption: risk gating skips 40% reviews
    tau2 = {"weak-only (user sim only)": user, "strong-only": user + strong_only,
            "SpecAgent": user + spec, "ours": user + ours}
    bfcl_rep = bfcl(600, 1.0) + 0.4 * bfcl(600, 1.0) + 0.25 * bfcl(600, 1.0)
    print("\n== Alternative A: SpecAgent, strong = V4.1-Flash, one 3-trial pass per arm ==")
    for k, v in tau2.items():
        print(f"  tau2 {k:<40s} {v:6.1f}")
    tot = 2 * sum(tau2.values()) + bfcl_rep  # two passes per arm (repro + confirm)
    print(f"  BFCL test-600 replication (strong-only, SpecAgent, ours): {bfcl_rep:6.1f}")
    print(f"  total (tau2 x2 passes + BFCL) with 15% reserve: {tot * 1.15:6.1f}")
    pro_strong = cost(eps * 0.129, 9 / 129, hit, "pro")
    print(f"  note: one strong-only tau2 pass with V4-Pro as strong: {pro_strong + user:6.1f}")


def alt_b():
    proposer = 6 * cost(5.0, 0.10, 0.6, "pro")  # 2 methods x 3 seeds, ~5M tokens each
    final = 4 * bfcl(600, 1.1) + bfcl(600, 1.0)
    print("\n== Alternative B: certified evolution, local agent for in-loop evals ==")
    print(f"  proposer (V4-Pro) {proposer:6.1f} + final API tests {final:6.1f} -> with reserve {(proposer + final) * 1.15:6.1f}")


if __name__ == "__main__":
    scenario("central plan (non-thinking)", 0.05, 0.8)
    scenario("central, all 4 API controls", 0.05, 0.8, controls=4, dev_checks=4)
    scenario("pessimistic cache -> cut test to 400", 0.05, 0.6, n_test=400)
    scenario("thinking on -> cut test to 400, 1 dev check", 0.15, 0.8, n_test=400, dev_checks=1)
    alt_a()
    alt_b()
