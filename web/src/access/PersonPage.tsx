// /access/SLUG: one person's access. Tabs: Access (the default: their sets, Add access, Save),
// Log (every change of their access, the one in flight followed) and Danger zone (Remove person,
// Resend invitation, Put back). Save opens a dialog listing the change; confirming it approves it,
// and the Log tab opens on it.
import { useEffect, useState } from "react";
import {
  Breadcrumbs,
  Button,
  Callout,
  ConfirmByName,
  ConfirmDialog,
  FormSection,
  Tabs,
  Tag,
  inputClass,
} from "@sustenaut/ui";
import { access } from "../api";
import { browserPlace, ChangeLine, FrozenBanner, frozenSaid, said, SaidCallout, useQuery, Why, type Place, type Said } from "./shared";
import type { AccessClient, Asked, ChangeView, LogEntry, PersonView, Removal } from "./types";

const ENDED_BADLY = new Set(["failed", "stopped", "lost", "refused"]);

export function PersonPage({
  person,
  client = access,
  place = browserPlace,
  every,
  now = Date.now,
}: {
  person: PersonView;
  client?: AccessClient;
  place?: Place;
  every?: number;
  now?: () => number;
}) {
  const path = `/access/${person.slug}`;
  const [query, update] = useQuery(place, path);
  const [holder, setHolder] = useState<ChangeView | null>(person.holder && !person.holder.ended ? person.holder : null);
  const [sets, setSets] = useState(person.sets);
  const viewer = person.viewer ?? {};
  const tab = query.get("tab") ?? "access";
  const mayRemove = Boolean(viewer.may_remove);
  const crumbs = [
    { label: "Convergence", href: "/" },
    { label: "Team access", href: "/access" },
    { label: person.address },
  ];
  return (
    <div className="flex flex-col gap-6">
      <Breadcrumbs items={crumbs} />
      <FrozenBanner frozen={person.frozen} />
      <p className="m-0 flex flex-wrap gap-2">
        {person.controller && <Tag tone="success">controller</Tag>}
        {person.switched_off && <Tag tone="danger">switched off</Tag>}
      </p>
      <Tabs
        label={`${person.address}'s access`}
        value={tab === "danger" && !mayRemove ? "access" : tab}
        onChange={(id) => update((q) => (id === "access" ? q.delete("tab") : q.set("tab", id)))}
        tabs={[
          {
            id: "access",
            label: "Access",
            content: (
              <AccessTab
                person={person}
                sets={sets}
                holder={holder}
                client={client}
                started={(change) => {
                  setHolder(change);
                  update((q) => q.set("tab", "log"));
                }}
              />
            ),
          },
          {
            id: "log",
            label: "Log",
            content: (
              <LogTab
                person={person}
                client={client}
                every={every}
                ended={(change) => {
                  setHolder(null);
                  if (change.step === "applied") setSets((was) => applied(was, change.asked, person.address));
                }}
              />
            ),
          },
          {
            id: "danger",
            label: "Danger zone",
            disabled: !mayRemove,
            tip: mayRemove ? undefined : "Removing, putting back and inviting again is a controller's.",
            content: <DangerZone person={person} client={client} now={now} />,
          },
        ]}
      />
    </div>
  );
}

/** Their sets after an applied change: the joins added, the leaves taken away. */
function applied(sets: string[], asked: Asked[], address: string): string[] {
  let next = [...sets];
  for (const a of asked) {
    if (a.change === "join" && a.address === address && !next.includes(a.set)) next.push(a.set);
    if (a.change === "leave" && a.address === address) next = next.filter((s) => s !== a.set);
  }
  return next.sort((a, b) => a.localeCompare(b));
}

/** The Access tab: their sets, each with the permissions it holds and a ×; Add access adds a row
 *  with the sets they are not in; Save is on once there is a whole change, for those who may edit. */
function AccessTab({
  person,
  sets,
  holder,
  client,
  started,
}: {
  person: PersonView;
  sets: string[];
  holder: ChangeView | null;
  client: AccessClient;
  started: (change: ChangeView) => void;
}) {
  const viewer = person.viewer ?? {};
  const [leaving, setLeaving] = useState<string[]>([]);
  const [joining, setJoining] = useState<string[]>([]);
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Said | null>(null);
  const available = person.available.filter((s) => !sets.includes(s));
  const asked: Asked[] = [
    ...joining.filter(Boolean).map((set) => ({ change: "join" as const, address: person.address, set })),
    ...leaving.map((set) => ({ change: "leave" as const, address: person.address, set })),
  ];
  const whole = joining.every(Boolean) && asked.length > 0;
  const why = person.controller
    ? "Controllers are changed by hand, not from this page."
    : !viewer.may_propose
      ? `${viewer.why || "Changing access is a controller's, or an access-proposer's"}.`
      : person.frozen
        ? frozenSaid(person.frozen)
        : holder
        ? `A change is in flight (${holder.by}'s): wait for it to end.`
        : !whole
          ? "Add or take away a set first, and choose a set in each new row."
          : "";
  const confirm = async () => {
    setBusy(true);
    try {
      const change = await client.change({ kind: "person", subject: person.address, asked, blob: person.blob });
      setConfirming(false);
      setJoining([]);
      setLeaving([]);
      started(change);
    } catch (e) {
      setConfirming(false);
      setProblem(said(e));
    } finally {
      setBusy(false);
    }
  };
  const editable = !person.controller && Boolean(viewer.may_propose);
  return (
    <div className="flex flex-col gap-4">
      {person.controller && <Callout tone="neutral">Controllers are changed by hand, not from this page.</Callout>}
      <SaidCallout said={problem} />
      <table className="w-full border-collapse text-left">
        <caption className="sr-only">{person.address}'s permission sets</caption>
        <thead>
          <tr className="border-b border-rule text-sm text-muted">
            <th scope="col" className="py-2 pr-4">
              Set
            </th>
            <th scope="col" className="py-2 pr-4">
              Holds
            </th>
            <th scope="col" className="py-2">
              <span className="sr-only">Change</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {sets.map((set) => {
            const out = leaving.includes(set);
            return (
              <tr key={set} className="border-b border-rule">
                <th scope="row" className={out ? "py-2 pr-4 line-through" : "py-2 pr-4"}>
                  {set}
                  {person.described[set] && (
                    <span className="block text-sm font-normal text-muted">{person.described[set]}</span>
                  )}
                </th>
                <td className="py-2 pr-4 text-sm">{(person.holds[set] ?? []).join(", ") || "—"}</td>
                <td className="py-2 text-right">
                  {editable && (
                    <Button
                      size="small"
                      variant="quiet"
                      aria-label={out ? `Keep ${set}` : `Take away ${set}`}
                      onClick={() => setLeaving((now) => (out ? now.filter((s) => s !== set) : [...now, set]))}
                    >
                      {out ? "Keep" : "×"}
                    </Button>
                  )}
                </td>
              </tr>
            );
          })}
          {joining.map((set, i) => (
            <tr key={`new-${i}`} className="border-b border-rule">
              <th scope="row" className="py-2 pr-4">
                <select
                  aria-label="Set to add"
                  className={inputClass}
                  value={set}
                  onChange={(e) => setJoining((now) => now.map((s, j) => (j === i ? e.target.value : s)))}
                >
                  <option value="">Choose a set</option>
                  {available
                    .filter((s) => s === set || !joining.includes(s))
                    .map((s) => (
                      <option key={s}>{s}</option>
                    ))}
                </select>
              </th>
              <td className="py-2 pr-4 text-sm">{(person.holds[set] ?? []).join(", ")}</td>
              <td className="py-2 text-right">
                <Button
                  size="small"
                  variant="quiet"
                  aria-label="Drop this row"
                  onClick={() => setJoining((now) => now.filter((_, j) => j !== i))}
                >
                  ×
                </Button>
              </td>
            </tr>
          ))}
          {sets.length === 0 && joining.length === 0 && (
            <tr>
              <td colSpan={3} className="py-2 text-muted">
                They are in no set.
              </td>
            </tr>
          )}
        </tbody>
      </table>
      <div className="flex flex-wrap gap-3">
        {editable && (
          <Button disabled={available.length <= joining.length} onClick={() => setJoining((now) => [...now, ""])}>
            Add access
          </Button>
        )}
        <Why why={why}>
          <Button variant="primary" disabled={Boolean(why) || busy} onClick={() => setConfirming(true)}>
            Save
          </Button>
        </Why>
      </div>
      <ConfirmDialog
        open={confirming}
        title={`Change ${person.address}'s access?`}
        confirm="Confirm and apply"
        busy={busy}
        onConfirm={() => void confirm()}
        onCancel={() => setConfirming(false)}
      >
        <ul className="m-0 flex flex-col gap-1 pl-5">
          {asked.map((a) => (
            <li key={`${a.change}-${"set" in a ? a.set : ""}`}>
              {a.change === "join" ? "Put them in " : "Take them out of "}
              <b>{"set" in a ? a.set : ""}</b>
            </li>
          ))}
        </ul>
        <p className="m-0 text-sm text-muted">
          Confirming approves it: the engine opens one pull request, merges it once its checks pass, and applies it.
          No other change can start until this one ends.
        </p>
      </ConfirmDialog>
    </div>
  );
}

/** The Log tab: every change of their access, newest first, asked for when the tab opens and again
 *  when the change in flight ends. */
function LogTab({
  person,
  client,
  every,
  ended,
}: {
  person: PersonView;
  client: AccessClient;
  every?: number;
  ended: (change: ChangeView) => void;
}) {
  const [entries, setEntries] = useState<LogEntry[] | null>(null);
  const [problem, setProblem] = useState<Said | null>(null);
  const [asked, setAsked] = useState(0);
  const viewer = person.viewer ?? {};
  useEffect(() => {
    let live = true;
    client
      .log(person.slug)
      .then((found) => live && setEntries(found.entries))
      .catch((e) => live && setProblem(said(e)));
    return () => {
      live = false;
    };
  }, [client, person.slug, asked]);
  if (problem) return <SaidCallout said={problem} />;
  if (!entries) return <p className="m-0 text-muted">Reading the log…</p>;
  if (entries.length === 0) return <p className="m-0 text-muted">Nothing has changed their access yet.</p>;
  return (
    <ol className="m-0 flex list-none flex-col gap-4 p-0">
      {entries.map((entry) => (
        <li key={key(entry)} className="border-b border-rule pb-3">
          {entry.type === "change" ? (
            <ChangeLine
              change={entry}
              client={client}
              every={every}
              mayCancel={Boolean(viewer.may_remove) || viewer.address === entry.by}
              onEnd={(change) => {
                ended(change);
                setAsked((n) => n + 1);
              }}
            />
          ) : entry.type === "commit" ? (
            <span className="flex flex-col gap-1">
              <span>
                <a href={entry.url} target="_blank" rel="noreferrer">
                  {entry.title || entry.sha.slice(0, 12)}
                </a>{" "}
                <span className="text-sm text-muted">{entry.at}</span>
              </span>
              <span className="text-sm">
                {sets(entry.before)} → {sets(entry.after)}
                {entry.fulfil && (
                  <>
                    {" "}
                    (applied by{" "}
                    <a href={entry.fulfil.url} target="_blank" rel="noreferrer">
                      a Fulfil
                    </a>
                    , {entry.fulfil.state})
                  </>
                )}
              </span>
            </span>
          ) : entry.type === "run" ? (
            <span className="flex flex-wrap items-center gap-2">
              <Tag tone={entry.ended ? (ENDED_BADLY.has(entry.state) ? "danger" : "success") : "warning"}>
                {entry.state}
              </Tag>
              <a href={entry.run} target="_blank" rel="noreferrer">
                {entry.title}
              </a>
              <span className="text-sm text-muted">
                by {entry.by}, {entry.at}
              </span>
            </span>
          ) : (
            <Callout tone="warning">{entry.said}</Callout>
          )}
        </li>
      ))}
    </ol>
  );
}

function key(entry: LogEntry): string {
  if (entry.type === "change") return `change-${entry.id}`;
  if (entry.type === "commit") return `commit-${entry.sha}`;
  if (entry.type === "run") return `run-${entry.run}`;
  return `problem-${entry.at}`;
}

function sets(held: string[] | null): string {
  if (held === null) return "not in config";
  return held.length ? held.join(", ") : "no set";
}

/** The Danger zone, a controller's: Remove person, Resend invitation, and Put back for 30 days. */
function DangerZone({ person, client, now }: { person: PersonView; client: AccessClient; now: () => number }) {
  const [removal, setRemoval] = useState<Removal | null>(person.removal ?? null);
  const [told, setTold] = useState<Said | null>(null);
  const [busy, setBusy] = useState(false);
  const self = person.viewer?.address === person.address;
  const act = async (
    run: (address: string) => Promise<{ id: string; run: string }>,
    kind: "remove" | "restore" | "resend",
    saying: string,
  ) => {
    setBusy(true);
    try {
      const started = await run(person.address);
      if (kind !== "resend")
        setRemoval({ kind, run: started.run, state: "planning", ended: false, why: "", started_at: new Date(now()).toISOString() });
      setTold({ tone: "success", text: `${saying}: follow its run`, href: started.run });
    } catch (e) {
      setTold(said(e));
    } finally {
      setBusy(false);
    }
  };
  if (person.controller)
    return <Callout tone="neutral">Controllers are changed by hand, not from this page.</Callout>;
  const today = new Date(now()).toISOString().slice(0, 10);
  const removed = removal && removal.kind !== "restore";
  const mayPutBack =
    removed && removal.ended && removal.state === "done" && Boolean(removal.deleted_on) && (removal.deleted_on ?? "") > today;
  if (person.frozen)
    // A run of auth would be refused while it is frozen: none of these is offered until it ends.
    return (
      <div className="flex flex-col gap-6">
        <Callout tone="warning">{frozenSaid(person.frozen)}</Callout>
        {removal && <RemovalLine address={person.address} removal={removal} />}
      </div>
    );
  return (
    <div className="flex flex-col gap-6">
      <SaidCallout said={told} />
      {removal && <RemovalLine address={person.address} removal={removal} />}
      {mayPutBack && (
        <FormSection legend="Put back">
          <ConfirmByName
            name={person.address}
            summary={`Put ${person.address} back`}
            warning={`Their account is switched on again now, by a run, and they get a new invitation; then the engine adds them back to config${removal.sets?.length ? ` in ${removal.sets.join(", ")}` : ""}.`}
            prompt={`Type ${person.address} to put them back`}
            action="Put back now"
            onConfirm={() => void act(client.restore, "restore", `Putting ${person.address} back`)}
          />
        </FormSection>
      )}
      {!removed && (
        <FormSection legend="Send the invitation again">
          <p className="m-0 text-sm text-muted">
            This emails them a new link that asks them to register a passkey, for someone who never finished signing up
            or who has lost theirs (a new phone, say).
          </p>
          {person.resend && (
            <p className="m-0 text-sm text-muted">
              Last sent again by{" "}
              <a href={person.resend.run} target="_blank" rel="noreferrer">
                a run
              </a>{" "}
              that {person.resend.ended ? `ended ${person.resend.state}` : "is still running"}.
            </p>
          )}
          <span>
            <Button
              disabled={busy}
              onClick={() => void act(client.resend, "resend", `Sending the invitation again to ${person.address}`)}
            >
              Send the invitation again
            </Button>
          </span>
        </FormSection>
      )}
      {!removed && !self && (
        <FormSection legend="Remove person">
          <ConfirmByName
            name={person.address}
            summary={`Remove ${person.address}`}
            warning="Their account is switched off now, by a run; then the engine takes them out of config. Keycloak deletes the account 30 days later unless it is put back."
            prompt={`Type ${person.address} to remove them`}
            action="Remove now"
            onConfirm={() => void act(client.remove, "remove", `Removing ${person.address}`)}
          />
        </FormSection>
      )}
      {!removed && self && <p className="m-0 text-sm text-muted">You can't remove yourself.</p>}
    </div>
  );
}

/** Their latest Remove person or Put back, as it stands. */
function RemovalLine({ address, removal: r }: { address: string; removal: Removal }) {
  const run = (
    <a href={r.run} target="_blank" rel="noreferrer">
      its run
    </a>
  );
  const what = r.kind === "restore" ? "Putting back" : "Removing";
  if (!r.ended)
    return (
      <Callout tone="warning">
        {what} {address} ({run}): running.
      </Callout>
    );
  if (ENDED_BADLY.has(r.state))
    return (
      <Callout tone="danger">
        {what} {address} did not finish ({r.state}
        {r.why ? `: ${r.why}` : ""}; {run}).{" "}
        {r.kind === "restore"
          ? "The account is still switched off: switch it on in the Keycloak admin console, or try again."
          : "The account is still active: switch it off in the Keycloak admin console."}
      </Callout>
    );
  if (r.kind === "restore")
    return (
      <Callout tone="success">
        {address}: put back {r.put_back_at} ({run}), with a new invitation.
        {r.pull?.error && <> The change to config could not be started: {r.pull.error}.</>}
      </Callout>
    );
  return (
    <Callout tone="warning">
      {address}: switched off {r.switched_off_at} ({run}). Keycloak deletes the account on {r.deleted_on} unless it is
      put back.
      {r.pull?.error && <> The change to config could not be started: {r.pull.error}.</>}
    </Callout>
  );
}
