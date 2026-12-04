"""串流讀取 Orin 時脈、風扇、溫度及 thermal cooling state。"""

import json
from pathlib import Path
from time import time

from jtop import jtop


def main():
    cooling = {
        path.read_text().strip(): path.with_name("cur_state")
        for path in Path("/sys/class/thermal").glob("cooling_device*/type")
        if path.with_name("cur_state").is_file()
    }
    with jtop(interval=0.5) as jetson:
        while jetson.ok():
            fans = dict(jetson.fan)
            cpu = [core.get("freq", {}).get("cur") for core in jetson.cpu["cpu"]]
            gpu = [item.get("freq", {}).get("cur") for item in dict(jetson.gpu).values()]
            print(json.dumps({
                "time": time(),
                "cpu_mhz": [value / 1000 for value in cpu if value is not None],
                "gpu_mhz": [value / 1000 for value in gpu if value is not None],
                "emc_mhz": dict(jetson.memory).get("EMC", {}).get("cur", 0) / 1000,
                "fan_pwm_percent": [speed for fan in fans.values() for speed in fan["speed"]],
                "fan_rpm": [rpm for fan in fans.values() for rpm in fan.get("rpm", [])],
                "temperature_c": {name: reading["temp"] if reading["online"] else None
                                  for name, reading in jetson.temperature.items()},
                "cooling_state": {name: int(path.read_text()) for name, path in cooling.items()},
            }), flush=True)


if __name__ == "__main__":
    main()
