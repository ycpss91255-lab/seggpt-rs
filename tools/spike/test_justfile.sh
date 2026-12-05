#!/usr/bin/env bash
set -euo pipefail

source_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
if ! awk '
    { instruction = instruction $0 }
    sub(/\\$/, " ", instruction) { next }
    {
        if (instruction ~ /^RUN[[:space:]]+pip install([[:space:]]|$)/ &&
            tolower(instruction) ~ /[[:space:]"]pillow([[:space:]"<>=!~]|$)/)
            found = 1
        instruction = ""
    }
    END { exit !found }
' "$source_dir/Dockerfile"; then
    echo '斷言失敗：make_testset.py 匯入 PIL，tools/spike/Dockerfile 的 pip 安裝清單須包含 Pillow。' >&2
    exit 1
fi

workspace=${SEGGPT_WORKSPACE:-$(cd "$source_dir/../../../.." && pwd)}
mkdir -p "$workspace/.cache"
scratch=$(mktemp -d "$workspace/.cache/onnx-just-test.XXXXXX")
trap 'rm -rf -- "$scratch"' EXIT

checkout="$scratch/merged checkout"
mkdir -p "$checkout/tools/spike"
cp "$source_dir/justfile" "$checkout/tools/spike/justfile"
printf 'import "merged checkout/tools/spike/justfile"\n' > "$scratch/justfile"

direct=$(SEGGPT_WORKSPACE="$workspace" just --justfile "$checkout/tools/spike/justfile" --evaluate i35_container 2>&1)
imported=$(SEGGPT_WORKSPACE="$workspace" just --justfile "$scratch/justfile" --evaluate i35_container 2>&1)
relative=$(realpath --relative-to="$workspace" "$checkout")
expected_path="/ws/$relative"
[[ "$direct" == "$imported" ]] || { echo "直接執行與匯入的 recipe 不一致"; exit 1; }
[[ "$direct" == *"-w \"$expected_path\""* ]] || { echo "容器 checkout 路徑錯誤：$direct"; exit 1; }
[[ "$direct" == *"PYTHONPATH=$expected_path/tools/onnx_export"\"* ]]
[[ "$direct" != *i35-pytest* ]]

mkdir -p "$scratch/data/testset"
for relative_checkout in src .worktree/checkout; do
    checkout="$scratch/$relative_checkout"
    mkdir -p "$checkout/tools/spike"
    cp "$source_dir/justfile" "$checkout/tools/spike/justfile"
    container=$(env -u SEGGPT_WORKSPACE just --justfile "$checkout/tools/spike/justfile" --evaluate i35_container)
    expected_path="/ws/$relative_checkout"
    [[ "$container" == *"-v \"$scratch:/ws\" -w \"$expected_path\""* ]] || {
        echo "工作區或容器 checkout 路徑錯誤：$container"
        exit 1
    }
done
