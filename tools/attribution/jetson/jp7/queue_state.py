"""JP7 佇列的建置、冒煙與續跑狀態。"""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

from tools.attribution.jetson.jp7.smoke_status import complete


def head(repo):
    return subprocess.check_output(["git", "-C", repo, "rev-parse", "--verify", "HEAD"], text=True).strip()


def matches(path, value):
    return path.is_file() and path.read_text().strip() == value


def publish(path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(value + "\n")
    temporary.replace(path)


def built(release, revision):
    source = release / "seggpt_rs.source"
    return (source.is_file() and source.read_text().splitlines()[:1] == [revision]
            and all(os.access(release / binary, os.X_OK) for binary in ("seggpt_rs", "seggpt-http")))


def prepare(repo, ws, output):
    revision = head(repo)
    build = output / "build.done"
    release = ws / "cache/target-round2/release"
    env = dict(os.environ, SEGGPT_JETSON_WORKSPACE=str(ws))
    rebuild = not (matches(build, revision) and built(release, revision))
    if rebuild:
        build.unlink(missing_ok=True)
        with (output / "build.log").open("w") as log:
            subprocess.run([repo / "tools/attribution/stages/jetson/build.sh"], env=env,
                           stdout=log, stderr=subprocess.STDOUT, check=True)
        if head(repo) != revision or not built(release, revision):
            raise RuntimeError("建置期間版本變更或 Rust 執行檔不完整")
        publish(build, revision)

    smoke = output / "smoke"
    marker = smoke / "commit"
    log = smoke / "runner.log"
    if not rebuild and matches(marker, revision) and complete(log):
        return
    if smoke.exists():
        archive = output / "smoke-archive"
        archive.mkdir(exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
        smoke.rename(archive / stamp)
    subprocess.run([repo / "tools/attribution/jetson/jp7/smoke.sh", smoke], check=True, env=env)
    if head(repo) != revision or not complete(log):
        raise RuntimeError("冒煙期間版本變更或驗證未通過")
    publish(marker, revision)


def b1(repo, ws, output, image, groups, args, name, control):
    revision = head(repo)
    release = ws / "cache/target-round2/release"
    if not matches(output / "build.done", revision) or not built(release, revision):
        raise RuntimeError("B1 執行檔版本不符")
    digest = hashlib.sha256((release / "seggpt_rs").read_bytes()).hexdigest()
    common = [revision, digest, image, groups, args]
    if name == "prewarm" and not matches(output / "main-ref/signature", json.dumps(common + [""])):
        raise RuntimeError("B1 基準組與對照組設定不符")
    directory = output / name
    signature = json.dumps(common + [control])
    if directory.exists() and not matches(directory / "signature", signature):
        archive = output / "b1-archive"
        archive.mkdir(exist_ok=True)
        directory.rename(archive / (name + datetime.now(timezone.utc).strftime("-%Y%m%dT%H%M%S.%fZ")))
    directory.mkdir(exist_ok=True)
    publish(directory / "signature", signature)


STAGES = (
    ("a1-m3", "a1-m3"),
    ("a6", "a6"),
    ("m7", "m7"),
    ("m6", "m6"),
    ("m1-fixed-concurrency", "m1", "--mode", "fixed-concurrency"),
    ("m1-fixed-rate", "m1", "--mode", "fixed-rate"),
    ("m4", "m4"),
)


def round2(repo, output):
    results = output / "round2"
    state = results / ".queue"
    state.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, SEGGPT_ROUND2_RESULTS=str(results))
    # 各 stage 自行逐格取得量測鎖，外層不持鎖。中斷後沿用各工具的逐格續跑。
    for name, script, *args in STAGES:
        marker = state / f"{name}.done"
        signature = shlex.join([script, *args])
        if matches(marker, signature):
            print(f"round2 {name} skip", flush=True)
            continue
        marker.unlink(missing_ok=True)
        print(f"round2 {name} start", flush=True)
        with (state / f"{name}.log").open("a") as log:
            subprocess.run([repo / f"tools/attribution/stages/jetson/{script}.sh", *args],
                           env=env, stdout=log, stderr=subprocess.STDOUT, check=True)
        publish(marker, signature)
        print(f"round2 {name} done", flush=True)


if __name__ == "__main__":
    if sys.argv[1] == "prepare":
        prepare(Path.cwd(), Path(sys.argv[2]), Path(sys.argv[3]))
    elif sys.argv[1] == "b1":
        b1(Path.cwd(), Path(sys.argv[2]), Path(sys.argv[3]), *sys.argv[4:])
    elif sys.argv[1] == "round2":
        round2(Path.cwd(), Path(sys.argv[2]))
    else:
        raise SystemExit("需要 prepare 或 round2")
