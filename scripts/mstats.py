"""Self-contained statistical primitives used when scipy is unavailable.

All functions use only Python's standard library. They are deterministic and
return None for undefined results instead of manufacturing a numeric value.
"""
from __future__ import annotations

import math
from typing import Iterable


def _vals(values: Iterable[float]) -> list[float]:
    out = []
    for value in values:
        try:
            x = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(x):
            out.append(x)
    return out


def mean(values: Iterable[float]) -> float | None:
    xs = _vals(values)
    return sum(xs) / len(xs) if xs else None


def variance(values: Iterable[float], sample: bool = True) -> float | None:
    xs = _vals(values)
    if len(xs) < (2 if sample else 1):
        return None
    m = sum(xs) / len(xs)
    denom = len(xs) - 1 if sample else len(xs)
    return sum((x - m) ** 2 for x in xs) / denom


def quantile(values: Iterable[float], q: float) -> float | None:
    xs = sorted(_vals(values))
    if not xs:
        return None
    if q < 0 or q > 1:
        raise ValueError("q must be in [0, 1]")
    pos = (len(xs) - 1) * q
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return xs[lo]
    return xs[lo] + (xs[hi] - xs[lo]) * (pos - lo)


def regularized_beta(x: float, a: float, b: float) -> float:
    """Regularized incomplete beta I_x(a,b), Numerical Recipes continued fraction."""
    if a <= 0 or b <= 0 or not 0 <= x <= 1:
        raise ValueError("invalid regularized_beta arguments")
    if x == 0:
        return 0.0
    if x == 1:
        return 1.0

    def betacf(aa: float, bb: float, xx: float) -> float:
        max_iter, eps, fpmin = 300, 3e-14, 1e-300
        qab = aa + bb
        qap = aa + 1.0
        qam = aa - 1.0
        c = 1.0
        d = 1.0 - qab * xx / qap
        if abs(d) < fpmin:
            d = fpmin
        d = 1.0 / d
        h = d
        for m in range(1, max_iter + 1):
            m2 = 2 * m
            aa1 = m * (bb - m) * xx / ((qam + m2) * (aa + m2))
            d = 1.0 + aa1 * d
            if abs(d) < fpmin:
                d = fpmin
            c = 1.0 + aa1 / c
            if abs(c) < fpmin:
                c = fpmin
            d = 1.0 / d
            h *= d * c
            aa2 = -(aa + m) * (qab + m) * xx / ((aa + m2) * (qap + m2))
            d = 1.0 + aa2 * d
            if abs(d) < fpmin:
                d = fpmin
            c = 1.0 + aa2 / c
            if abs(c) < fpmin:
                c = fpmin
            d = 1.0 / d
            delta = d * c
            h *= delta
            if abs(delta - 1.0) < eps:
                break
        return h

    log_bt = math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log1p(-x)
    bt = math.exp(log_bt)
    if x < (a + 1.0) / (a + b + 2.0):
        return max(0.0, min(1.0, bt * betacf(a, b, x) / a))
    return max(0.0, min(1.0, 1.0 - bt * betacf(b, a, 1.0 - x) / b))


def t_cdf(t: float, df: float) -> float | None:
    if df <= 0 or not math.isfinite(t):
        return None
    x = df / (df + t * t)
    tail = 0.5 * regularized_beta(x, df / 2.0, 0.5)
    return 1.0 - tail if t >= 0 else tail


def t_two_sided_p(t: float, df: float) -> float | None:
    if df <= 0 or not math.isfinite(t):
        return None
    return max(0.0, min(1.0, regularized_beta(df / (df + t * t), df / 2.0, 0.5)))


def t_critical(confidence: float, df: float) -> float | None:
    if not 0 < confidence < 1 or df <= 0:
        return None
    target = 0.5 + confidence / 2.0
    low, high = 0.0, 1.0
    while high < 1e6 and (t_cdf(high, df) or 0.0) < target:
        high *= 2.0
    for _ in range(100):
        mid = (low + high) / 2.0
        value = t_cdf(mid, df)
        if value is None or value < target:
            low = mid
        else:
            high = mid
    return (low + high) / 2.0


def descriptive(values: Iterable[float]) -> dict:
    xs = _vals(values)
    n = len(xs)
    m = mean(xs)
    var = variance(xs, sample=True)
    m2 = sum((x - m) ** 2 for x in xs) / n if n and m is not None else None
    if n and m is not None and m2 and m2 > 0:
        m3 = sum((x - m) ** 3 for x in xs) / n
        m4 = sum((x - m) ** 4 for x in xs) / n
        skew = m3 / (m2 ** 1.5)
        excess_kurtosis = m4 / (m2 ** 2) - 3.0
    else:
        skew = None
        excess_kurtosis = None
    return {
        "n": n,
        "mean": m,
        "sd": math.sqrt(var) if var is not None and var >= 0 else None,
        "median": quantile(xs, 0.5),
        "q1": quantile(xs, 0.25),
        "q3": quantile(xs, 0.75),
        "min": min(xs) if xs else None,
        "max": max(xs) if xs else None,
        "skewness_moment": skew,
        "excess_kurtosis_moment": excess_kurtosis,
        "normality_proxy_flag": bool(skew is not None and excess_kurtosis is not None and (abs(skew) > 2.0 or abs(excess_kurtosis) > 3.0)),
        "normality_proxy_rule": "flag if |moment skewness| > 2 or |moment excess kurtosis| > 3; descriptive heuristic only",
    }


def welch_t(x: Iterable[float], y: Iterable[float]) -> dict:
    xs, ys = _vals(x), _vals(y)
    nx, ny = len(xs), len(ys)
    vx, vy = variance(xs), variance(ys)
    mx, my = mean(xs), mean(ys)
    if nx < 2 or ny < 2 or vx is None or vy is None or mx is None or my is None:
        return {"n1": nx, "n2": ny, "mean_difference": (mx - my) if mx is not None and my is not None else None, "t": None, "df": None, "p_two_sided": None, "ci95_low": None, "ci95_high": None, "reason": "at least two finite observations per group are required"}
    a, b = vx / nx, vy / ny
    se2 = a + b
    if se2 <= 0:
        return {"n1": nx, "n2": ny, "mean_difference": mx - my, "t": None, "df": None, "p_two_sided": None, "ci95_low": None, "ci95_high": None, "reason": "zero estimated standard error"}
    se = math.sqrt(se2)
    t = (mx - my) / se
    denom = (a * a) / (nx - 1) + (b * b) / (ny - 1)
    df = (se2 * se2 / denom) if denom > 0 else None
    p = t_two_sided_p(t, df) if df else None
    crit = t_critical(0.95, df) if df else None
    return {
        "n1": nx, "n2": ny, "mean_difference": mx - my,
        "t": t, "df": df, "p_two_sided": p,
        "ci95_low": mx - my - crit * se if crit is not None else None,
        "ci95_high": mx - my + crit * se if crit is not None else None,
        "reason": None,
    }


def one_sample_t(values: Iterable[float], mu: float = 0.0) -> dict:
    xs = _vals(values)
    n = len(xs)
    m, var = mean(xs), variance(xs)
    if n < 2 or m is None or var is None:
        return {"n": n, "mean_difference": (m - mu) if m is not None else None, "t": None, "df": max(0, n - 1), "p_two_sided": None, "ci95_low": None, "ci95_high": None, "reason": "at least two finite paired differences are required"}
    sd = math.sqrt(var)
    se = sd / math.sqrt(n)
    if se == 0:
        return {"n": n, "mean_difference": m - mu, "t": None, "df": n - 1, "p_two_sided": None, "ci95_low": None, "ci95_high": None, "reason": "zero estimated standard error"}
    t = (m - mu) / se
    df = n - 1
    p = t_two_sided_p(t, df)
    crit = t_critical(0.95, df)
    return {"n": n, "mean_difference": m - mu, "t": t, "df": df, "p_two_sided": p,
            "ci95_low": m - mu - crit * se if crit is not None else None,
            "ci95_high": m - mu + crit * se if crit is not None else None,
            "reason": None}


def _average_ranks(values: list[float]) -> tuple[list[float], list[int]]:
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    tie_sizes = []
    i = 0
    while i < len(order):
        j = i + 1
        while j < len(order) and values[order[j]] == values[order[i]]:
            j += 1
        rank = ((i + 1) + j) / 2.0
        for k in range(i, j):
            ranks[order[k]] = rank
        if j - i > 1:
            tie_sizes.append(j - i)
        i = j
    return ranks, tie_sizes


def mann_whitney(x: Iterable[float], y: Iterable[float]) -> dict:
    xs, ys = _vals(x), _vals(y)
    n1, n2 = len(xs), len(ys)
    if n1 == 0 or n2 == 0:
        return {"n1": n1, "n2": n2, "u": None, "z": None, "p_two_sided": None, "reason": "both groups need at least one finite observation"}
    combined = xs + ys
    ranks, ties = _average_ranks(combined)
    r1 = sum(ranks[:n1])
    u1 = r1 - n1 * (n1 + 1) / 2.0
    u2 = n1 * n2 - u1
    u = min(u1, u2)
    n = n1 + n2
    tie_sum = sum(t ** 3 - t for t in ties)
    var_u = n1 * n2 / 12.0 * ((n + 1) - tie_sum / (n * (n - 1))) if n > 1 else 0.0
    if var_u <= 0:
        return {"n1": n1, "n2": n2, "u": u, "z": None, "p_two_sided": None, "reason": "zero rank variance (all observations tied)"}
    mu = n1 * n2 / 2.0
    z = (abs(u1 - mu) - 0.5) / math.sqrt(var_u)
    p = math.erfc(abs(z) / math.sqrt(2.0))
    return {"n1": n1, "n2": n2, "u": u, "z": z, "p_two_sided": max(0.0, min(1.0, p)), "reason": None,
            "approximation": "normal approximation with tie correction and continuity correction"}


def wilcoxon_signed_rank(differences: Iterable[float]) -> dict:
    ds = [x for x in _vals(differences) if x != 0]
    n = len(ds)
    if n == 0:
        return {"n_nonzero": 0, "w_plus": None, "z": None, "p_two_sided": None, "reason": "no nonzero paired differences"}
    absd = [abs(x) for x in ds]
    ranks, ties = _average_ranks(absd)
    w_plus = sum(rank for rank, d in zip(ranks, ds) if d > 0)
    mu = n * (n + 1) / 4.0
    tie_corr = sum(t ** 3 - t for t in ties) / 48.0
    var_w = n * (n + 1) * (2 * n + 1) / 24.0 - tie_corr
    if var_w <= 0:
        return {"n_nonzero": n, "w_plus": w_plus, "z": None, "p_two_sided": None, "reason": "zero signed-rank variance"}
    z = (abs(w_plus - mu) - 0.5) / math.sqrt(var_w)
    p = math.erfc(abs(z) / math.sqrt(2.0))
    return {"n_nonzero": n, "w_plus": w_plus, "z": z, "p_two_sided": max(0.0, min(1.0, p)), "reason": None,
            "approximation": "normal approximation with tie correction and continuity correction; small n may be inaccurate"}


def cohens_d(x: Iterable[float], y: Iterable[float]) -> float | None:
    xs, ys = _vals(x), _vals(y)
    if len(xs) < 2 or len(ys) < 2:
        return None
    vx, vy = variance(xs), variance(ys)
    if vx is None or vy is None:
        return None
    denom_df = len(xs) + len(ys) - 2
    pooled_var = ((len(xs) - 1) * vx + (len(ys) - 1) * vy) / denom_df if denom_df > 0 else None
    if pooled_var is None or pooled_var <= 0:
        return None
    return (sum(xs) / len(xs) - sum(ys) / len(ys)) / math.sqrt(pooled_var)
