"""保留部署量測的延遲與系統負載樣本。"""
from math import isfinite
from random import Random
from statistics import mean, median


def latency(samples):
    if not samples:
        raise ValueError("沒有延遲樣本")
    ordered = sorted(samples)
    count = len(ordered)
    result = {"samples_ms": list(samples), "count": count}
    for percentile in (50, 90, 99):
        rank = (count - 1) * percentile / 100
        lower = int(rank)
        upper = min(lower + 1, count - 1)
        value = ordered[lower] + (ordered[upper] - ordered[lower]) * (rank - lower)
        result[f"p{percentile}_ms"] = round(value, 6)
    return result


def paired_median_ci(pairs, *, seed=31):
    """Return median B minus A and its paired bootstrap 95% interval."""
    deltas = [second - first for first, second in pairs]
    if len(deltas) < 2 or not all(map(isfinite, deltas)):
        raise ValueError("配對 bootstrap 至少需要兩組有限差值")
    random = Random(seed)
    bootstrap = sorted(median(random.choices(deltas, k=len(deltas))) for _ in range(10_000))
    return median(deltas), bootstrap[249], bootstrap[9749]


def load_summary(before, during, after):
    return {
        "before": before,
        "during": list(during),
        "during_mean": mean(during) if during else None,
        "during_max": max(during) if during else None,
        "after": after,
    }
