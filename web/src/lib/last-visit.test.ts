import { beforeEach, describe, expect, it, vi } from "vitest";

import { SESSION_KEY, WATERMARK_KEY, currentSince, markSeen, recordVisit, subscribe } from "./last-visit";

describe("last visit", () => {
  beforeEach(() => {
    localStorage.clear();
    sessionStorage.clear();
  });

  it("is a first visit when nothing is stored", () => {
    expect(currentSince()).toBe("");
  });

  it("pins the session's since while the next visit starts from the new watermark", () => {
    recordVisit("", "2026-11-30T21:51:57Z");
    // Same session: still a first visit, so a reload shows the same new items.
    expect(currentSince()).toBe("");
    // A new session (sessionStorage is per tab) starts from the stored watermark.
    sessionStorage.clear();
    expect(currentSince()).toBe("2026-11-30T21:51:57Z");
  });

  it("does not move the session's since on later loads", () => {
    recordVisit("2026-11-28T00:00:00Z", "2026-11-30T00:00:00Z");
    recordVisit("2026-11-30T00:00:00Z", "2026-12-01T00:00:00Z");
    expect(sessionStorage.getItem(SESSION_KEY)).toBe("2026-11-28T00:00:00Z");
    expect(localStorage.getItem(WATERMARK_KEY)).toBe("2026-12-01T00:00:00Z");
  });

  it("mark as seen moves both and notifies subscribers", () => {
    const listener = vi.fn();
    const unsubscribe = subscribe(listener);
    markSeen("2026-12-01T09:00:00Z");
    expect(currentSince()).toBe("2026-12-01T09:00:00Z");
    expect(localStorage.getItem(WATERMARK_KEY)).toBe("2026-12-01T09:00:00Z");
    expect(listener).toHaveBeenCalledOnce();
    unsubscribe();
  });
});
