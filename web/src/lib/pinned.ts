// Answers end with the IDs they cite, in square brackets. On Today the answer is read at
// a glance, so the IDs are counted rather than listed.
export function withoutCitations(answer: string): string {
  return answer.replace(/\s*\[[^\]]*\]\s*$/, "");
}

export function isPinned(pinned: readonly string[], question: string): boolean {
  const q = question.split(/\s+/).filter(Boolean).join(" ").toLowerCase();
  return pinned.some((p) => p.toLowerCase() === q);
}
