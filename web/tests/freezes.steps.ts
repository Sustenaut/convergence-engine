// The freezes page's script (src/freezes.ts) on a page as the engine draws it, the engine faked at fetch.
import { expect, vi } from "vitest";
import { Given, Then, When } from "quickpickle";
import { EVERY_MS, reload, start, tick } from "../src/freezes";

type World = { doc: Document; fetcher: typeof fetch; reads: number; going: boolean; stop?: () => void; now: number };

function page(heading: string, clock: string): string {
  return `<main><h1>Freezes</h1><h2>${heading}</h2>${clock}</main>`;
}

const clockOf = (until: string) => `<p id="freeze-clock" data-until="${until}"></p>`;

function answering(world: World, answer: () => Promise<Response>) {
  world.reads = 0;
  world.fetcher = (async () => {
    world.reads += 1;
    return answer();
  }) as typeof fetch;
}

Given("a freezes page whose freeze ends at {string}", (world: World, until: string) => {
  document.body.innerHTML = page("auth is frozen: freezing", clockOf(until));
  world.doc = document;
  world.stop?.();
});

Given("the engine's page now says {string} with a clock", (world: World, heading: string) => {
  answering(world, async () => new Response(page(heading, clockOf("2026-12-22T11:05:39Z"))));
});

Given("the engine's page now says {string} and asks to be read every {int} s", (world: World, heading: string, s: number) => {
  answering(world, async () => {
    const clock = clockOf("2026-12-22T11:05:39Z").replace("></p>", ` data-every="${s}"></p>`);
    return new Response(page(heading, clock));
  });
});

Given("the engine's page now says {string} without a clock", (world: World, heading: string) => {
  answering(world, async () => new Response(page(heading, "")));
});

Given("the engine's read gets {}", (world: World, answer: string) => {
  answering(world, async () => {
    if (answer === "nothing") throw new TypeError("network");
    if (answer === "502") return new Response("bad gateway", { status: 502 });
    if (answer === "a page without main") return new Response("<p>sign in</p>");
    const redirected = new Response("<main><h2>Sign in</h2></main>");
    Object.defineProperty(redirected, "redirected", { value: true });
    return redirected;
  });
});

When("it is {string}", (world: World, now: string) => {
  tick(world.doc, Date.parse(now));
});

When("the page is read again at {string}", async (world: World, now: string) => {
  world.going = await reload(world.doc, world.fetcher, Date.parse(now));
});

When("the script starts at {string} and {int} seconds pass", async (world: World, now: string, seconds: number) => {
  vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
  world.now = Date.parse(now);
  world.stop = start(world.doc, world.fetcher, () => world.now);
  await vi.advanceTimersByTimeAsync(seconds * 1000);
  expect(seconds * 1000).toBe(EVERY_MS);
});

When("{int} more seconds pass", async (world: World, seconds: number) => {
  await vi.advanceTimersByTimeAsync(seconds * 1000);
  world.stop?.();
  vi.useRealTimers();
});

Then("the clock says {string}", (world: World, said: string) => {
  expect(world.doc.getElementById("freeze-clock")?.textContent).toBe(said);
});

Then("the page says {string}", (world: World, said: string) => {
  expect(world.doc.querySelector("main")?.textContent).toContain(said);
});

Then("it goes on reading", (world: World) => {
  expect(world.going).toBe(true);
});

Then("it stops reading", (world: World) => {
  expect(world.going).toBe(false);
});

Then("the page was read {int} time(s)", (world: World, times: number) => {
  expect(world.reads).toBe(times);
});
