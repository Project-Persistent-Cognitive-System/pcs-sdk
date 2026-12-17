"""Send one optional observation. The receipt carries no answer from PCS."""

from pcs_sdk import Plugin


class Sensor(Plugin):
    async def sense(self, ctx):
        if ctx.settings.get("announce") is True:
            await ctx.observe("模拟传感器已就绪。")


if __name__ == "__main__":
    Sensor().run()
