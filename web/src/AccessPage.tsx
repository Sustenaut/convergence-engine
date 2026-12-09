import { Callout, MembershipMatrix, Panel, Tag, type MembershipRow, type Tone } from "@sustenaut/ui";

/** What /access gives: the access config's people and sets, its controllers, and the access
 *  converger's last check. */
export type AccessView = {
  problem?: string;
  repository?: string;
  controllers?: string[];
  people?: { address: string; sets: string[] }[];
  sets?: string[];
  described?: Record<string, string>;
  check?: { state: string; summary: string; lines: string[]; checked_at: string; fix: string };
};

// A check's state as a tag: ready, a difference to apply or report, or not known.
const TONES: Record<string, Tone> = { ready: "success", missing: "danger", drift: "danger", blocked: "danger" };

/** The team's access, read only: who is in which permission set as the config says, and what
 *  the converger's last check found in the realm. Changes come in a later step. */
export function AccessPage({ view }: { view: AccessView }) {
  const check = view.check;
  const rows: MembershipRow[] = (view.people ?? []).map((p) => ({
    key: p.address,
    name: p.address,
    cells: Object.fromEntries((view.sets ?? []).map((s) => [s, { member: p.sets.includes(s) }])),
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
          <MembershipMatrix
            caption="People and their permission sets, as the access config gives them"
            columns={(view.sets ?? []).map((s) => ({ key: s, header: s, note: view.described?.[s] || undefined }))}
            rows={rows}
          />
          <p className="m-0 flex flex-wrap items-center gap-2">
            <span className="text-muted">Controllers, changed by hand:</span>
            {(view.controllers ?? []).map((c) => (
              <Tag key={c} tone="success">
                {c}
              </Tag>
            ))}
          </p>
        </>
      )}
    </div>
  );
}
