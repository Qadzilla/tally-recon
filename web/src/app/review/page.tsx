"use client";

import { useState } from "react";

import { ReviewCard } from "@/components/review-card";
import { ErrorBox, Loading, PageHead } from "@/components/status";
import { api, type ApiError, type Match } from "@/lib/api";
import { useApi, toApiError } from "@/lib/use-api";
import { usePaged } from "@/lib/use-paged";

export default function ReviewPage() {
  const [health] = useApi(() => api.health());
  const readOnly = health.state === "ready" && health.data.data.read_only;
  const queue = usePaged<Match>((cursor) => api.review(cursor));
  const [busy, setBusy] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [failure, setFailure] = useState<ApiError | null>(null);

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
          <span className="eyebrow">Accept or reject · add a note for the audit log</span>
        </div>
      ) : null}
      {queue.loading && queue.items.length === 0 ? <Loading what="the review queue" /> : null}
      {queue.total === 0 ? <p>Nothing to review.</p> : null}
      <div className="list">
        {queue.items.map((m) => (
          <ReviewCard key={m.id} match={m} readOnly={readOnly} busy={busy !== null}
                      onDecide={(verdict, note) => void decide(m, verdict, note)} />
        ))}
      </div>
      {queue.hasMore ? <button className="more" onClick={queue.loadMore} disabled={queue.loading}>Load more</button> : null}
    </>
  );
}
