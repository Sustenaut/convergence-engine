// The access page drawn in jsdom from the view the engine embeds (GET /access's data block).
import { cleanup, render, screen, within } from "@testing-library/react";
import { expect } from "vitest";
import { After, Given, Then, When } from "quickpickle";
import { AccessPage, type AccessView } from "../src/AccessPage";

type World = { access: AccessView };

const config = (people: AccessView["people"]): AccessView => ({
  repository: "Sustenaut/release-state",
  controllers: ["owner@example.eu"],
  people,
  sets: [...new Set((people ?? []).flatMap((p) => p.sets))].sort((a, b) => a.localeCompare(b)),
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

When("the access page is drawn", (world: World) => {
  render(<AccessPage view={world.access} />);
});

Then("the row {string} reads {string}, {string}", (_w: World, name: string, a: string, b: string) => {
  const row = screen.getByRole("rowheader", { name }).closest("tr")!;
  expect(within(row).getAllByRole("cell").map((c) => c.textContent)).toEqual([a, b]);
});

Then("the page shows {string}", (_w: World, text: string) => {
  expect(screen.getByText(text)).toBeTruthy();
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
