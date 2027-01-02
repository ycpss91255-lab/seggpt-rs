"""檢查舊版冒煙紀錄，避免失敗的格被完成標記掩蓋。"""

from pathlib import Path
import sys


def complete(path):
    if not path.is_file():
        return False
    lines = path.read_bytes().splitlines()
    return (b"SMOKE_DONE" in lines and b"SMOKE_FAILED" not in lines
            and b"runner exit=0" in lines and b"maps exit=0" in lines
            and not any(b"failed" in line.lower().split() for line in lines))


if __name__ == "__main__":
    sys.exit(0 if complete(Path(sys.argv[1])) else 1)
