"""Package with pack --sdk. Counts initializations, not completed goals or visits."""

from pcs_sdk import Context, Plugin, Task


class Counter(Plugin):
    async def activate(self, ctx: Context):
        self.count = 1
        self.first = False
        if ctx.storage:
            snapshot = await ctx.load()
            previous = snapshot["value"]
            if previous is not None:
                self.count += previous["count"]
            await ctx.save(snapshot["revision"], {"count": self.count})
            self.first = snapshot["revision"] == 0

    async def sense(self, ctx: Context):
        # Opt in to a single observation. A restart never resends the signal.
        if self.first and ctx.settings.get("announce") is True:
            await ctx.observe("本地计数器已首次初始化。")

    async def execute(self, ctx: Context, task: Task):
        if task.action != "read" or task.args != {} or task.continuous:
            raise ValueError("expected read with no arguments")
        task.check()
        return {"count": self.count, "persistent": ctx.storage}


if __name__ == "__main__":
    Counter().run()
