import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "inventory.sh"


class InventoryTest(unittest.TestCase):
    def test_records_image_sizes_and_layers_for_both_images(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            docker = root / "docker"
            docker.write_text("""#!/bin/sh
case "$1 $2" in
  "image inspect") printf '[{"Id":"%s","Size":1234}]\n' "$3" ;;
  "image history")
    [ "$3 $4 $5" = '--no-trunc --format {{json .}}' ] || exit 3
    printf '{"CreatedBy":"COPY native","Size":"1.2GB"}\n'
    ;;
  *) exit 2 ;;
esac
""")
            docker.chmod(0o755)
            output = root / "output"
            result = subprocess.run(
                ["bash", SCRIPT, output],
                env={**os.environ, "PATH": f"{root}:{os.environ['PATH']}"},
                capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            for implementation in ("python", "rust"):
                self.assertEqual(
                    json.loads((output / f"{implementation}-image.json").read_text()),
                    [{"Id": f"seggpt-remote-i31:{implementation}", "Size": 1234}],
                )
                self.assertEqual(
                    json.loads((output / f"{implementation}-layers.jsonl").read_text()),
                    {"CreatedBy": "COPY native", "Size": "1.2GB"},
                )
