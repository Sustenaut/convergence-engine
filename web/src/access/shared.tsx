// What the Team access page and a person's page share: the URL as the page's state, the change in
// flight (followed until it ends), and a refusal shown as the engine said it.
import { useEffect, useRef, useState } from "react";
import { Button, Callout, Tag, type Tone } from "@sustenaut/ui";
import { Refused } from "../api";
import type { AccessClient, ChangeView, Frozen } from "./types";

/** Where the page reads and writes its query: the browser's, unless a test gives its own. */
export type Place = { search: () => string; replace: (url: string) => void };

export const browserPlace: Place = {
  search: () => window.location.search,
  replace: (url: string) => window.history.replaceState(null, "", url),
};

/** The page's state as its URL's query: read once, and each change written back in place. */
export function useQuery(place: Place, path: string) {
  const [query, setQuery] = useState(() => new URLSearchParams(place.search()));
  const update = (change: (q: URLSearchParams) => void) => {
    const next = new URLSearchParams(query);
    change(next);
    setQuery(next);
    const text = next.toString();
    place.replace(text ? `${path}?${text}` : path);
  };
  return [query, update] as const;
}

export type Said = { tone: Tone; text: string; lines?: string[]; href?: string };

export function said(e: unknown): Said {
  const refused = e instanceof Refused ? e : new Refused(String(e));
  return { tone: "danger", text: refused.message, lines: refused.lines };
}

export function SaidCallout({ said: s }: { said: Said | null }) {
  if (!s) return null;
  return (
    <Callout tone={s.tone}>
      {s.href ? (
        <a href={s.href} target="_blank" rel="noreferrer">
          {s.text}
        </a>
      ) : (
        s.text
      )}
      {s.lines && s.lines.length > 0 && (
        <ul className="mt-2 mb-0 pl-5 text-sm">
          {s.lines.map((line) => (
            <li key={line}>{line}</li>
          ))}
        </ul>
      )}
    </Callout>
  );
}

const STEPS: Record<string, string> = {
  opened: "Pull request opened, waiting for its checks",
  merged: "Merged, checking the plan",
  fulfilling: "Fulfil running",
  applied: "Applied",
  failed: "Failed",
  cancelled: "Cancelled",
  "not-cancelled": "Not cancelled",
  "needs-approval": "Waiting for a person's approval",
};
const TONES: Record<string, Tone> = {
  applied: "success",
  failed: "danger",
  cancelled: "warning",
  "not-cancelled": "warning",
  "needs-approval": "warning",
};

/** Polls a change in flight every `every` ms until it ends; the latest view of it. */
export function useFollowed(change: ChangeView, client: AccessClient, every = 3000) {
  const [now, setNow] = useState(change);
  useEffect(() => setNow(change), [change]);
  useEffect(() => {
    if (now.ended) return;
    const timer = setTimeout(() => {
      client
        .changeState(now.id)
        .then(setNow)
        .catch(() => setNow({ ...now })); // asked again after the next wait
    }, every);
    return () => clearTimeout(timer);
  }, [now, client, every]);
  return now;
}

/** A confirmed change, as a Log line or the State tab shows it: what it does, its pull request and
 *  run, and where it is, with a spinner while it is in flight; Request cancel when `mayCancel`. */
export function ChangeLine({
  change,
  client,
  mayCancel,
  every,
  onEnd,
}: {
  change: ChangeView;
  client: AccessClient;
  mayCancel?: boolean;
  every?: number;
  onEnd?: (change: ChangeView) => void;
}) {
  const now = useFollowed(change, client, every);
  const [problem, setProblem] = useState<Said | null>(null);
  const told = useRef(change.ended);
  useEffect(() => {
    if (now.ended && !told.current) {
      told.current = true;
      onEnd?.(now);
    }
  }, [now, onEnd]);
  const cancel = async () => {
    try {
      await client.cancel(now.id);
      setProblem(null);
    } catch (e) {
      setProblem(said(e));
    }
  };
  return (
    <div className="flex flex-col gap-1.5" aria-live="polite">
      <span className="flex flex-wrap items-center gap-2">
        {!now.ended && (
          <span
            role="progressbar"
            aria-label="In flight"
            className="inline-block size-4 animate-spin rounded-full border-2 border-rule border-t-primary"
          />
        )}
        <Tag tone={TONES[now.step] ?? "neutral"}>{STEPS[now.step] ?? now.step}</Tag>
        <span className="font-semibold">{describe(now)}</span>
        <span className="text-sm text-muted">
          by {now.by}, {now.started_at}
        </span>
      </span>
      <span className="flex flex-wrap gap-3 text-sm">
        {now.pull.url && (
          <a href={now.pull.url} target="_blank" rel="noreferrer">
            Pull request #{now.pull.number}
          </a>
        )}
        {now.run && (
          <a href={now.run} target="_blank" rel="noreferrer">
            Its Fulfil run
          </a>
        )}
      </span>
      {now.said && now.ended && <span className="text-sm">{now.said}</span>}
      {now.cancel.by && !now.ended && (
        <span className="text-sm text-muted">
          Cancel requested by {now.cancel.by}
          {now.cancel.why ? ` (${now.cancel.why})` : ""}: waiting to see whether it could be cancelled.
        </span>
      )}
      {mayCancel && !now.ended && !now.cancel.by && (
        <span>
          <Button size="small" variant="warning" onClick={() => void cancel()}>
            Request cancel
          </Button>
        </span>
      )}
      <SaidCallout said={problem} />
    </div>
  );
}

/** What a change does, in a few words. */
export function describe(change: ChangeView): string {
  const parts = change.asked.map((a) => {
    if (a.change === "join") return `put ${a.address} in ${a.set}`;
    if (a.change === "add-person") return `invite ${a.address} into ${a.sets.join(", ")}`;
    if (a.change === "describe") return `describe ${a.set}`;
    if (a.change === "grant") return `put ${a.permission} in ${a.set}`;
    return `take ${a.address} out of ${a.set}`;
  });
  return parts.join("; ") || change.kind;
}

/** Shows a disabled control's reason on hover: a wrapper, since a disabled button gets no hover. */
export function Why({ why, children }: { why?: string; children: React.ReactNode }) {
  return why ? (
    <span title={why} className="inline-flex">
      {children}
    </span>
  ) : (
    <>{children}</>
  );
}

/** The sentence a freeze puts on every access action: "auth is being updated: access changes are
 *  paused until 13:45 (your time)", the end in the reader's own time zone. */
export function frozenSaid(frozen: Frozen): string {
  const end = new Date(frozen.until);
  const clock = Number.isNaN(end.getTime())
    ? "it ends"
    : `${end.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hourCycle: "h23" })} (your time)`;
  return `${frozen.what} is being updated: access changes are paused until ${clock}.`;
}

/** The banner while a freeze holds the lock: Save and Remove person wait, and say why. */
export function FrozenBanner({ frozen }: { frozen?: Frozen | null }) {
  if (!frozen) return null;
  return <Callout tone="warning">{frozenSaid(frozen)}</Callout>;
}
