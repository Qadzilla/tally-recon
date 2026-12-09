// "Since your last visit" for the Today page.
//
// The API returns a `watermark` (the newest transaction it saw). We keep it in
// localStorage and send it back as `since` next time. Within one browser session the
// `since` is pinned in sessionStorage, so reloading the page keeps showing the same new
// items until you mark them as seen. Nothing here leaves the browser except `since`.

export const WATERMARK_KEY = "tally.watermark";
export const SESSION_KEY = "tally.since";

const listeners = new Set<() => void>();

function read(storage: Storage | undefined, key: string): string | null {
  try {
    return storage?.getItem(key) ?? null;
  } catch {
    return null; // storage can be disabled (private windows, strict settings)
  }
}

function write(storage: Storage | undefined, key: string, value: string): void {
  try {
    storage?.setItem(key, value);
  } catch {
    // Without storage every visit is a first visit; nothing else breaks.
  }
}

function stores(): { local?: Storage; session?: Storage } {
  return typeof window === "undefined" ? {} : { local: window.localStorage, session: window.sessionStorage };
}

/** The `since` for this session: "" means a first visit (no watermark yet). */
export function currentSince(): string {
  const { local, session } = stores();
  return read(session, SESSION_KEY) ?? read(local, WATERMARK_KEY) ?? "";
}

/** Record what this visit saw. The session keeps its `since`; the next session starts from `watermark`. */
export function recordVisit(since: string, watermark: string): void {
  const { local, session } = stores();
  if (read(session, SESSION_KEY) === null) write(session, SESSION_KEY, since);
  write(local, WATERMARK_KEY, watermark);
}

/** Mark everything up to `watermark` as seen, now. */
export function markSeen(watermark: string): void {
  const { local, session } = stores();
  write(session, SESSION_KEY, watermark);
  write(local, WATERMARK_KEY, watermark);
  listeners.forEach((l) => l());
}

export function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}
