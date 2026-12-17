"""A data pipeline. Enable one port per process. No process selects its peers."""
import math
from pcs_sdk import Context, Plugin, Task


class Meter(Plugin):
    async def execute(self, ctx: Context, task: Task):
        task.check()
        if task.continuous:
            raise ValueError("discrete ports only")
        if task.action == "tempo":
            bpm = task.args["bpm"]
            low = ctx.settings.get("minimum", 20)
            high = ctx.settings.get("maximum", 300)
            if type(bpm) is not int or not 20 <= bpm <= 300 or not low <= bpm <= high:
                raise ValueError("tempo outside the calibrated range")
            return bpm
        value = task.args["input"]
        if task.action == "period" and type(value) is int and 20 <= value <= 300:
            return 60000 / value
        if task.action == "bar" and type(value) in (int, float) and math.isfinite(value) and 200 <= value <= 3000:
            return {"beat_ms": value, "bar_ms": value * 4}
        raise ValueError("invalid input")


if __name__ == "__main__":
    Meter().run()
