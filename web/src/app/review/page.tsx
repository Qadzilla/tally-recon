"use client";

import { useEffect, useRef, useState } from "react";

import { ReviewCard, type ReviewCardHandle } from "@/components/review-card";
import { ErrorBox, Loading, PageHead } from "@/components/status";
import { api, type ApiError, type Match } from "@/lib/api";
import { useApi, toApiError } from "@/lib/use-api";
import { useKeys } from "@/lib/use-keys";
import { usePaged } from "@/lib/use-paged";

const SHORTCUTS: [string, string][] = [
  ["j", "next"],
  ["k", "previous"],
  ["a", "accept"],
  ["r", "reject"],
  ["n", "add a note"],
  ["esc", "leave the note"],
];

export default function ReviewPage() {
  const [health] = useApi(() => api.health());
  const readOnly = health.state === "ready" && health.data.data.read_only;
  const queue = usePaged<Match>((cursor) => api.review(cursor));
  const [busy, setBusy] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [failure, setFailure] = useState<ApiError | null>(null);
  const [cursor, setCursor] = useState(0);
  const cards = useRef(new Map<string, ReviewCardHandle>());

  // After a decision the queue reloads and the next match slides into the same place,
  // so the selection stays put; it is clamped when the queue gets shorter.
  const selected = queue.items.length ? Math.min(cursor, queue.items.length - 1) : -1;
  const current = selected >= 0 ? queue.items[selected] : undefined;

  useEffect(() => {
    if (!current) return;
    document.querySelector(`[data-match-id="${CSS.escape(current.id)}"]`)?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }, [current]);

  function move(step: number) {
    if (step > 0 && selected === queue.items.length - 1 && queue.hasMore && !queue.loading) queue.loadMore();
    setCursor(Math.max(0, Math.min(queue.items.length - 1, selected + step)));
  }

  useKeys({
    j: () => move(1),
    ArrowDown: () => move(1),
    k: () => move(-1),
    ArrowUp: () => move(-1),
    // Holding a key down must not decide a run of matches, so auto-repeat is ignored.
    a: (e) => !e.repeat && current && busy === null && cards.current.get(current.id)?.decide("accept"),
    r: (e) => !e.repeat && current && busy === null && cards.current.get(current.id)?.decide("reject"),
    n: () => current && cards.current.get(current.id)?.focusNote(),
  });

  async function decide(match: Match, verdict: "accept" | "reject", note: string) {
    setBusy(match.id);
    setFailure(null);
    try {
      const result = await api.decide(match.id, verdict, note);
      const waiting = result.data.summary.sources.reduce((n, s) => n + s.needs_review, 0);
      setMessage(`${verdict === "accept" ? "Accepted" : "Rejected"} ${match.id}. The reconciliation re-ran; ${waiting} still need review.`);
      queue.restart();
    } catch (err) {
      setFailure(toApiError(err));
    } finally {
      setBusy(null);
    }
  }

  return (
    <>
      <PageHead eyebrow="Review" title="Review queue">
        <p className="lede">
          Matches that the trust rules did not accept on their own. Decisions are saved, written to the audit log and
          applied on every later run.
        </p>
      </PageHead>
      {readOnly ? <div className="notice">This is a read-only demo; decisions are disabled.</div> : null}
      {message ? <div className="toast" role="status">{message}</div> : null}
      {failure ? <ErrorBox error={failure} /> : null}
      {queue.error ? <ErrorBox error={queue.error} /> : null}
      {queue.total !== null ? (
        <div className="list-meta">
          <p data-testid="review-total">{queue.total} waiting for review</p>
          <ul className="shortcuts" aria-label="Keyboard shortcuts">
            {SHORTCUTS.map(([key, what]) => <li key={key}><kbd>{key}</kbd>{what}</li>)}
          </ul>
        </div>
      ) : null}
      {queue.loading && queue.items.length === 0 ? <Loading what="the review queue" /> : null}
      {queue.total === 0 ? <div className="empty"><strong>All clear.</strong> Nothing to review.</div> : null}
      <div className="list">
        {queue.items.map((m, i) => (
          <ReviewCard key={m.id} match={m} readOnly={readOnly} busy={busy !== null} selected={i === selected}
                      onSelect={() => setCursor(i)}
                      ref={(handle) => {
                        if (handle) cards.current.set(m.id, handle);
                        else cards.current.delete(m.id);
                      }}
                      onDecide={(verdict, note) => void decide(m, verdict, note)} />
        ))}
      </div>
      {queue.hasMore ? <button className="more" onClick={queue.loadMore} disabled={queue.loading}>Load more</button> : null}
    </>
  );
}
