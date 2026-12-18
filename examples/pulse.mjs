import { setTimeout as sleep } from "node:timers/promises";
import { serve } from "@pcs/plugin-sdk";

// Simulated ticks are local. A grant can extend time but cannot change this
// controller's single supported instruction.
await serve({
  async execute(session) {
    const { steps = 3 } = session.args;
    if (session.action !== "run" || !session.continuous || !Number.isInteger(steps) ||
        steps < 1 || steps > 10 || Object.keys(session.args).some(key => key !== "steps"))
      throw Error("invalid pulse request");
    for (let i = 1; i <= steps * 10; i++) {
      await sleep(10, undefined, { signal: session.signal });
      session.check();
      if (i % 10 === 0 && (await session.boundary(i) !== "running" || session.revision !== 1))
        throw Error("pulse cannot redirect");
    }
    return { simulated_ticks: steps * 10 };
  },
});
