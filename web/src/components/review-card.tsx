"use client";

import { useState } from "react";

import type { Match } from "@/lib/api";
import { formatBps, formatMoney, label } from "@/lib/format";

import { Badge } from "./status";

export interface ReviewCardProps {
  match: Match;
  readOnly: boolean;
  busy: boolean;
  onDecide: (verdict: "accept" | "reject", note: string) => void;
}

export function ReviewCard({ match, readOnly, busy, onDecide }: ReviewCardProps) {
  const [note, setNote] = useState("");
  return (
    <article className="item" data-testid="review-item" data-match-id={match.id}>
      <div className="item-head">
        <strong>{formatMoney(match.bank_amount, match.currency)}</strong>
        <Badge tone="neutral">{match.source}</Badge>
        <Badge tone="neutral">{label(match.tier)}</Badge>
        <span className="muted">{label(match.shape)}</span>
        <span className="spacer" />
        <span className="muted">confidence {formatBps(match.confidence_bps)}</span>
      </div>
      <ul className="reasons">
        {(match.review_reasons ?? []).map((r) => <li key={r}>{r}</li>)}
      </ul>
      <ul className="why">
        {match.explanation.map((e) => <li key={e}>{e}</li>)}
      </ul>
      <div className="ids">
        match {match.id} · bank {match.bank_ids.join(", ")} · records {match.record_ids.join(", ")} · difference{" "}
        {formatMoney(match.amount_difference, match.currency)}
      </div>
      <div className="actions">
        <input aria-label={`Note for ${match.id}`} placeholder="Note (optional)" value={note}
               onChange={(e) => setNote(e.target.value)} disabled={readOnly || busy} />
        <button className="primary" onClick={() => onDecide("accept", note)} disabled={readOnly || busy}>Accept</button>
        <button className="danger" onClick={() => onDecide("reject", note)} disabled={readOnly || busy}>Reject</button>
      </div>
    </article>
  );
}
