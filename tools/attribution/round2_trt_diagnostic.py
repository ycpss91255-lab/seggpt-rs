"""Profile standalone TensorRT EPContext diagnostics outside the timing matrix."""
import argparse
import json
import os
from pathlib import Path
import subprocess

def plan():
    from tools.attribution import desktop

    return [desktop.Run(language, "tensorrt-context", n, 0)
            for n, languages in ((1, ("python", "rust")), (8, ("rust", "python")))
            for language in languages]


def command(step, data, models, contexts, output, binary):
    from tools.attribution import desktop

    args = desktop.command(step, data, models, contexts, output,
                           nice=True, timed=True, rust_binary=binary)
    args[2:2] = ["--label", "seggpt.local=i31", "-e", "SEGGPT_ORT_PROFILE_PREFIX=/output/ort-profile"]
    args[args.index("--samples") + 1] = "10"
    if step.language == "python":
        script = Path(__file__).resolve()
        args[2:2] = ["-v", f"{script.parent}:/round2:ro"]
        module = args.index("-m")
        args[module:module + 2] = ["/round2/round2_trt_diagnostic.py", "--worker"]
    return args


def python_worker():
    import atexit
    import sys
    from tools.attribution import inference

    create = inference.create_session

    def profiled_session(ort, path, providers, options):
        options.enable_profiling = True
        options.profile_file_prefix = os.environ["SEGGPT_ORT_PROFILE_PREFIX"]
        options.log_severity_level = 1
        cache = os.getenv("SEGGPT_I31_AUDIT_CACHE")
        if cache:
            providers = [("TensorrtExecutionProvider", {
                "trt_engine_cache_enable": "1",
                "trt_engine_cache_path": cache,
                "trt_engine_cache_prefix": "seggpt_n1",
                "trt_fp16_enable": "0",
                "trt_detailed_build_log": "1",
            }), *providers[1:]]
        session = create(ort, path, providers, options)
        print("ORT provider options:", json.dumps(session.get_provider_options()), flush=True)
        atexit.register(session.end_profiling)
        return session

    inference.create_session = profiled_session
    sys.argv.remove("--worker")
    inference.main()


def main():
    import sys
    if "--worker" in sys.argv:
        python_worker()
        return
    from tools.attribution import desktop, round2_ort_profile

    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("data", "models", "contexts", "output", "rust-binary"):
        parser.add_argument(f"--{name}", required=True, type=lambda path: Path(path).resolve())
    args = parser.parse_args()
    with desktop.desktop_lock():
        for step in plan():
            target = args.output / step.name
            if any(path.is_file() for path in args.output.glob(f"{target.name}*/profile-summary.json")):
                continue
            destination = target
            attempt = 0
            while destination.exists():
                attempt += 1
                destination = target.with_name(f"{target.name}-attempt-{attempt}")
            destination.mkdir(parents=True)
            desktop.wait_for_host(6, max_load=2, quiet_seconds=60)
            with (destination / "container.log").open("w") as log:
                subprocess.run(
                    command(step, args.data, args.models, args.contexts, destination, args.rust_binary),
                    stdout=log, stderr=subprocess.STDOUT, check=True, timeout=600,
                )
            profile, = destination.glob("ort-profile*.json")
            result = round2_ort_profile.summarize(json.loads(profile.read_text()))
            desktop.write_json(destination / "profile-summary.json", result)


if __name__ == "__main__":
    main()
