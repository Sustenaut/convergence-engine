// What the engine's /access endpoints give (src/convergence/access.py, changes.py, history.py).

/** One change to the access config, as a proposal carries it. */
export type Asked =
  | { change: "join" | "leave"; address: string; set: string }
  | { change: "add-person"; address: string; sets: string[] }
  | { change: "describe"; set: string; description: string }
  | { change: "grant"; set: string; permission: string };

/** A confirmed change: its pull request, its Fulfil's run, and where it is. */
export type ChangeView = {
  id: string;
  kind: string;
  subject: string;
  asked: Asked[];
  lines: string[];
  by: string;
  started_at: string;
  step: string;
  ended: boolean;
  said: string;
  pull: { number?: number; url?: string; branch?: string };
  run: string;
  cancel: { by?: string; at?: string; why?: string };
  history: { step: string; at: string; said: string }[];
};

export type Viewer = { address?: string; may_propose?: boolean; why?: string; may_remove?: boolean };

export type Check = { state: string; summary: string; lines: string[]; checked_at: string; fix: string };

/** A person's latest Remove person or Put back (or Resend invitation). */
export type Removal = {
  kind?: "remove" | "restore" | "resend";
  run: string;
  state: string;
  ended: boolean;
  why: string;
  started_at: string;
  switched_off_at?: string;
  deleted_on?: string;
  sets?: string[];
  put_back_at?: string;
  pull?: { queued?: boolean; error?: string };
};

/** GET /access: the whole config, the converger's last check, the change in flight, who is looking. */
export type AccessView = {
  problem?: string;
  repository?: string;
  controllers?: string[];
  people?: { address: string; sets: string[] }[];
  sets?: string[];
  described?: Record<string, string>;
  holds?: Record<string, string[]>;
  permissions?: string[];
  declared_problem?: string;
  blob?: string;
  commit?: string;
  viewer?: Viewer;
  switched_off?: string[];
  removals?: Record<string, Removal>;
  check?: Check;
  holder?: ChangeView | null;
  frozen?: Frozen | null;
};

/** A freeze's hold on the change lock (the engine's freezes.py): auth is being updated. */
export type Frozen = { what: string; until: string; said: string };

/** GET /access/people: one page of the Team tab. */
export type PeoplePage = {
  people: { address: string; slug: string; sets: string[]; controller: boolean; switched_off: boolean }[];
  total: number;
  page: number;
  pages: number;
  domains: string[];
  sets: string[];
  described: Record<string, string>;
  holds: Record<string, string[]>;
};

/** GET /access/SLUG: one person's access. */
export type PersonView = {
  address: string;
  slug: string;
  controller: boolean;
  sets: string[];
  available: string[];
  described: Record<string, string>;
  holds: Record<string, string[]>;
  switched_off: boolean;
  removal?: Removal | null;
  resend?: Removal | null;
  viewer: Viewer;
  blob: string;
  repository: string;
  holder?: ChangeView | null;
  frozen?: Frozen | null;
};

/** One line of a person's Log. */
export type LogEntry =
  | ({ type: "change"; at: string } & ChangeView)
  | {
      type: "commit";
      at: string;
      sha: string;
      url: string;
      title: string;
      before: string[] | null;
      after: string[] | null;
      fulfil: { id: string; state: string; url: string } | null;
    }
  | { type: "run"; at: string; title: string; state: string; ended: boolean; run: string; by: string }
  | { type: "problem"; at: string; said: string };

/** What the access pages ask the engine (api.ts's, unless a test gives its own). */
export type AccessClient = {
  people: (query: string) => Promise<PeoplePage>;
  log: (slug: string) => Promise<{ entries: LogEntry[] }>;
  change: (body: { kind: string; subject: string; asked: Asked[]; blob: string }) => Promise<ChangeView>;
  changeState: (id: string) => Promise<ChangeView>;
  cancel: (id: string) => Promise<ChangeView>;
  remove: (address: string) => Promise<{ id: string; run: string }>;
  restore: (address: string) => Promise<{ id: string; run: string }>;
  resend: (address: string) => Promise<{ id: string; run: string }>;
};
