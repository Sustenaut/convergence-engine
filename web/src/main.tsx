// The run page's bundle (/static/run.js): it reads what the engine embedded in the page (a JSON data
// block, #page-data), draws the run, or the Start a run form, in place of the page's script-less
// view, and keeps it current.
import { createRoot } from "react-dom/client";
import { PersonPage } from "./access/PersonPage";
import { TeamPage } from "./access/TeamPage";
import type { AccessView, PersonView } from "./access/types";
import { RunPage } from "./RunPage";
import { StartPage } from "./StartPage";
import type { Run } from "./view";

type PageData =
  | { kind: "run"; run: Run; may_act: boolean }
  | { kind: "new"; services: Record<string, string[]> }
  | { kind: "access"; access: AccessView }
  | { kind: "access-person"; person: PersonView };

const block = document.getElementById("page-data");
const root = document.getElementById("page");
if (block && root) {
  const data = JSON.parse(block.textContent ?? "{}") as PageData;
  root.replaceChildren();
  createRoot(root).render(
    data.kind === "run" ? (
      <RunPage initial={data.run} mayAct={data.may_act} />
    ) : data.kind === "access" ? (
      <TeamPage view={data.access} />
    ) : data.kind === "access-person" ? (
      <PersonPage person={data.person} />
    ) : (
      <StartPage services={data.services} />
    ),
  );
}
