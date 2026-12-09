// Pages that change the workspace's data tell the header, which shows where data comes from.
export const DATA_CHANGED = "tally:data-changed";

export function announceDataChange(): void {
  if (typeof window !== "undefined") window.dispatchEvent(new Event(DATA_CHANGED));
}
