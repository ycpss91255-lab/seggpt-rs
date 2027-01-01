"""實機對照的程序排程與統計邊界。"""

from rust.jetson.deployment_summary import percentile


PHASES = ("preprocess_ms", "session_ms", "postprocess_ms")


def plan():
    runs = []
    for ep in ("cuda", "tensorrt"):
        for n in (1, 2, 4, 8):
            # 偶數對，先後順序各半（#46 審查 m4）。
            for mode, pairs in (("warm", 4), ("cold", 6)):
                for pair in range(1, pairs + 1):
                    languages = ("python", "rust") if pair % 2 else ("rust", "python")
                    runs.extend((ep, n, mode, pair, language) for language in languages)
    runs.extend((ep, 1, "sustain", 1, language)
                for ep in ("cuda", "tensorrt") for language in ("python", "rust"))
    return runs


def latencies(samples):
    columns = {phase: [sample[phase] for sample in samples] for phase in PHASES}
    columns["end_to_end_ms"] = [sum(sample[phase] for phase in PHASES) for sample in samples]
    return {
        phase: {f"p{p}": percentile(sorted(values), p / 100) for p in (50, 90, 99)}
        for phase, values in columns.items()
    }
