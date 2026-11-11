"""Small, dependency-light statistics helpers."""

from __future__ import annotations

import math
import random
from collections.abc import Sequence


def percentile(values: Sequence[float], q: float) -> float | None:
    """Linear-interpolation percentile (same as numpy's default). ``q`` in [0, 100]."""
    if not values:
        return None
    if not 0 <= q <= 100:
        raise ValueError("q must be within [0, 100]")
    xs = sorted(values)
    pos = (len(xs) - 1) * q / 100
    lo, hi = math.floor(pos), math.ceil(pos)
    return xs[lo] + (xs[hi] - xs[lo]) * (pos - lo)


def mean(values: Sequence[float | None]) -> float | None:
    xs = [v for v in values if v is not None]
    return sum(xs) / len(xs) if xs else None


def paired_bootstrap_ci(deltas: Sequence[float], *, iterations: int = 2000, alpha: float = 0.05,
                        seed: int = 13) -> tuple[float, float] | None:
    """Percentile bootstrap CI for the mean of paired differences (fixed seed => reproducible)."""
    if len(deltas) < 2:
        return None
    rng = random.Random(seed)
    n = len(deltas)
    means = sorted(sum(rng.choice(deltas) for _ in range(n)) / n for _ in range(iterations))
    lo = means[int(iterations * alpha / 2)]
    hi = means[min(iterations - 1, int(iterations * (1 - alpha / 2)))]
    return lo, hi


def sign_test_p(wins: int, losses: int) -> float | None:
    """Two-sided exact sign test p-value (ties excluded)."""
    n = wins + losses
    if n == 0:
        return None
    k = min(wins, losses)
    p = sum(math.comb(n, i) for i in range(k + 1)) / 2**n
    return min(1.0, 2 * p)
