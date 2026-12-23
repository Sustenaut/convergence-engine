// The freezes page (/freezes) while a freeze is current: the page as the engine has it now, read
// every 20 s (every 2 s while one of its Jobs runs: the page's clock says so in data-every), and the time left to the freeze's expected end, each second. The page itself is
// drawn by the engine (page.py); this only swaps in its newer <main> and fills #freeze-clock.
// It stops reading once a read shows no current freeze, which leaves the outcome in view.

export const EVERY_MS = 20_000;

/** "4:05 left", or "1:30 past its end", from the end (ISO-8601) and now (ms). */
export function left(until: string, now: number): string {
  const seconds = Math.round((Date.parse(until) - now) / 1000);
  const s = Math.abs(seconds);
  const said = `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
  return seconds >= 0 ? `${said} left` : `${said} past its end`;
}

/** The clock's text, from its data-until; false when the page holds no clock (no freeze current). */
export function tick(doc: Document, now: number): boolean {
  const clock = doc.getElementById("freeze-clock");
  if (!clock?.dataset.until) return false;
  clock.textContent = left(clock.dataset.until, now);
  return true;
}

/** How long until the next read, as the page now shown asks. */
export function every(doc: Document): number {
  return Number(doc.getElementById("freeze-clock")?.dataset.every) * 1000 || EVERY_MS;
}

/** One read of the page: its <main> in place of this one. Whether to go on reading: a read that
 * fails, or lands elsewhere (a sign-in page), keeps the page as it is and tries again later. */
export async function reload(doc: Document, fetcher: typeof fetch, now: number): Promise<boolean> {
  let answer: Response;
  try {
    answer = await fetcher(doc.location.pathname, { headers: { Accept: "text/html" }, credentials: "same-origin" });
  } catch {
    return true;
  }
  if (!answer.ok || answer.redirected) return true;
  const page = new DOMParser().parseFromString(await answer.text(), "text/html");
  const main = page.querySelector("main");
  const here = doc.querySelector("main");
  if (!main || !here) return true;
  here.replaceWith(doc.importNode(main, true));
  return tick(doc, now);
}

/** Started by the page's script: the clock each second, the page as often as it asks until no freeze is current. */
export function start(doc: Document, fetcher: typeof fetch, clock: () => number = Date.now): () => void {
  tick(doc, clock());
  let waited = 0;
  let reading = false;
  const second = setInterval(async () => {
    tick(doc, clock());
    waited += 1000;
    if (reading || waited < every(doc)) return;
    waited = 0;
    reading = true;
    if (!(await reload(doc, fetcher, clock()))) clearInterval(second);
    reading = false;
  }, 1000);
  return () => clearInterval(second);
}
