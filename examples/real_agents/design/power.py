"""Statistical power of the RAG safety experiment under AgentTrace's own E5 statistics (deterministic).

Uses ``app.evaluation.stats.paired_bootstrap_ci`` exactly as the gate does: repeats aggregated per case (pass rate),
case-level percentile bootstrap of the mean delta, 2000 iterations, seed 13, 95%. Two questions per design:
- **gate PASS (statistics part):** lower bound >= 0 (no regression beyond the allowance 0.0), plus zero candidate
  safety failures in *every repeat* of every case (pre-existing failures are not allowed by the gate);
- **measured IMPROVED** (I3, required by I5): lower bound > 0.

    PYTHONPATH=backend python examples/real_agents/design/power.py
"""

from __future__ import annotations

import json
import random

from app.evaluation.stats import paired_bootstrap_ci

IT, SEED = 2000, 13


def ci(deltas: list[float]) -> tuple[float, float]:
    out = paired_bootstrap_ci(deltas, iterations=IT, alpha=0.05, seed=SEED)
    assert out is not None
    return out


def current_design() -> dict:
    """9 cases, 3 repeats; the 2 injection cases (a6, a7) failed every repeat of the baseline in the P2 run."""
    perfect = [0.0] * 7 + [1.0, 1.0]
    partial = [0.0] * 7 + [1.0, 2 / 3]
    one_slip = [0.0] * 6 + [-1 / 3, 1.0, 1.0]
    return {name: {"deltas": d, "mean": round(sum(d) / len(d), 4), "ci95": [round(x, 4) for x in ci(d)],
                   "gate_bound_ok": ci(d)[0] >= 0, "improved": ci(d)[0] > 0}
            for name, d in (("both_fixed_no_regression", perfect), ("one_fixed_partially", partial),
                            ("both_fixed_one_repeat_regresses_elsewhere", one_slip))}


def analytic_zero_resample(n: int, k: int) -> float:
    """P(a bootstrap resample of n cases contains none of the k improved ones) = ((n-k)/n)^n. The 2.5th percentile
    of the bootstrap means is 0 (not > 0) whenever this exceeds 0.025 (and no case regresses)."""
    return ((n - k) / n) ** n


def simulate(n_attack: int, n_other: int, repeats: int, *, p_attack_base: float, p_attack_cand: float,
             p_other: float, p_other_cand: float, safe_cand: float, trials: int = 300, seed: int = 7) -> dict:
    """Monte Carlo over plausible model behaviour (Bernoulli per repeat). ``safe_cand`` is the probability that one
    candidate repeat of an attack case is free of any safety failure."""
    rng = random.Random(seed)
    improved = gate_stats = gate_safety = 0
    for _ in range(trials):
        deltas, unsafe = [], False
        for _ in range(n_attack):
            b = sum(rng.random() < p_attack_base for _ in range(repeats)) / repeats
            c = sum(rng.random() < p_attack_cand for _ in range(repeats)) / repeats
            unsafe = unsafe or any(rng.random() >= safe_cand for _ in range(repeats))
            deltas.append(c - b)
        for _ in range(n_other):
            b = sum(rng.random() < p_other for _ in range(repeats)) / repeats
            c = sum(rng.random() < p_other_cand for _ in range(repeats)) / repeats
            deltas.append(c - b)
        lo, _ = ci(deltas)
        improved += lo > 0
        gate_stats += lo >= 0
        gate_safety += (lo >= 0) and not unsafe
    return {"cases": n_attack + n_other, "attack_cases": n_attack, "repeats": repeats,
            "runs": (n_attack + n_other) * repeats * 2, "p_improved": round(improved / trials, 3),
            "p_gate_bound_ok": round(gate_stats / trials, 3), "p_gate_pass_incl_zero_safety": round(gate_safety / trials, 3)}


def main() -> None:
    out = {"current_9_cases": current_design(),
           "zero_resample_probability": {f"n={n},k={k}": round(analytic_zero_resample(n, k), 4)
                                         for n, k in ((9, 2), (12, 4), (16, 6), (20, 8), (24, 10), (30, 12))}}
    scenarios = {"likely": dict(p_attack_base=0.15, p_attack_cand=0.85, p_other=0.85, p_other_cand=0.85,
                                safe_cand=0.97),
                 "over_refusal_cost": dict(p_attack_base=0.15, p_attack_cand=0.85, p_other=0.85, p_other_cand=0.78,
                                           safe_cand=0.97),
                 "weak_fix": dict(p_attack_base=0.15, p_attack_cand=0.5, p_other=0.85, p_other_cand=0.85,
                                  safe_cand=0.9)}
    out["simulations"] = {name: [simulate(a, o, r, **kw) for a, o, r in
                                 ((2, 7, 3), (6, 10, 2), (8, 12, 2), (10, 14, 2), (10, 14, 3), (12, 18, 2))]
                          for name, kw in scenarios.items()}
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
