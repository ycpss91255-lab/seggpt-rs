#!/usr/bin/env bash
set -euo pipefail

recipe=$(realpath "$(dirname "$0")/../justfile")
command=$(just -f "$recipe" --dry-run api-model semantic 8 2>&1)
if [[ "$command" != *'golden.py" --model semantic --n 8' ]]; then
    printf 'api-model 展開時應將模式與 N 帶入命令：%s\n' "$command" >&2
    exit 1
fi
