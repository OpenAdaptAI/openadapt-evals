"""Multi-regime benchmark for AdaptiveCommitJIT vs. 7 reference policies.

Writes dose_response_sim_results.json with:
  static   : 5 p_commit x 3 delay laws x 3 cost ratios, 5 seeds x 2,000
             episodes = 10,000 episodes per (regime, policy)
  dose     : learner cost on an 11-point p_commit grid (Bimodal, c_dup/c_esc=10)
             plus exact expected cost of every static policy and the oracle
  regret   : R_T / T curves, 20 seeds x 2,000 episodes, two regimes
  shift    : (a) p 0.1 -> 0.9 and (b) delay 3 s -> 45 s at episode 500,
             20 seeds x 1,500 episodes

Costs: c_esc = 1, c_dup = c_loss in {5, 10, 50}, c_wait = 0.005/s, c_act = 0.05.
Regret is pseudo-regret: exact expected cost of each plan under the true
(p, S) minus the (dynamic) clairvoyant oracle value. Policies share random
numbers within a seed.
"""

from __future__ import annotations

import json
import math
import os
import time
from multiprocessing import Pool

import numpy as np
from scipy import stats

from adaptive_commitjit import (
    AdaptiveCommitJIT, ALL_BASELINES, ClairvoyantOraclePolicy, Costs, Regime,
    adaptive_discounted, bimodal_delay, cost_table, exponential_delay,
    expected_decision_cost, lognormal_delay, make_grid, oracle_plan, simulate,
)

GRID = make_grid(60.0, 1.0)
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                   "dose_response_sim_results.json")
P_GRID = [0.0, 0.2, 0.5, 0.8, 1.0]
RATIOS = [5, 10, 50]
DELAYS = {
    "exponential": lambda: exponential_delay(5.0),
    "lognormal": lambda: lognormal_delay(4.0, 1.5),
    "bimodal": lambda: bimodal_delay(3.0, 45.0, 0.8),
}
T_STATIC, SEEDS_STATIC = 2000, 5
T_REGRET, SEEDS_REGRET = 2000, 20
T_SHIFT, SEEDS_SHIFT, SHIFT_AT = 1500, 20, 500


def policies(costs, discounts=(0.97, 0.995)):
    pols = [cls(GRID, costs) for cls in ALL_BASELINES]
    pols.append(AdaptiveCommitJIT(GRID, costs, delta=0.05))
    for g in discounts:
        pols.append(adaptive_discounted(GRID, costs, discount=g))
    return pols


def mean_ci(x):
    x = np.asarray(x, float)
    m = float(x.mean())
    if len(x) < 2:
        return m, m, m
    h = float(stats.t.ppf(0.975, len(x) - 1) * x.std(ddof=1) / math.sqrt(len(x)))
    return m, m - h, m + h


def wilson(k, n):
    if n == 0:
        return [0.0, 0.0, 0.0]
    z = 1.959964
    ph = k / n
    den = 1 + z * z / n
    c = (ph + z * z / (2 * n)) / den
    h = z * math.sqrt(ph * (1 - ph) / n + z * z / (4 * n * n)) / den
    return [ph, max(0.0, c - h), min(1.0, c + h)]


# ---------------------------------------------------------------------------

def _static_job(args):
    p, dname, ratio, seed = args
    c = Costs(c_dup=ratio, c_esc=1.0)
    out = simulate(policies(c), Regime([(0, p, DELAYS[dname]())]), T_STATIC,
                   seed, GRID, c)
    res = {}
    for name, r in out.items():
        res[name] = dict(
            cost=float(r["cost"].mean()), exp_cost=float(r["exp_cost"].mean()),
            exp_cost_last500=float(r["exp_cost"][-500:].mean()),
            regret_T=float(r["regret"].sum()),
            dup=int(r["dup"].sum()), silent=int(r["silent"].sum()),
            esc=int(r["esc"].sum()), retry=int(r["retry"].sum()),
            latency=float(r["latency"].mean()), n=int(len(r["cost"])))
    return (p, dname, ratio, seed), res


def _curve_job(args):
    kind, key, seed = args
    if kind == "regret":
        p, dname, ratio = key
        c = Costs(c_dup=ratio)
        pols = [cls(GRID, c) for cls in ALL_BASELINES] + [AdaptiveCommitJIT(GRID, c)]
        out = simulate(pols, Regime([(0, p, DELAYS[dname]())]), T_REGRET, seed,
                       GRID, c)
        return (kind, key, seed), {n: np.cumsum(r["regret"]).tolist()
                                   for n, r in out.items()}
    if kind == "dose":
        p = key
        c = Costs(c_dup=10)
        out = simulate([AdaptiveCommitJIT(GRID, c)],
                       Regime([(0, p, DELAYS["bimodal"]())]), T_STATIC, seed, GRID, c)
        r = out["AdaptiveCommitJIT"]
        return (kind, key, seed), dict(all=float(r["exp_cost"].mean()),
                                       last500=float(r["exp_cost"][-500:].mean()),
                                       dup=float(r["dup"].mean()))
    if kind == "shift":
        c = Costs(c_dup=5)
        if key == "p_jump":
            regime = Regime([(0, 0.1, bimodal_delay()), (SHIFT_AT, 0.9, bimodal_delay())])
        else:
            regime = Regime([(0, 0.5, bimodal_delay(3, 45, 1.0)),
                             (SHIFT_AT, 0.5, bimodal_delay(3, 45, 0.0))])
        out = simulate(policies(c), regime, T_SHIFT, seed, GRID, c)
        return (kind, key, seed), {n: dict(regret=r["regret"].tolist(),
                                           dup=r["dup"].astype(int).tolist(),
                                           exp_cost=r["exp_cost"].tolist(),
                                           silent=int(r["silent"].sum()))
                                   for n, r in out.items()}
    raise ValueError(kind)


def analytic_dose_curve(dname="bimodal", ratio=10, n_p=41):
    """Exact expected cost vs p for the oracle and every static policy."""
    c = Costs(c_dup=ratio)
    s = DELAYS[dname]().survival(GRID)
    ps = np.linspace(0, 1, n_p)
    curves = {}
    for cls in ALL_BASELINES:
        pol = cls(GRID, c)
        vals = []
        for p in ps:
            pol.set_truth(float(p), s)
            vals.append(expected_decision_cost(pol.decide(), float(p), s, GRID, c))
        curves[pol.name] = vals
    return dict(p=ps.tolist(), curves=curves, delay=dname, ratio=ratio)


def main():
    t0 = time.time()
    with Pool(max(1, os.cpu_count() - 1)) as pool:
        jobs = [(p, d, r, s) for p in P_GRID for d in DELAYS for r in RATIOS
                for s in range(SEEDS_STATIC)]
        static_raw = dict(pool.map(_static_job, jobs, chunksize=1))
        print(f"static done in {time.time() - t0:.0f}s", flush=True)
        regret_keys = [(0.5, "bimodal", 10), (0.5, "exponential", 5)]
        cjobs = ([("regret", k, s) for k in regret_keys for s in range(SEEDS_REGRET)]
                 + [("dose", float(p), s) for p in np.linspace(0, 1, 11)
                    for s in range(SEEDS_STATIC)]
                 + [("shift", k, s) for k in ("p_jump", "delta_jump")
                    for s in range(SEEDS_SHIFT)])
        curve_raw = dict(pool.map(_curve_job, cjobs, chunksize=1))
        print(f"curves done in {time.time() - t0:.0f}s", flush=True)

    # ---- static summary -------------------------------------------------
    static = []
    names = list(next(iter(static_raw.values())).keys())
    for p in P_GRID:
        for d in DELAYS:
            for r in RATIOS:
                c = Costs(c_dup=r)
                s_true = DELAYS[d]().survival(GRID)
                plan, jstar, q = oracle_plan(p, s_true, GRID, c)
                row = dict(p_commit=p, delay=d, c_dup_over_c_esc=r, tau_star=c.tau,
                           oracle_value=jstar, oracle_horizon_s=float(GRID[plan.j]),
                           oracle_action=plan.action, policies={})
                for name in names:
                    per = [static_raw[(p, d, r, s)][name] for s in range(SEEDS_STATIC)]
                    n = sum(x["n"] for x in per)
                    row["policies"][name] = dict(
                        mean_cost=mean_ci([x["cost"] for x in per]),
                        mean_expected_cost=mean_ci([x["exp_cost"] for x in per]),
                        expected_cost_last500=mean_ci([x["exp_cost_last500"] for x in per]),
                        cumulative_regret_T2000=mean_ci([x["regret_T"] for x in per]),
                        duplicate_rate=wilson(sum(x["dup"] for x in per), n),
                        silent_error_rate=wilson(sum(x["silent"] for x in per), n),
                        escalation_rate=wilson(sum(x["esc"] for x in per), n),
                        retry_rate=wilson(sum(x["retry"] for x in per), n),
                        settle_latency_s=mean_ci([x["latency"] for x in per]),
                        episodes=n)
                static.append(row)

    worst = {}
    for name in names:
        ex = [row["policies"][name]["mean_expected_cost"][0] - row["oracle_value"]
              for row in static]
        ex_late = [row["policies"][name]["expected_cost_last500"][0] - row["oracle_value"]
                   for row in static]
        worst[name] = dict(max_excess_over_oracle=float(max(ex)),
                           mean_excess_over_oracle=float(np.mean(ex)),
                           max_excess_last500=float(max(ex_late)),
                           regimes_within_0p02_last500=int(sum(e < 0.02 for e in ex_late)),
                           total_duplicates=int(sum(
                               round(row["policies"][name]["duplicate_rate"][0]
                                     * row["policies"][name]["episodes"]) for row in static)),
                           total_silent_errors=int(sum(
                               round(row["policies"][name]["silent_error_rate"][0]
                                     * row["policies"][name]["episodes"]) for row in static)))

    # ---- regret curves --------------------------------------------------
    checkpoints = sorted(set(np.unique(np.logspace(0, math.log10(T_REGRET), 40)
                                       .astype(int)).tolist() + [T_REGRET]))
    regret = {}
    for k in regret_keys:
        seeds = [curve_raw[("regret", k, s)] for s in range(SEEDS_REGRET)]
        per_pol = {}
        for name in seeds[0]:
            arr = np.array([sd[name] for sd in seeds])
            avg = arr / np.arange(1, T_REGRET + 1)
            per_pol[name] = dict(
                t=checkpoints,
                avg_regret=[mean_ci(avg[:, t - 1]) for t in checkpoints],
                cum_regret_T=mean_ci(arr[:, -1]))
        c = Costs(c_dup=k[2])
        L = c.lipschitz(GRID[-1])
        ell = math.log(4 * len(GRID) * T_REGRET * (T_REGRET + 1) / 0.05)
        regret[f"p={k[0]}|{k[1]}|ratio={k[2]}"] = dict(
            policies=per_pol, theorem2_bound_T=L * (26 + 21 * math.sqrt(T_REGRET * ell)),
            L=L)

    # ---- dose curve -----------------------------------------------------
    dose = analytic_dose_curve()
    s_bi = DELAYS["bimodal"]().survival(GRID)
    dose["oracle"] = [oracle_plan(p, s_bi, GRID, Costs(c_dup=10))[1] for p in dose["p"]]
    dose["learner_p"] = np.linspace(0, 1, 11).tolist()
    dose["learner_all"] = [mean_ci([curve_raw[("dose", float(p), s)]["all"]
                                    for s in range(SEEDS_STATIC)]) for p in dose["learner_p"]]
    dose["learner_last500"] = [mean_ci([curve_raw[("dose", float(p), s)]["last500"]
                                        for s in range(SEEDS_STATIC)]) for p in dose["learner_p"]]

    # ---- shift ----------------------------------------------------------
    shift = {}
    for k in ("p_jump", "delta_jump"):
        seeds = [curve_raw[("shift", k, s)] for s in range(SEEDS_SHIFT)]
        per_pol = {}
        for name in seeds[0]:
            reg = np.array([sd[name]["regret"] for sd in seeds])
            dup = np.array([sd[name]["dup"] for sd in seeds])
            w = 50
            roll = np.array([np.convolve(x, np.ones(w) / w, mode="valid") for x in reg])
            per_pol[name] = dict(
                rolling_regret_w50=[mean_ci(roll[:, i]) for i in range(0, roll.shape[1], 10)],
                rolling_t=list(range(w, T_SHIFT + 1, 10))[: len(range(0, roll.shape[1], 10))],
                cum_dup_after_shift=[mean_ci(np.cumsum(dup[:, SHIFT_AT:], axis=1)[:, i])
                                     for i in range(0, T_SHIFT - SHIFT_AT, 10)],
                regret_pre=mean_ci(reg[:, :SHIFT_AT].mean(1)),
                regret_post_first300=mean_ci(reg[:, SHIFT_AT:SHIFT_AT + 300].mean(1)),
                regret_post_last500=mean_ci(reg[:, -500:].mean(1)),
                dup_rate_post=mean_ci(dup[:, SHIFT_AT:].mean(1)),
                dup_rate_post_first100=mean_ci(dup[:, SHIFT_AT:SHIFT_AT + 100].mean(1)),
                silent_total=int(sum(sd[name]["silent"] for sd in seeds)))
        shift[k] = dict(policies=per_pol, shift_at=SHIFT_AT, c_dup_over_c_esc=5,
                        tau_star=Costs(c_dup=5).tau)

    res = dict(
        config=dict(grid_step_s=1.0, T_max_s=60.0, c_esc=1.0, c_wait=0.005,
                    c_act=0.05, c_loss="= c_dup", delta=0.05,
                    episodes_per_regime_policy=T_STATIC * SEEDS_STATIC,
                    seeds_static=SEEDS_STATIC, seeds_regret=SEEDS_REGRET,
                    seeds_shift=SEEDS_SHIFT,
                    delays={k: v().name for k, v in DELAYS.items()},
                    note=("Regret = exact expected cost of each plan minus the "
                          "clairvoyant oracle value (pseudo-regret). Never-Retry "
                          "uses claim-done, outside the oracle's action set, so "
                          "its regret can be negative at p_commit=1 while it "
                          "makes silent errors at every p_commit<1.")),
        static=static, worst_case=worst, regret=regret, dose=dose, shift=shift,
        runtime_s=time.time() - t0)
    with open(OUT, "w") as f:
        json.dump(res, f, indent=1)
    print(f"wrote {OUT} in {time.time() - t0:.0f}s")

    print("\nWorst-case and mean excess expected cost over the oracle (45 regimes):")
    for name, w in worst.items():
        print(f"  {name:38s} max={w['max_excess_over_oracle']:.3f} "
              f"mean={w['mean_excess_over_oracle']:.3f} "
              f"max_last500={w['max_excess_last500']:.3f} "
              f"within0.02={w['regimes_within_0p02_last500']}/45 "
              f"dups={w['total_duplicates']} silent={w['total_silent_errors']}")
    for k, v in regret.items():
        a = v["policies"]["AdaptiveCommitJIT"]
        print(f"\nRegret {k}: Adaptive R_T={a['cum_regret_T'][0]:.1f} "
              f"[{a['cum_regret_T'][1]:.1f},{a['cum_regret_T'][2]:.1f}]  "
              f"R_T/T={a['avg_regret'][-1][0]:.4f}  bound={v['theorem2_bound_T']:.0f}")
        for name in ("Static CommitJIT (30s)", "LIMBO-GUI (wait 30s, retry)"):
            print(f"   {name}: R_T/T={v['policies'][name]['avg_regret'][-1][0]:.4f}")
    for k, v in shift.items():
        print(f"\nShift {k}:")
        for name, d in v["policies"].items():
            print(f"  {name:38s} pre={d['regret_pre'][0]:.3f} "
                  f"post300={d['regret_post_first300'][0]:.3f} "
                  f"last500={d['regret_post_last500'][0]:.3f} "
                  f"dup_post={d['dup_rate_post'][0]:.4f} "
                  f"dup_post100={d['dup_rate_post_first100'][0]:.4f}")


if __name__ == "__main__":
    main()
