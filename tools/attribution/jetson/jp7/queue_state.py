"""JP7 佇列的建置、冒煙與續跑狀態。"""
from datetime import datetime, timezone
import os
from pathlib import Path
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


if __name__ == "__main__":
    if sys.argv[1] != "prepare":
        raise SystemExit("需要 prepare")
    prepare(Path.cwd(), Path(sys.argv[2]), Path(sys.argv[3]))
