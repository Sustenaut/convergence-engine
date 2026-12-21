// The Team access page and a person's page drawn in jsdom from the data the engine embeds, against
// an engine faked at the access client: each call is noted and answered from the scenario's world.
import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect } from "vitest";

// The freeze's end is shown in the reader's own time zone: these scenarios read it in UTC.
process.env.TZ = "UTC";
import { After, Given, Then, When } from "quickpickle";
import { Refused } from "../src/api";
import { PersonPage } from "../src/access/PersonPage";
import { TeamPage } from "../src/access/TeamPage";
import type { AccessClient, AccessView, ChangeView, LogEntry, PeoplePage, PersonView } from "../src/access/types";

type World = {
  access: AccessView;
  person: PersonView;
  people: PeoplePage;
  log: LogEntry[];
  calls: string[];
  url: string;
  refusal?: Refused;
  states: ChangeView[];
};

const NOW = Date.parse("2026-12-10T21:00:00Z");
const OWNER = { address: "owner@example.eu", may_propose: true, why: "", may_remove: true };
const ANNA = { address: "anna@example.org", may_propose: false, why: "Changing access needs the access-proposer permission", may_remove: false };

const HOLDS = { data: ["data-read"], docs: ["docs-review"], "access-proposer": ["access-proposer"] };

const change = (step: string, ended: boolean, extra: Partial<ChangeView> = {}): ChangeView => ({
  id: "c1",
  kind: "person",
  subject: "bob@example.org",
  asked: [{ change: "join", address: "bob@example.org", set: "docs" }],
  lines: ["put bob@example.org in the set docs"],
  by: "owner@example.eu",
  started_at: "2026-12-10T20:59:00Z",
  step,
  ended,
  said: "",
  pull: { number: 12, url: "https://github.com/o/r/pull/12", branch: "access/person-c1" },
  run: step === "fulfilling" || step === "applied" ? "/runs/f1" : "",
  cancel: {},
  history: [],
  ...extra,
});

function client(world: World): AccessClient {
  const note = (call: string) => world.calls.push(call);
  return {
    people: async (query) => {
      note(`people ${query}`);
      return world.people;
    },
    log: async (slug) => {
      note(`log ${slug}`);
      return { entries: world.log };
    },
    change: async (body) => {
      note(`change ${JSON.stringify(body)}`);
      if (world.refusal) throw world.refusal;
      return change("opened", false, { kind: body.kind, subject: body.subject, asked: body.asked });
    },
    changeState: async (id) => {
      note(`state ${id}`);
      // A scenario that gave no states still renders lines that follow their change: answer
      // as an engine that cannot say yet, so the line keeps what it has and asks again.
      if (world.states.length === 0) throw new Error(`no state for ${id} in this scenario`);
      return world.states.length > 1 ? world.states.shift()! : world.states[0];
    },
    cancel: async (id) => {
      note(`cancel ${id}`);
      return change("opened", false, { cancel: { by: "owner@example.eu", at: "now" } });
    },
    remove: async (address) => {
      note(`remove ${address}`);
      return { id: "r1", run: "/runs/r1" };
    },
    restore: async (address) => {
      note(`restore ${address}`);
      return { id: "r2", run: "/runs/r2" };
    },
    resend: async (address) => {
      note(`resend ${address}`);
      return { id: "r3", run: "/runs/r3" };
    },
  };
}

const place = (world: World) => ({
  search: () => (world.url.includes("?") ? world.url.slice(world.url.indexOf("?")) : ""),
  replace: (url: string) => {
    world.url = url;
  },
});

const fresh = (world: World) => {
  world.calls = [];
  world.states = [];
  world.log = [];
  world.url = world.url ?? "";
};

Given("the team holds anna@example.org in data and bob@example.org in data and docs", (world: World) => {
  fresh(world);
  world.access = {
    repository: "Sustenaut/release-state",
    controllers: ["owner@example.eu"],
    people: [
      { address: "anna@example.org", sets: ["data"] },
      { address: "bob@example.org", sets: ["data", "docs"] },
    ],
    sets: ["access-proposer", "data", "docs"],
    described: { docs: "Reviewers of docs" },
    holds: HOLDS,
    permissions: ["sustenaut.eu/data-read", "sustenaut.eu/docs-review", "sustenaut.eu/data-write"],
    blob: "b10b",
    commit: "c0ffee0000000000000000000000000000000000",
    viewer: ANNA,
    check: { state: "ready", summary: "the realm team holds the access config", lines: [], checked_at: "2026-12-10T20:30:00Z", fix: "" },
    holder: null,
  };
  world.people = {
    people: [
      { address: "anna@example.org", slug: "anna[at]example[dot]org", sets: ["data"], controller: false, switched_off: false },
      { address: "bob@example.org", slug: "bob[at]example[dot]org", sets: ["data", "docs"], controller: false, switched_off: false },
      { address: "owner@example.eu", slug: "owner[at]example[dot]eu", sets: [], controller: true, switched_off: false },
    ],
    total: 3,
    page: 1,
    pages: 2,
    domains: ["example.eu", "example.org"],
    sets: ["access-proposer", "data", "docs"],
    described: { docs: "Reviewers of docs" },
    holds: HOLDS,
  };
  world.person = {
    address: "bob@example.org",
    slug: "bob[at]example[dot]org",
    controller: false,
    sets: ["data", "docs"],
    available: ["access-proposer"],
    described: { docs: "Reviewers of docs" },
    holds: HOLDS,
    switched_off: false,
    removal: null,
    resend: null,
    viewer: ANNA,
    blob: "b10b",
    repository: "Sustenaut/release-state",
    holder: null,
  };
});

Given("bob@example.org was removed by the run {string}", (world: World, run: string) => {
  world.access.removals = {
    "bob@example.org": { kind: "remove", run, state: "done", ended: true, why: "", started_at: "2026-12-09T10:00:00Z" },
  };
});

Given("I am a controller", (world: World) => {
  world.access.viewer = OWNER;
  world.person.viewer = OWNER;
});

Given("the URL's query is {string}", (world: World, query: string) => {
  world.url = `/access?${query}`;
});

Given("the engine could not read the access config: {string}", (world: World, why: string) => {
  world.access = { repository: "Sustenaut/release-state", problem: why };
});

Given("the engine refuses changes, saying {string} and {string}", (world: World, said: string, line: string) => {
  world.refusal = new Refused(said, [line]);
});

Given("a change by {string} is in flight", (world: World, by: string) => {
  const held = change("opened", false, { by });
  world.access.holder = held;
  world.person.holder = held;
  world.states = [held];
});

Given("the engine then reports the change {string}, then {string}", (world: World, a: string, b: string) => {
  world.states = [change(a, false), change(b, true, { said: b === "applied" ? "Applied by its Fulfil." : "" })];
});

Given("auth is frozen until {string}", (world: World, until: string) => {
  const frozen = { what: "auth", until, said: `auth is being updated: access changes are paused until ${until.slice(11, 16)} UTC` };
  world.access.frozen = frozen;
  world.person.frozen = frozen;
});

Given("the person is a controller", (world: World) => {
  world.person = { ...world.person, address: "owner@example.eu", slug: "owner[at]example[dot]eu", controller: true, sets: [] };
});

Given("the person was removed, the account deleted on {string} unless put back", (world: World, day: string) => {
  world.person.removal = {
    kind: "remove",
    run: "/runs/r0",
    state: "done",
    ended: true,
    why: "",
    started_at: "2026-12-09T10:00:00Z",
    switched_off_at: "2026-12-09T10:01:00Z",
    deleted_on: day,
    sets: ["data", "docs"],
    pull: { queued: true },
  };
});

Given("the person's log holds a commit, a run and a problem", (world: World) => {
  world.log = [
    { type: "problem", at: "", said: "GitHub would not give the history (403)" },
    { type: "run", at: "2026-12-09T10:00:00Z", title: "Remove person", state: "done", ended: true, run: "/runs/r0", by: "owner@example.eu" },
    {
      type: "commit",
      at: "2026-12-08T10:00:00Z",
      sha: "abc123abc123abc123",
      url: "https://github.com/o/r/commit/abc123",
      title: "access: put bob@example.org in docs",
      before: ["data"],
      after: ["data", "docs"],
      fulfil: { id: "f0", state: "done", url: "/runs/f0" },
    },
  ];
});

When("the Team access page is drawn", async (world: World) => {
  world.calls = world.calls ?? [];
  await act(async () => {
    render(<TeamPage view={world.access} client={client(world)} place={place(world)} every={5} />);
  });
});

When("the person's page is drawn", async (world: World) => {
  world.calls = world.calls ?? [];
  world.url = `/access/${world.person.slug}`;
  await act(async () => {
    render(<PersonPage person={world.person} client={client(world)} place={place(world)} every={5} now={() => NOW} />);
  });
});

When("I open the tab {string}", async (_w: World, name: string) => {
  await userEvent.click(screen.getByRole("tab", { name }));
});

When("I type {string} as {string}", async (_w: World, text: string, label: string) => {
  const field = screen.getByLabelText(label);
  await userEvent.clear(field);
  await userEvent.type(field, text);
});

When("I choose {string} as {string}", async (_w: World, option: string, label: string) => {
  await userEvent.selectOptions(screen.getAllByLabelText(label).at(-1)!, option);
});

When("I tick {string}", async (_w: World, label: string) => {
  await userEvent.click(screen.getByRole("checkbox", { name: label }));
});

When("I press {string}", async (_w: World, name: string) => {
  await userEvent.click(screen.getByRole("button", { name }));
});

When("I confirm", async () => {
  const dialog = screen.getByRole("dialog");
  await userEvent.click(within(dialog).getByRole("button", { name: "Confirm and apply" }));
});

When("I open {string}, type {string} and press {string}", async (_w: World, summary: string, typed: string, button: string) => {
  await userEvent.click(screen.getByText(summary));
  await userEvent.type(screen.getByLabelText(new RegExp(`^Type ${typed}`)), typed);
  await userEvent.click(screen.getByRole("button", { name: button }));
});

Then("the page shows {string}", async (_w: World, text: string) => {
  await waitFor(() => expect(document.body.textContent).toContain(text));
});

Then("the page does not show {string}", (_w: World, text: string) => {
  expect(document.body.textContent).not.toContain(text);
});

Then("the breadcrumb reads {string}", (_w: World, text: string) => {
  const nav = screen.getByRole("navigation", { name: "Breadcrumb" });
  const crumbs = Array.from(nav.querySelectorAll("li")).map((li) => li.textContent?.replace("›", "").trim());
  expect(crumbs.join(" › ")).toBe(text);
});

Then("the tab {string} is open", (_w: World, name: string) => {
  expect(screen.getByRole("tab", { name }).getAttribute("aria-selected")).toBe("true");
});

Then("the tab {string} is disabled, saying {string}", (_w: World, name: string, why: string) => {
  const tab = screen.getByRole("tab", { name: new RegExp(`^${name}`) });
  expect(tab.getAttribute("aria-disabled")).toBe("true");
  expect(tab.getAttribute("title")).toContain(why);
});

Then("the engine was asked {string}", async (world: World, call: string) => {
  await waitFor(() => expect(world.calls).toContain(call));
});

Then("the engine was not asked to change anything", (world: World) => {
  expect(world.calls.filter((c) => c.startsWith("change "))).toEqual([]);
});

Then("the URL is {string}", (world: World, url: string) => {
  expect(world.url).toBe(url);
});

Then("the row {string} links to {string} and has dots in {string}", async (_w: World, name: string, href: string, sets: string) => {
  const link = await screen.findByRole("link", { name });
  expect(link.getAttribute("href")).toBe(href);
  const dots = within(link.closest("tr")!)
    .queryAllByRole("img")
    .map((d) => d.getAttribute("aria-label"))
    .filter((label) => label?.startsWith("in "));
  expect(dots).toEqual(sets ? sets.split(", ").map((s) => `in ${s}`) : []);
});

Then("the row {string} has rings in {string}", async (_w: World, name: string, sets: string) => {
  const link = await screen.findByRole("link", { name });
  const rings = within(link.closest("tr")!)
    .queryAllByRole("img")
    .map((d) => d.getAttribute("aria-label"))
    .filter((label) => label?.endsWith(" as a controller"));
  expect(rings).toEqual(sets ? sets.split(", ").map((s) => `has ${s} as a controller`) : []);
});

Then("the filter row {string} is the search {string}", (_w: World, testId: string, name: string) => {
  expect(screen.getByTestId(testId)).toBe(screen.getByRole("search", { name }));
});

Then("the filter row's name field, domain list and Sets button are each the shared control height", async () => {
  const row = screen.getByTestId("team-filters");
  await within(row).findByText(/^Sets/);
  expect(within(row).getByLabelText("Name").className).toMatch(/\bmin-h-control\b/);
  expect(within(row).getByLabelText("Domain").className).toMatch(/\bmin-h-control\b/);
  expect(row.querySelector("summary")!.className).toMatch(/\bh-control\b/);
});

Then("the tab {string} shows the warning icon", (_w: World, name: string) => {
  expect(screen.getByRole("tab", { name }).querySelector('svg[data-icon="warning"]')).not.toBeNull();
});

Then("the help for {string} says {string}", (_w: World, field: string, text: string) => {
  const mark = screen.getByRole("button", { name: `Help: ${field}` });
  expect(document.getElementById(mark.getAttribute("aria-describedby")!)?.textContent).toBe(text);
});

Then("the button {string} is disabled, saying {string}", (_w: World, name: string, why: string) => {
  const button = screen.getByRole("button", { name });
  expect(button).toHaveProperty("disabled", true);
  expect(button.closest("[title]")?.getAttribute("title")).toBe(why);
});

Then("there is no button {string}", (_w: World, name: string) => {
  expect(screen.queryByRole("button", { name })).toBeNull();
});

Then("the dialog lists {string} and {string}", (_w: World, a: string, b: string) => {
  const items = within(screen.getByRole("dialog")).getAllByRole("listitem").map((li) => li.textContent);
  expect(items).toEqual([a, b]);
});

Then("a spinner shows the change in flight", async () => {
  await screen.findByRole("progressbar", { name: "In flight" });
});

Then("the spinner is gone", async () => {
  await waitFor(() => expect(screen.queryByRole("progressbar")).toBeNull());
});

Then("the log was read {int} times", async (world: World, n: number) => {
  await waitFor(() => expect(world.calls.filter((c) => c.startsWith("log ")).length).toBe(n));
});

Then("the link {string} goes to {string}", async (_w: World, name: string, href: string) => {
  expect((await screen.findByRole("link", { name })).getAttribute("href")).toBe(href);
});

After(async () => {
  cleanup();
});
