"use client";

import { type Ref, useImperativeHandle, useRef, useState } from "react";

import type { Match } from "@/lib/api";
import { formatBps, formatMoney, label } from "@/lib/format";

import { Badge, Meter } from "./status";

export interface ReviewCardHandle {
  decide: (verdict: "accept" | "reject") => void;
  focusNote: () => void;
}

export interface ReviewCardProps {
  match: Match;
  readOnly: boolean;
  busy: boolean;
  onDecide: (verdict: "accept" | "reject", note: string) => void;
  selected?: boolean;
  onSelect?: () => void;
  ref?: Ref<ReviewCardHandle>;
}

export function ReviewCard({ match, readOnly, busy, onDecide, selected = false, onSelect, ref }: ReviewCardProps) {
  const [note, setNote] = useState("");
  const noteInput = useRef<HTMLInputElement>(null);
  const disabled = readOnly || busy;
  useImperativeHandle(ref, () => ({
    decide: (verdict) => {
      if (!disabled) onDecide(verdict, note);
    },
    focusNote: () => noteInput.current?.focus(),
  }), [disabled, note, onDecide]);
  const confidence = Math.max(0, Math.min(10000, match.confidence_bps));
  return (
    <article className={selected ? "item review selected" : "item review"} data-testid="review-item"
             data-match-id={match.id} aria-current={selected ? "true" : undefined} onPointerDown={onSelect}
             onFocus={onSelect}>
      <div className="review-main">
        <div className="item-head">
          <strong className="review-amount">{formatMoney(match.bank_amount, match.currency)}</strong>
          <span className="spacer" />
          <Badge tone="neutral">{match.source}</Badge>
          <Badge tone="neutral">{label(match.tier)}</Badge>
          <span className="tag">{label(match.shape)}</span>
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
      </div>
      <div className="review-side">
        <div className="confidence">
          <span className="muted">confidence {formatBps(match.confidence_bps)}</span>
          <Meter thin label={`confidence ${formatBps(match.confidence_bps)}`}
                 parts={[
                   { name: "confidence", value: confidence, color: confidence >= 9000 ? "var(--good)" : confidence >= 7000 ? "var(--series-1)" : "var(--series-3)" },
                   { name: "rest", value: 10000 - confidence, color: "transparent" },
                 ]} />
        </div>
        <div className="actions">
          <input ref={noteInput} aria-label={`Note for ${match.id}`} placeholder="Note (optional)" value={note}
                 onChange={(e) => setNote(e.target.value)} disabled={disabled}
                 onKeyDown={(e) => { if (e.key === "Escape") e.currentTarget.blur(); }} />
          <button className="primary" onClick={() => onDecide("accept", note)} disabled={disabled}>Accept</button>
          <button className="danger" onClick={() => onDecide("reject", note)} disabled={disabled}>Reject</button>
        </div>
      </div>
    </article>
  );
}
