import argparse
import json
import time
from http.client import HTTPException
from pathlib import Path
from urllib.request import Request, urlopen
from uuid import uuid4


def wait_ready(url, timeout):
    deadline = time.monotonic() + timeout
    last = "no response"
    while (remaining := deadline - time.monotonic()) > 0:
        try:
            with urlopen(url + "/healthz", timeout=min(2, remaining)) as response:
                last = json.load(response)
                if response.status == 200 and last == {"status": "ok"}:
                    return
        except (OSError, HTTPException, ValueError) as error:
            last = error
        time.sleep(0.25)
    raise TimeoutError(f"/healthz timed out after {timeout}s ({last})")


def infer(url, directory):
    boundary = uuid4().hex
    body = bytearray()
    for field, name in (("target", "target.png"), ("refs", "ref.png"), ("masks", "ref_mask.png")):
        body.extend((
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{field}"; filename="{name}"\r\n'
            "Content-Type: image/png\r\n\r\n"
        ).encode())
        body.extend((directory / name).read_bytes())
        body.extend(b"\r\n")
    body.extend(f"--{boundary}--\r\n".encode())
    headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
    with urlopen(Request(url + "/infer", data=body, headers=headers), timeout=60) as response:
        return json.load(response)


def measure(result, box):
    channels, height, width = result["shape"]
    mask = result["mask"]
    if not all(type(n) is int and n > 0 for n in (channels, height, width)):
        raise ValueError("invalid shape")
    if not isinstance(mask, list) or len(mask) != channels * height * width:
        raise ValueError("mask length does not match shape")
    if not all(type(pixel) is bool for pixel in mask):
        raise ValueError("mask must contain booleans")

    x0, y0, x1, y1 = box
    left, top, right, bottom = width, height, 0, 0
    count = outside = 0
    for index, pixel in enumerate(mask):
        if pixel:
            x, y = index % width, (index // width) % height
            left, top = min(left, x), min(top, y)
            right, bottom = max(right, x + 1), max(bottom, y + 1)
            count += 1
            if not (x0 <= x < x1 and y0 <= y < y1):
                outside += 1
    return {
        "shape": result["shape"],
        "class_id": result["class_id"],
        "foreground_pixels": count,
        "bbox": [left, top, right, bottom] if count else [],
        "outside_box_pixels": outside,
    }


def matches(actual, expected, tolerance):
    if isinstance(expected, list):
        return (
            isinstance(actual, list)
            and len(actual) == len(expected)
            and all(matches(a, e, tolerance) for a, e in zip(actual, expected))
        )
    return type(actual) is type(expected) is int and abs(actual - expected) <= tolerance


def check(url, directory, timeout):
    expected = json.loads((directory / "expected.json").read_text())
    wait_ready(url, timeout)
    actual = measure(infer(url, directory), expected["bbox"])
    passed = True
    for key, value in actual.items():
        target = expected[key]
        tolerance = expected["tolerance"][key]
        ok = matches(value, target, tolerance)
        print(f"{key} {value}／{target}／{tolerance}", "PASS" if ok else "FAIL")
        passed &= ok
    return passed


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("url")
    parser.add_argument("directory", type=Path)
    parser.add_argument("--health-timeout", type=int, default=30)
    args = parser.parse_args()
    try:
        passed = check(args.url.rstrip("/"), args.directory, args.health_timeout)
    except (OSError, HTTPException, ValueError, KeyError, TypeError) as error:
        print(f"E2E error: {error}")
        passed = False
    print("E2E PASS" if passed else "E2E FAIL")
    raise SystemExit(0 if passed else 1)
