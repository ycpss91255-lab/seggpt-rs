"""Extract observed execution providers and transfer timings from ORT traces."""
import argparse
import json
from collections import defaultdict
from pathlib import Path


def summarize(events):
    assignments = defaultdict(set)
    copies = defaultdict(list)
    session = defaultdict(list)
    for event in events:
        category = event.get("cat")
        name = event.get("name", "")
        args = event.get("args") or {}
        provider = args.get("provider")
        duration = event.get("dur")
        if category == "Session" and duration is not None:
            session[name].append(duration)
        if category != "Node" or not provider or not name.endswith("_kernel_time"):
            continue
        assignments[name.removesuffix("_kernel_time")].add(provider)
        operation = args.get("op_name", "")
        if operation.startswith("Memcpy") and duration is not None:
            copies[operation].append(duration)
    if not assignments:
        raise ValueError("profile contains no node execution with provider evidence")
    return {
        "assignments": {name: sorted(providers) for name, providers in sorted(assignments.items())},
        "copies_us": dict(copies),
        "session_us": dict(session),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", type=Path)
    args = parser.parse_args()
    print(json.dumps(summarize(json.loads(args.profile.read_text())), indent=2))


if __name__ == "__main__":
    main()
