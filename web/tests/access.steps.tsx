// The access page drawn in jsdom from the view the engine embeds (GET /access's data block).
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect } from "vitest";
import { After, Given, Then, When } from "quickpickle";
import { AccessPage, type AccessView, type Change, type Opened } from "../src/AccessPage";
import { Refused } from "../src/api";

type World = { access: AccessView; asked: string[]; refusal?: Refused };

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
  const propose = async (change: Change & { blob: string }): Promise<Opened> => {
    world.asked.push(JSON.stringify(change));
    if (world.refusal) throw world.refusal;
    const title =
      change.change === "join" ? `access: put ${change.address} in ${change.set}` : `access: ${change.change}`;
    return { number: 12, url: "https://github.com/o/r/pull/12", branch: "access/x", title };
  };
  render(<AccessPage view={world.access} propose={propose} />);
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

After(async () => {
  cleanup();
});
