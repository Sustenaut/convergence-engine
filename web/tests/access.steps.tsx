// The access page drawn in jsdom from the view the engine embeds (GET /access's data block).
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect } from "vitest";
import { After, Given, Then, When } from "quickpickle";
import { AccessPage, type AccessView, type Change, type Opened } from "../src/AccessPage";
import { Refused } from "../src/api";

type World = {
  access: AccessView;
  asked: string[];
  removed: string[];
  restored: string[];
  resent: string[];
  refusal?: Refused;
  removeRefusal?: Refused;
  already?: number;
};

const NOW = Date.parse("2026-12-09T20:10:00Z");

const config = (people: AccessView["people"]): AccessView => ({
  repository: "Sustenaut/release-state",
  controllers: ["owner@example.eu"],
  people,
  sets: [...new Set((people ?? []).flatMap((p) => p.sets))].sort((a, b) => a.localeCompare(b)),
  permissions: ["sustenaut.eu/data", "sustenaut.eu/docs"],
  blob: "b10b",
  commit: "c0ffee0000000000000000000000000000000000",
  described: { data: "Explore the datasets" },
  check: { state: "ready", summary: "the realm team holds the access config", lines: [], checked_at: "2026-12-09T08:00:00Z", fix: "" },
});

Given(
  "the access config gives {word} the sets {string} and {word} the set {string}",
  (world: World, a: string, aSets: string, b: string, bSet: string) => {
    world.access = config([
      { address: a, sets: aSets.split(", ") },
      { address: b, sets: [bSet] },
    ]);
  },
);

Given("the converger's last check was {string}, saying {string}", (world: World, state: string, line: string) => {
  world.access.check = { ...world.access.check!, state, summary: "1 difference", lines: [line] };
});

Given("the engine could not read the access config: {string}", (world: World, why: string) => {
  world.access = { repository: "Sustenaut/release-state", problem: why };
});

Given("I may propose", (world: World) => {
  world.access.viewer = { address: "owner@example.eu", may_propose: true, why: "" };
});

Given("I may not propose, because {string}", (world: World, why: string) => {
  world.access.viewer = { address: "anna@example.org", may_propose: false, why };
});

Given("the engine refuses proposals, saying {string} and {string}", (world: World, said: string, line: string) => {
  world.refusal = new Refused(said, [line]);
});

Given("the open proposal #{int} takes {word} out of {word}", (world: World, n: number, address: string, set: string) => {
  const change: Change = { change: "leave", address, set };
  world.access.pending = [
    ...(world.access.pending ?? []),
    { number: n, url: `https://github.com/o/r/pull/${n}`, title: `access: take ${address} out of ${set}`, change },
  ];
});

Given("the open proposal #{int} adds {word} in {word}", (world: World, n: number, address: string, set: string) => {
  const change: Change = { change: "add-person", address, sets: [set] };
  world.access.pending = [
    ...(world.access.pending ?? []),
    { number: n, url: `https://github.com/o/r/pull/${n}`, title: `access: add ${address} in ${set}`, change },
  ];
});

When("the access page is drawn", (world: World) => {
  world.asked = [];
  world.removed = [];
  world.restored = [];
  world.resent = [];
  const remove = async (address: string) => {
    if (world.removeRefusal) throw world.removeRefusal;
    world.removed.push(address);
    return { id: "r1", run: "/runs/r1" };
  };
  const restore = async (address: string) => {
    if (world.removeRefusal) throw world.removeRefusal;
    world.restored.push(address);
    return { id: "r2", run: "/runs/r2" };
  };
  const resend = async (address: string) => {
    if (world.removeRefusal) throw world.removeRefusal;
    world.resent.push(address);
    return { id: "r3", run: "/runs/r3" };
  };
  const propose = async (change: Change & { blob: string }): Promise<Opened> => {
    world.asked.push(JSON.stringify(change));
    if (world.refusal) throw world.refusal;
    if (world.already)
      return { number: world.already, url: "https://github.com/o/r/pull/9", branch: "", title: "access: remove", already: true };
    const title =
      change.change === "join" ? `access: put ${change.address} in ${change.set}` : `access: ${change.change}`;
    return { number: 12, url: "https://github.com/o/r/pull/12", branch: "access/x", title };
  };
  render(
    <AccessPage view={world.access} propose={propose} remove={remove} restore={restore} resend={resend} now={() => NOW} />,
  );
});

When("I press {string}", async (_w: World, name: string) => {
  await userEvent.click(screen.getByRole("button", { name: new RegExp(`^${name}`) }));
});

When(
  "I type {string} as {string}, tick {string} and press {string}",
  async (_w: World, text: string, label: string, box: string, button: string) => {
    await userEvent.type(screen.getByLabelText(label), text);
    await userEvent.click(screen.getByRole("checkbox", { name: box }));
    await userEvent.click(screen.getByRole("button", { name: button }));
  },
);

When("I type {string} as {string} and press {string}", async (_w: World, text: string, label: string, button: string) => {
  await userEvent.type(screen.getByLabelText(label), text);
  await userEvent.click(screen.getByRole("button", { name: button }));
});

Then("the engine was asked to propose {string}", (world: World, change: string) => {
  expect(world.asked).toContain(change);
});

Then("the row {string} reads {string}, {string}", (_w: World, name: string, a: string, b: string) => {
  const row = screen.getByRole("rowheader", { name }).closest("tr")!;
  expect(within(row).getAllByRole("cell").map((c) => c.textContent)).toEqual([a, b]);
});

Then("the page shows {string}", async (_w: World, text: string) => {
  expect(await screen.findByText(text, { exact: false })).toBeTruthy();
});

Then("the page shows the controller {string}", (_w: World, who: string) => {
  expect(screen.getByText(who)).toBeTruthy();
});

Then("nothing on the page can be pressed", () => {
  expect(screen.queryAllByRole("button")).toEqual([]);
});

Then("there is no table", () => {
  expect(screen.queryByRole("table")).toBeNull();
});

Given("I may remove people", (world: World) => {
  world.access.viewer = { address: "owner@example.eu", may_propose: false, why: "", may_remove: true };
});

Given("the engine refuses removals, saying {string}", (world: World, said: string) => {
  world.removeRefusal = new Refused(said);
});

Given("the engine answers that removal is already pull request #{int}", (world: World, n: number) => {
  world.already = n;
});

Given("the converger's last check found {word} switched off", (world: World, address: string) => {
  world.access.switched_off = [address];
});

const done = (at: string) => ({
  run: "/runs/r1",
  state: "done",
  ended: true,
  why: "",
  started_at: at,
  switched_off_at: at,
  deleted_on: "2027-01-08",
});

Given(
  "{word}'s removal ended {string}, switched off {string}, with pull request #{int}",
  (world: World, address: string, _state: string, at: string, n: number) => {
    world.access.removals = { [address]: { ...done(at), pull: { number: n, url: `https://github.com/o/r/pull/${n}` } } };
  },
);

Given(
  "{word}'s removal ended {string}, switched off {string}, its pull request refused: {string}",
  (world: World, address: string, _state: string, at: string, error: string) => {
    world.access.removals = { [address]: { ...done(at), pull: { error } } };
  },
);

Given(
  "{word}'s removal ended {string}, switched off {string}, its pull request unknown",
  (world: World, address: string, _state: string, at: string) => {
    world.access.removals = { [address]: done(at) };
  },
);

Given("the open proposal #{int} removes {word}", (world: World, n: number, address: string) => {
  const change: Change = { change: "remove", address };
  world.access.pending = [
    ...(world.access.pending ?? []),
    { number: n, url: `https://github.com/o/r/pull/${n}`, title: `access: remove ${address}`, change },
  ];
});

Given("{word}'s removal ended {string}, saying {string}", (world: World, address: string, state: string, why: string) => {
  world.access.removals = {
    [address]: { run: "/runs/r1", state, ended: true, why, started_at: "2026-12-09T20:00:00Z" },
  };
});

Given("{word}'s removal started {int} minutes ago and still runs", (world: World, address: string, minutes: number) => {
  world.access.removals = {
    [address]: {
      run: "/runs/r1",
      state: "running",
      ended: false,
      why: "",
      started_at: new Date(NOW - minutes * 60_000).toISOString(),
    },
  };
});

async function openAndType(summary: string, typed: string) {
  const opened = screen.getByText(summary);
  await userEvent.click(opened);
  const box = (opened.closest("details") as HTMLElement | null) ?? document.body;
  await userEvent.type(within(box).getByLabelText(new RegExp(`^Type`)), typed);
}

When(
  "I choose {string} as {string}, open {string}, type {string} and press {string}",
  async (_w: World, choice: string, label: string, summary: string, typed: string, button: string) => {
    await userEvent.selectOptions(screen.getByLabelText(label), choice);
    await openAndType(summary, typed);
    await userEvent.click(screen.getByRole("button", { name: button }));
  },
);

When("I open {string}, type {string} and press {string}", async (_w: World, summary: string, typed: string, button: string) => {
  await openAndType(summary, typed);
  await userEvent.click(screen.getByRole("button", { name: button }));
});

When("I open {string} and type {string}", async (_w: World, summary: string, typed: string) => {
  await openAndType(summary, typed);
});

Then("{string} cannot be pressed", (_w: World, name: string) => {
  expect((screen.getByRole("button", { name }) as HTMLButtonElement).disabled).toBe(true);
});

Then("the engine was asked to remove {string}", (world: World, address: string) => {
  expect(world.removed).toEqual([address]);
});

Given(
  "{word}'s removal ended {string}, switched off {string}, deleted on {string}",
  (world: World, address: string, _state: string, at: string, day: string) => {
    world.access.removals = { [address]: { ...done(at), deleted_on: day } };
  },
);

Given("{word}'s removal recorded the sets {string}", (world: World, address: string, sets: string) => {
  const r = world.access.removals?.[address];
  if (r) r.sets = sets.split(", ");
});

Given("{word} was put back, with pull request #{int}", (world: World, address: string, n: number) => {
  world.access.removals = {
    [address]: {
      kind: "restore",
      run: "/runs/r2",
      state: "done",
      ended: true,
      why: "",
      started_at: "2026-12-09T20:05:00Z",
      put_back_at: "2026-12-09T20:06:00Z",
      pull: { number: n, url: `https://github.com/o/r/pull/${n}` },
    },
  };
});

Given("{word} was put back, its pull request refused: {string}", (world: World, address: string, error: string) => {
  world.access.removals = {
    [address]: {
      kind: "restore",
      run: "/runs/r2",
      state: "done",
      ended: true,
      why: "",
      started_at: "2026-12-09T20:05:00Z",
      put_back_at: "2026-12-09T20:06:00Z",
      pull: { error },
    },
  };
});

Given("putting {word} back ended {string}, saying {string}", (world: World, address: string, state: string, why: string) => {
  world.access.removals = {
    [address]: { kind: "restore", run: "/runs/r2", state, ended: true, why, started_at: "2026-12-09T20:05:00Z" },
  };
});

Given("putting {word} back still runs", (world: World, address: string) => {
  world.access.removals = {
    [address]: { kind: "restore", run: "/runs/r2", state: "running", ended: false, why: "", started_at: "2026-12-09T20:05:00Z" },
  };
});

Given("{word}'s invitation was last sent again by a run that ended {string}", (world: World, address: string, state: string) => {
  world.access.resends = {
    [address]: { kind: "resend", run: "/runs/r3", state, ended: true, why: "", started_at: "2026-12-09T20:05:00Z" },
  };
});

Given("{word}'s invitation is being sent again", (world: World, address: string) => {
  world.access.resends = {
    [address]: { kind: "resend", run: "/runs/r3", state: "running", ended: false, why: "", started_at: "2026-12-09T20:05:00Z" },
  };
});

When("I choose {string} as {string} and press {string}", async (_w: World, choice: string, label: string, button: string) => {
  await userEvent.selectOptions(screen.getByLabelText(label), choice);
  await userEvent.click(screen.getByRole("button", { name: button }));
});

Then("the engine was asked to put back {string}", (world: World, address: string) => {
  expect(world.restored).toEqual([address]);
});

Then("the engine was asked to send {string} the invitation again", (world: World, address: string) => {
  expect(world.resent).toEqual([address]);
});

Then("the page has no {string}", (_w: World, text: string) => {
  expect(screen.queryByText(text)).toBeNull();
});

After(async () => {
  cleanup();
});
