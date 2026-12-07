"""保留部署量測的延遲與系統負載樣本。"""
from statistics import mean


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


def load_summary(before, during, after):
    return {
        "before": before,
        "during": list(during),
        "during_mean": mean(during) if during else None,
        "during_max": max(during) if during else None,
        "after": after,
    }
