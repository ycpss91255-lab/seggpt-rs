"""實機對照的程序排程與統計邊界。"""

from rust.jetson.deployment_summary import percentile


LONG_SAMPLES = 1000
PHASES = ("preprocess_ms", "session_ms", "postprocess_ms")


def pair_count(value):
    count = int(value)
    if count <= 0 or count % 2:
        raise ValueError("配對數必須是正偶數")
    return count


def plan(warm_pairs=4, cold_pairs=6, long_pairs=None):
    warm_pairs = pair_count(warm_pairs)
    cold_pairs = pair_count(cold_pairs)
    modes = [("warm", warm_pairs), ("cold", cold_pairs)]
    if long_pairs is not None:
        modes.append(("long", pair_count(long_pairs)))
    runs = []
    for ep in ("cuda", "tensorrt"):
        for n in (1, 2, 4, 8):
            # 偶數對，先後順序各半（#46 審查 m4）。
            for mode, pairs in modes:
                for pair in range(1, pairs + 1):
                    languages = ("python", "rust") if pair % 2 else ("rust", "python")
                    runs.extend((ep, n, mode, pair, language) for language in languages)
    runs.extend((ep, 1, "sustain", 1, language)
                for ep in ("cuda", "tensorrt") for language in ("python", "rust"))
    return runs


def latencies(samples, *, long_run=False):
    percentiles = (50, 90, 99, 99.9) if long_run else (50, 90, 99)
    columns = {phase: [sample[phase] for sample in samples] for phase in PHASES}
    columns["end_to_end_ms"] = [sum(sample[phase] for phase in PHASES) for sample in samples]
    result = {}
    for phase, values in columns.items():
        ordered = sorted(values)
        result[phase] = {f"p{p}": percentile(ordered, p / 100) for p in percentiles}
    return result
