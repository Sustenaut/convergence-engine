import { useState, type FormEvent } from "react";
import {
  Button,
  Callout,
  Field,
  FormSection,
  MembershipMatrix,
  Panel,
  PendingTag,
  Tag,
  inputClass,
  type MembershipCell,
  type MembershipRow,
  type Tone,
} from "@sustenaut/ui";
import { api, Refused } from "./api";

/** A change on the access page: what the engine proposes as a pull request. */
export type Change =
  | { change: "join" | "leave"; address: string; set: string }
  | { change: "add-person"; address: string; sets: string[] }
  | { change: "describe"; set: string; description: string }
  | { change: "grant"; set: string; permission: string };

export type Pending = { number: number; url: string; title: string; change: Change | null };
export type Opened = { number: number; url: string; branch: string; title: string };

/** What /access gives: the access config's people and the sets the converger holds, its
 *  controllers, the converger's last check, the open proposals, and who is looking. */
export type AccessView = {
  problem?: string;
  repository?: string;
  controllers?: string[];
  people?: { address: string; sets: string[] }[];
  sets?: string[];
  described?: Record<string, string>;
  permissions?: string[];
  pending?: Pending[];
  pending_problem?: string;
  declared_problem?: string;
  blob?: string;
  commit?: string;
  viewer?: { address?: string; may_propose?: boolean; why?: string };
  check?: { state: string; summary: string; lines: string[]; checked_at: string; fix: string };
};

// A check's state as a tag: ready, a difference to apply or report, or not known.
const TONES: Record<string, Tone> = { ready: "success", missing: "danger", drift: "danger", blocked: "danger" };

type Said = { tone: Tone; text: string; lines?: string[]; href?: string };

/** The team's access: who is in which permission set as the config says, what the converger's
 *  last check found in the realm, and, for a controller or access-proposer, Propose: each change
 *  a pull request, shown pending until it merges. The engine checks each change; this page decides
 *  nothing. `propose` is the engine's (api.propose) unless a test gives its own. */
export function AccessPage({
  view,
  propose = api.propose,
}: {
  view: AccessView;
  propose?: (change: Change & { blob: string }) => Promise<Opened>;
}) {
  const check = view.check;
  const sets = view.sets ?? [];
  const [pending, setPending] = useState<Pending[]>(view.pending ?? []);
  const [said, setSaid] = useState<Said | null>(null);
  const [busy, setBusy] = useState(false);
  const mayPropose = Boolean(view.viewer?.may_propose) && !view.problem;

  async function send(change: Change) {
    setBusy(true);
    try {
      const opened = await propose({ ...change, blob: view.blob ?? "" });
      setPending((now) => [...now, { number: opened.number, url: opened.url, title: opened.title, change }]);
      setSaid({ tone: "success", text: `Proposed as pull request #${opened.number}: ${opened.title}`, href: opened.url });
    } catch (e) {
      const refused = e instanceof Refused ? e : new Refused(String(e));
      setSaid({ tone: "danger", text: refused.message, lines: refused.lines });
    } finally {
      setBusy(false);
    }
  }

  // A cell's pending change: the open proposal that puts the person in the set or takes them out.
  function cellOf(address: string, set: string, member: boolean): MembershipCell {
    const touches = (c: Change | null): boolean => {
      if (c?.change === "join" || c?.change === "leave") return c.address === address && c.set === set;
      return c?.change === "add-person" && c.address === address && c.sets.includes(set);
    };
    const waiting = pending.find((p) => touches(p.change));
    if (!waiting?.change) return { member };
    return { member, pending: waiting.change.change === "leave" ? "remove" : "add", href: waiting.url };
  }

  const people = view.people ?? [];
  const known = new Set(people.map((p) => p.address));
  // A person a proposal adds shows as a row of their own, every cell pending.
  const added = pending.flatMap((p) =>
    p.change?.change === "add-person" && !known.has(p.change.address) ? [{ address: p.change.address, sets: [] }] : [],
  );
  const rows: MembershipRow[] = [...people, ...added].map((p) => ({
    key: p.address,
    name: p.address,
    cells: Object.fromEntries(sets.map((s) => [s, cellOf(p.address, s, p.sets.includes(s))])),
  }));

  return (
    <div className="flex flex-col gap-6">
      <h1 className="m-0">Team access</h1>
      {check && (
        <Panel eyebrow="The access converger's last check" title={check.summary || "No summary"}>
          <p className="m-0 flex flex-wrap items-center gap-2 text-sm text-muted">
            <Tag tone={TONES[check.state] ?? "warning"}>{check.state}</Tag>
            {check.checked_at && <span>checked {check.checked_at}</span>}
          </p>
          {check.lines.length > 0 && (
            <ul className="mt-3 mb-0 flex flex-col gap-1 pl-5 text-sm">
              {check.lines.map((line) => (
                <li key={line}>{line}</li>
              ))}
            </ul>
          )}
        </Panel>
      )}
      {view.problem ? (
        <Callout tone="warning">{view.problem}</Callout>
      ) : (
        <>
          {said && (
            <Callout tone={said.tone}>
              {said.href ? (
                <a href={said.href} target="_blank" rel="noreferrer">
                  {said.text}
                </a>
              ) : (
                said.text
              )}
              {said.lines && said.lines.length > 0 && (
                <ul className="mt-2 mb-0 pl-5 text-sm">
                  {said.lines.map((line) => (
                    <li key={line}>{line}</li>
                  ))}
                </ul>
              )}
            </Callout>
          )}
          {view.declared_problem && <Callout tone="warning">{view.declared_problem}</Callout>}
          {view.pending_problem && <Callout tone="warning">{view.pending_problem}</Callout>}
          <MembershipMatrix
            caption={
              mayPropose
                ? "People and their permission sets. Press a cell to propose putting the person in the set or taking them out."
                : "People and their permission sets, as the access config gives them"
            }
            columns={sets.map((s) => ({ key: s, header: s, note: view.described?.[s] || undefined }))}
            rows={rows}
            onToggle={mayPropose && !busy ? (address, set, member) => send({ change: member ? "join" : "leave", address, set }) : undefined}
          />
          <p className="m-0 flex flex-wrap items-center gap-2">
            <span className="text-muted">Controllers, changed by hand:</span>
            {(view.controllers ?? []).map((c) => (
              <Tag key={c} tone="success">
                {c}
              </Tag>
            ))}
          </p>
          {pending.length > 0 && (
            <Panel eyebrow="Waiting for review" title="Open proposals">
              <ul className="m-0 flex flex-col gap-2 pl-0 list-none">
                {pending.map((p) => (
                  <li key={p.number}>
                    <PendingTag href={p.url} newTabLabel="opens in a new tab">
                      #{p.number} {p.title}
                    </PendingTag>
                  </li>
                ))}
              </ul>
            </Panel>
          )}
          {mayPropose ? (
            <Forms sets={sets} permissions={view.permissions ?? []} busy={busy} send={send} />
          ) : (
            view.viewer?.why && <p className="m-0 text-sm text-muted">{view.viewer.why}.</p>
          )}
          {view.commit && (
            <p className="m-0 text-sm text-muted">
              Read from {view.repository} at commit <code>{view.commit.slice(0, 12)}</code>
            </p>
          )}
        </>
      )}
    </div>
  );
}

/** The changes that are not a cell: a new person, a set's description, a permission into a set. */
function Forms({
  sets,
  permissions,
  busy,
  send,
}: {
  sets: string[];
  permissions: string[];
  busy: boolean;
  send: (change: Change) => Promise<void>;
}) {
  const [address, setAddress] = useState("");
  const [chosen, setChosen] = useState<string[]>([]);
  const [described, setDescribed] = useState(sets[0] ?? "");
  const [description, setDescription] = useState("");
  const [granted, setGranted] = useState(sets[0] ?? "");
  const [permission, setPermission] = useState(permissions[0] ?? "");

  const submit = (change: Change) => (e: FormEvent) => {
    e.preventDefault();
    void send(change);
  };

  return (
    <div className="grid gap-6 md:grid-cols-3">
      <form onSubmit={submit({ change: "add-person", address, sets: chosen })} className="flex flex-col gap-3">
        <FormSection legend="Add a person">
          <Field label="Email address">
            <input className={inputClass} type="email" value={address} onChange={(e) => setAddress(e.target.value)} />
          </Field>
          <fieldset className="m-0 flex flex-wrap gap-3 border-0 p-0">
            <legend className="mb-1 p-0 text-sm">Their sets</legend>
            {sets.map((s) => (
              <label key={s} className="flex min-h-11 items-center gap-2">
                <input
                  type="checkbox"
                  checked={chosen.includes(s)}
                  onChange={(e) => setChosen((now) => (e.target.checked ? [...now, s] : now.filter((c) => c !== s)))}
                />
                {s}
              </label>
            ))}
          </fieldset>
          <Button type="submit" variant="primary" disabled={busy}>
            Propose adding them
          </Button>
        </FormSection>
      </form>
      <form onSubmit={submit({ change: "describe", set: described, description })} className="flex flex-col gap-3">
        <FormSection legend="Describe a set">
          <Field label="Set">
            <select className={inputClass} value={described} onChange={(e) => setDescribed(e.target.value)}>
              {sets.map((s) => (
                <option key={s}>{s}</option>
              ))}
            </select>
          </Field>
          <Field label="Description">
            <input className={inputClass} value={description} onChange={(e) => setDescription(e.target.value)} />
          </Field>
          <Button type="submit" disabled={busy}>
            Propose the description
          </Button>
        </FormSection>
      </form>
      <form onSubmit={submit({ change: "grant", set: granted, permission })} className="flex flex-col gap-3">
        <FormSection legend="Put a permission in a set">
          <Field label="Set">
            <select className={inputClass} value={granted} onChange={(e) => setGranted(e.target.value)}>
              {sets.map((s) => (
                <option key={s}>{s}</option>
              ))}
            </select>
          </Field>
          <Field label="Permission">
            <select className={inputClass} value={permission} onChange={(e) => setPermission(e.target.value)}>
              {permissions.map((p) => (
                <option key={p}>{p}</option>
              ))}
            </select>
          </Field>
          <Button type="submit" disabled={busy}>
            Propose the permission
          </Button>
        </FormSection>
      </form>
    </div>
  );
}
