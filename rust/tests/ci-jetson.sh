#!/usr/bin/env bash
set -euo pipefail

ci_script=$(realpath "$(dirname "$0")/../ci-check.sh")
scratch=$(mktemp -d)
trap 'rm -r "$scratch"' EXIT
mkdir "$scratch/bin"
export CI_COMMAND_LOG="$scratch/commands"
cat > "$scratch/bin/cargo" <<'STUB'
#!/bin/sh
printf '%s %s\n' "${0##*/}" "$*" >> "$CI_COMMAND_LOG"
STUB
cp "$scratch/bin/cargo" "$scratch/bin/python3"
cp "$scratch/bin/cargo" "$scratch/bin/bash"
chmod +x "$scratch/bin/"*

PATH="$scratch/bin:$PATH" /bin/bash "$ci_script"
for command in \
    'python3 -m unittest discover -s ../jetson' \
    'bash ../jetson/test_ack.sh' \
    'bash ../jetson/test_prebuilt.sh' \
    'bash ../tests/ort-api.sh'
do
    if ! grep -Fxq "$command" "$CI_COMMAND_LOG"; then
        printf 'CI 未執行 %s\n' "$command" >&2
        exit 1
    fi
done
