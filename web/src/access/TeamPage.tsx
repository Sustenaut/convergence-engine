// /access: the team's access. Tabs: Team (the default: who is in which set, as dots, filtered and
// paged by the engine), State (the converger's last check and the change in flight) and Danger zone
// (invite a person, make or edit a set, each its own tab: for a controller or access-proposer). Each
// tab's content is drawn only while it is open; the tabs and the filters are the URL's query.
import { useEffect, useState, type FormEvent } from "react";
import {
  Breadcrumbs,
  Button,
  Callout,
  ConfirmDialog,
  DotMatrix,
  Field,
  FilterBar,
  FilterMenu,
  FormSection,
  Pager,
  Panel,
  Tabs,
  Tag,
  WarningIcon,
  slugOf,
  type Tone,
} from "@sustenaut/ui";
import { access } from "../api";
import { browserPlace, ChangeLine, FrozenBanner, frozenSaid, said, SaidCallout, useQuery, type Place, type Said } from "./shared";
import type { AccessClient, AccessView, Asked, ChangeView, PeoplePage } from "./types";

const TONES: Record<string, Tone> = { ready: "success", missing: "danger", drift: "danger", blocked: "danger" };

export function TeamPage({
  view,
  client = access,
  place = browserPlace,
  every,
}: {
  view: AccessView;
  client?: AccessClient;
  place?: Place;
  /** How often the change in flight is asked after, in ms (3 s). */
  every?: number;
}) {
  const [query, update] = useQuery(place, "/access");
  const [holder, setHolder] = useState<ChangeView | null>(view.holder ?? null);
  const mayEdit = Boolean(view.viewer?.may_propose) && !view.problem;
  const tab = query.get("tab") ?? "team";
  const shut = tab === "danger" && !mayEdit && !view.problem;
  // A link to the Danger zone opened without edit rights shows Team: the URL says so too.
  useEffect(() => {
    if (shut)
      update((q) => {
        q.delete("tab");
        q.delete("action");
      });
  }, [shut]); // eslint-disable-line react-hooks/exhaustive-deps
  const crumbs = [{ label: "Convergence", href: "/" }, { label: "Team access" }];
  if (view.problem)
    return (
      <div className="flex flex-col gap-6">
        <Breadcrumbs items={crumbs} />
        <Callout tone="warning">{view.problem}</Callout>
      </div>
    );
  return (
    <div className="flex flex-col gap-6">
      <Breadcrumbs items={crumbs} />
      <FrozenBanner frozen={view.frozen} />
      <Tabs
        label="Team access"
        value={tab === "danger" && !mayEdit ? "team" : tab}
        onChange={(id) =>
          update((q) => {
            q.delete("action");
            if (id === "team") q.delete("tab");
            else q.set("tab", id);
          })
        }
        tabs={[
          { id: "team", label: "Team", content: <Team query={query} update={update} client={client} /> },
          {
            id: "state",
            label: "State",
            content: <State view={view} holder={holder} setHolder={setHolder} client={client} every={every} />,
          },
          {
            id: "danger",
            label: "Danger zone",
            icon: <WarningIcon />,
            disabled: !mayEdit,
            tip: mayEdit ? undefined : `${view.viewer?.why || "This needs edit rights"}.`,
            content: (
              <DangerZone
                view={view}
                holder={holder}
                client={client}
                action={query.get("action") ?? "invite"}
                onAction={(id) => update((q) => (id === "invite" ? q.delete("action") : q.set("action", id)))}
                started={(change) => {
                  setHolder(change);
                  update((q) => {
                    q.delete("action");
                    q.set("tab", "state");
                  });
                }}
              />
            ),
          },
        ]}
      />
    </div>
  );
}

/** The Team tab: the filters, the dots, the pages. Each filter change asks the engine again. */
function Team({
  query,
  update,
  client,
}: {
  query: URLSearchParams;
  update: (change: (q: URLSearchParams) => void) => void;
  client: AccessClient;
}) {
  const [found, setFound] = useState<PeoplePage | null>(null);
  const [problem, setProblem] = useState<Said | null>(null);
  const asked = new URLSearchParams();
  for (const key of ["name", "domain", "page"]) if (query.get(key)) asked.set(key, query.get(key)!);
  for (const s of query.getAll("set")) asked.append("set", s);
  const text = asked.toString();
  useEffect(() => {
    let live = true;
    client
      .people(text)
      .then((page) => {
        if (live) {
          setFound(page);
          setProblem(null);
        }
      })
      .catch((e) => live && setProblem(said(e)));
    return () => {
      live = false;
    };
  }, [text, client]);
  const filter = (key: string, value: string) =>
    update((q) => {
      q.delete("page");
      if (value) q.set(key, value);
      else q.delete(key);
    });
  const chosen = query.getAll("set");
  const toggle = (s: string) =>
    update((q) => {
      q.delete("page");
      q.delete("set");
      for (const c of chosen.includes(s) ? chosen.filter((c) => c !== s) : [...chosen, s]) q.append("set", c);
    });
  return (
    <div className="flex flex-col gap-4">
      <FilterBar label="Filter people" testId="team-filters">
        <Field label="Name">
          <input value={query.get("name") ?? ""} onChange={(e) => filter("name", e.target.value)} placeholder="Part of the name" />
        </Field>
        <Field label="Domain">
          <select value={query.get("domain") ?? ""} onChange={(e) => filter("domain", e.target.value)}>
            <option value="">Any domain</option>
            {(found?.domains ?? []).map((d) => (
              <option key={d}>{d}</option>
            ))}
          </select>
        </Field>
        <FilterMenu label="Sets" legend="People in every set chosen" options={found?.sets ?? []} chosen={chosen} onToggle={toggle} />
      </FilterBar>
      <SaidCallout said={problem} />
      {found && (
        <>
          <DotMatrix
            caption="People and the permission sets they are in"
            columns={found.sets.map((s) => ({
              key: s,
              header: s,
              title: `${s}${found.holds[s]?.length ? `: ${found.holds[s].join(", ")}` : ""}`,
            }))}
            rows={found.people.map((p) => ({
              key: p.address,
              name: p.address,
              href: `/access/${p.slug || slugOf(p.address)}`,
              dots: p.sets,
              // A controller has every set's permissions without being in the sets: rings, not dots.
              rings: p.controller ? found.sets : [],
              tags: (
                <>
                  {p.controller && <Tag tone="success">controller</Tag>}
                  {p.switched_off && <Tag tone="danger">switched off</Tag>}
                </>
              ),
            }))}
            ringLabel={(s) => `has ${s} as a controller`}
          />
          <div className="flex flex-wrap items-center justify-between gap-3">
            <span className="flex flex-wrap items-center gap-4 text-sm text-muted">
              <span>{found.total} people</span>
              <span aria-hidden="true" className="flex items-center gap-1.5">
                <span className="inline-block size-2.5 rounded-full bg-primary" /> in the set
              </span>
              <span aria-hidden="true" className="flex items-center gap-1.5">
                <span className="inline-block size-2.5 rounded-full border-2 border-primary" /> has it as a controller
              </span>
            </span>
            <Pager
              page={found.page}
              pages={found.pages}
              onPage={(n) => update((q) => (n > 1 ? q.set("page", String(n)) : q.delete("page")))}
            />
          </div>
        </>
      )}
    </div>
  );
}

/** The State tab: the converger's last check, and the change in flight. */
function State({
  view,
  holder,
  setHolder,
  client,
  every,
}: {
  view: AccessView;
  holder: ChangeView | null;
  setHolder: (change: ChangeView | null) => void;
  client: AccessClient;
  every?: number;
}) {
  const check = view.check;
  const viewer = view.viewer ?? {};
  return (
    <div className="flex flex-col gap-4">
      <Panel eyebrow="In flight" title={holder ? "A change is in flight" : "No change is in flight"}>
        {holder ? (
          <ChangeLine
            change={holder}
            client={client}
            every={every}
            mayCancel={Boolean(viewer.may_remove) || viewer.address === holder.by}
            onEnd={(ended) => setHolder(ended)}
          />
        ) : (
          <p className="m-0 text-sm text-muted">Saving a change opens one pull request, which the engine merges and applies.</p>
        )}
      </Panel>
      {check && (
        <Panel eyebrow="The access converger's last check" title={check.summary || "No summary"}>
          <p className="m-0 flex flex-wrap items-center gap-2 text-sm text-muted">
            <Tag tone={TONES[check.state] ?? "warning"}>{check.state}</Tag>
            {check.checked_at && <span>checked {check.checked_at}</span>}
            {view.repository && (
              <a className="text-link underline" href={`/services/${view.repository}`}>
                Runs of {view.repository}
              </a>
            )}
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
      {Object.keys(view.removals ?? {}).length > 0 && (
        <Panel eyebrow="Removed" title="People removed, and their latest Put back">
          <ul className="m-0 flex flex-col gap-1 pl-5 text-sm">
            {Object.entries(view.removals ?? {}).map(([address, r]) => (
              <li key={address}>
                <a className="text-link underline" href={`/access/${slugOf(address)}`}>
                  {address}
                </a>
                :{" "}
                {r.run ? (
                  <a className="text-link underline" href={r.run}>
                    {r.kind === "restore" ? `put back (${r.state})` : `removed (${r.state})`}
                  </a>
                ) : r.kind === "restore" ? (
                  `put back (${r.state})`
                ) : (
                  `removed (${r.state})`
                )}
                {r.deleted_on ? `, deleted on ${r.deleted_on} unless put back` : ""}
              </li>
            ))}
          </ul>
        </Panel>
      )}
      {view.declared_problem && <Callout tone="warning">{view.declared_problem}</Callout>}
      {view.commit && (
        <p className="m-0 text-sm text-muted">
          Read from {view.repository} at commit{" "}
          <a
            className="text-link underline"
            href={`https://github.com/${view.repository}/commit/${view.commit}`}
            target="_blank"
            rel="noreferrer"
          >
            <code>{view.commit.slice(0, 12)}</code>
          </a>
        </p>
      )}
    </div>
  );
}

type Pending = { kind: string; subject: string; asked: Asked[]; title: string; lines: string[] };

/** The Danger zone: invite a person (the default), make a set, edit a set, one tab each with a line
 *  saying what it does and help on each field. Each opens the confirm dialog; its confirmation is the
 *  approval, and starts the change. */
function DangerZone({
  view,
  holder,
  client,
  action,
  onAction,
  started,
}: {
  view: AccessView;
  holder: ChangeView | null;
  client: AccessClient;
  /** The open tab: "invite", "new-set" or "edit-set" (the URL's `action`). */
  action: string;
  onAction: (id: string) => void;
  started: (change: ChangeView) => void;
}) {
  const sets = view.sets ?? [];
  const permissions = view.permissions ?? [];
  const [pending, setPending] = useState<Pending | null>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Said | null>(null);
  const [address, setAddress] = useState("");
  const [chosen, setChosen] = useState<string[]>([]);
  const [made, setMade] = useState("");
  const [madeDescription, setMadeDescription] = useState("");
  const [madePermission, setMadePermission] = useState(permissions[0] ?? "");
  const [edited, setEdited] = useState(sets[0] ?? "");
  const [description, setDescription] = useState("");
  const [granted, setGranted] = useState("");
  const inFlight = view.frozen
    ? frozenSaid(view.frozen)
    : holder && !holder.ended
      ? `A change is in flight (${holder.by}'s): wait for it to end.`
      : "";

  const ask = (p: Pending) => (e: FormEvent) => {
    e.preventDefault();
    setProblem(null);
    setPending(p);
  };
  const confirm = async () => {
    if (!pending) return;
    setBusy(true);
    try {
      const change = await client.change({ kind: pending.kind, subject: pending.subject, asked: pending.asked, blob: view.blob ?? "" });
      setPending(null);
      started(change);
    } catch (e) {
      setPending(null);
      setProblem(said(e));
    } finally {
      setBusy(false);
    }
  };
  const editAsked: Asked[] = [
    ...(description ? [{ change: "describe" as const, set: edited, description }] : []),
    ...(granted ? [{ change: "grant" as const, set: edited, permission: granted }] : []),
  ];
  const invite = address.trim().toLowerCase();
  return (
    <div className="flex flex-col gap-4">
      {inFlight && <Callout tone="warning">{inFlight}</Callout>}
      <SaidCallout said={problem} />
      <Tabs
        label="Danger zone actions"
        value={action}
        onChange={onAction}
        tabs={[
          {
            id: "invite",
            label: "Invite a person",
            content: (
              <form
                className="max-w-xl"
                onSubmit={ask({
                  kind: "invite",
                  subject: invite,
                  asked: [{ change: "add-person", address: invite, sets: chosen }],
                  title: `Invite ${invite}?`,
                  lines: [`${invite} gets an account and an invitation, in ${chosen.join(", ")}.`],
                })}
              >
                <FormSection
                  legend="Invite a person"
                  hint="Give someone an account and put them in sets. They get an email to set up sign-in."
                >
                  <Field label="Email address" help="Where the invitation goes, and the name they sign in with. Kept in lower case.">
                    <input type="email" value={address} onChange={(e) => setAddress(e.target.value)} />
                  </Field>
                  <fieldset className="m-0 flex flex-wrap gap-3 border-0 p-0">
                    <legend className="mb-1 p-0 text-sm">Their sets (at least one)</legend>
                    {sets.map((s) => (
                      <label key={s} className="flex min-h-control items-center gap-2">
                        <input
                          type="checkbox"
                          checked={chosen.includes(s)}
                          onChange={(e) => setChosen((now) => (e.target.checked ? [...now, s] : now.filter((c) => c !== s)))}
                        />
                        {s}
                      </label>
                    ))}
                  </fieldset>
                  <Button type="submit" variant="primary" disabled={busy || Boolean(inFlight) || !invite || chosen.length === 0}>
                    Invite
                  </Button>
                </FormSection>
              </form>
            ),
          },
          {
            id: "new-set",
            label: "New set",
            content: (
              <form
                className="max-w-xl"
                onSubmit={ask({
                  kind: "set",
                  subject: made,
                  asked: [
                    { change: "describe", set: made, description: madeDescription },
                    { change: "grant", set: made, permission: madePermission },
                  ],
                  title: `Make the set ${made}?`,
                  lines: [`The set ${made}, "${madeDescription}", holding ${madePermission}.`],
                })}
              >
                <FormSection legend="New set" hint="Make a permission set: a named group of permissions that people can then be put in.">
                  <Field label="Name" help="Short, lower case, with dashes, like docs-reviewers. It cannot be renamed later.">
                    <input value={made} onChange={(e) => setMade(e.target.value.trim())} />
                  </Field>
                  <Field
                    label="What it is for"
                    help="One line people read when choosing sets, like Reviews documents before they are published."
                  >
                    <input value={madeDescription} onChange={(e) => setMadeDescription(e.target.value)} />
                  </Field>
                  <Field label="Its first permission" help="A set holds at least one permission. Add more later under Edit a set.">
                    <select value={madePermission} onChange={(e) => setMadePermission(e.target.value)}>
                      {permissions.map((p) => (
                        <option key={p}>{p}</option>
                      ))}
                    </select>
                  </Field>
                  <Button type="submit" disabled={busy || Boolean(inFlight) || !made || !madeDescription || !madePermission}>
                    Make the set
                  </Button>
                </FormSection>
              </form>
            ),
          },
          {
            id: "edit-set",
            label: "Edit a set",
            content: (
              <form
                className="max-w-xl"
                onSubmit={ask({
                  kind: "set",
                  subject: edited,
                  asked: editAsked,
                  title: `Change the set ${edited}?`,
                  lines: [
                    ...(description ? [`Its description becomes "${description}".`] : []),
                    ...(granted ? [`It holds ${granted} too.`] : []),
                  ],
                })}
              >
                <FormSection
                  legend="Edit a set"
                  hint="Change what a set is for, or give it one more permission. Everyone in the set gets the new permission."
                >
                  <Field label="Set" help="The set to change. Its people keep their place in it.">
                    <select value={edited} onChange={(e) => setEdited(e.target.value)}>
                      {sets.map((s) => (
                        <option key={s}>{s}</option>
                      ))}
                    </select>
                  </Field>
                  <Field label="New description" help="Leave empty to keep the description shown.">
                    <input
                      value={description}
                      placeholder={view.described?.[edited] ?? ""}
                      onChange={(e) => setDescription(e.target.value)}
                    />
                  </Field>
                  <Field
                    label="Add a permission"
                    help="Only permissions the set does not hold yet are offered. Taking a permission away is not done here."
                  >
                    <select value={granted} onChange={(e) => setGranted(e.target.value)}>
                      <option value="">None</option>
                      {permissions
                        .filter((p) => !(view.holds?.[edited] ?? []).some((h) => p.endsWith(`/${h}`)))
                        .map((p) => (
                          <option key={p}>{p}</option>
                        ))}
                    </select>
                  </Field>
                  <Button type="submit" disabled={busy || Boolean(inFlight) || editAsked.length === 0}>
                    Change the set
                  </Button>
                </FormSection>
              </form>
            ),
          },
        ]}
      />
      <ConfirmDialog
        open={pending !== null}
        title={pending?.title ?? ""}
        confirm="Confirm and apply"
        busy={busy}
        onConfirm={() => void confirm()}
        onCancel={() => setPending(null)}
      >
        <ul className="m-0 flex flex-col gap-1 pl-5">
          {(pending?.lines ?? []).map((line) => (
            <li key={line}>{line}</li>
          ))}
        </ul>
        <p className="m-0 text-sm text-muted">
          Confirming approves it: the engine opens one pull request, merges it once its checks pass, and applies it.
        </p>
      </ConfirmDialog>
    </div>
  );
}
