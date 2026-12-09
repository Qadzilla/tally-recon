"use client";

import { type FormEvent, useState } from "react";

import { ErrorBox, PageHead } from "@/components/status";
import { api, type AnswerOut, type ApiError } from "@/lib/api";
import { withCitations } from "@/lib/citations";
import { isPinned } from "@/lib/pinned";
import { toApiError, useApi } from "@/lib/use-api";

const EXAMPLES = [
  "How much cash do we have?",
  "What is our runway?",
  "How much did we spend on AWS last month?",
  "Who were our top 5 vendors in October 2026?",
  "Are there any duplicate charges?",
  "How many matches need review?",
  "Should we cut our ad spend?",
];

export default function AskPage() {
  const [question, setQuestion] = useState("");
  const [answer, setAnswer] = useState<AnswerOut | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [busy, setBusy] = useState(false);
  const [settings] = useApi(() => api.settings());
  const [pinned, setPinned] = useState<string[] | null>(null);
  const [pinError, setPinError] = useState<ApiError | null>(null);
  const loaded = settings.state === "ready" ? settings.data.data : null;
  const pins = pinned ?? loaded?.pinned ?? [];
  const canPin = loaded !== null && !loaded.read_only;

  async function pin(q: string, action: "pin" | "unpin") {
    setPinError(null);
    try {
      setPinned((await api.setPinned(q, action)).data.pinned);
    } catch (err) {
      setPinError(toApiError(err));
    }
  }

  async function submit(q: string) {
    if (!q.trim()) return;
    setBusy(true);
    setError(null);
    try {
      setAnswer((await api.ask(q.trim())).data);
    } catch (err) {
      setError(toApiError(err));
    } finally {
      setBusy(false);
    }
  }

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    void submit(question);
  }

  return (
    <div className="ask-layout">
      <PageHead eyebrow="Ask" title="Ask your bank data">
        <p className="lede">
          Answers cite the transactions they come from. Questions the data cannot answer (forecasts, advice, other
          systems) are refused.
        </p>
      </PageHead>
      <form className="ask-form" onSubmit={onSubmit}>
        <input aria-label="Question" placeholder="How much did we spend on Notion in October 2026?" value={question}
               onChange={(e) => setQuestion(e.target.value)} maxLength={500} />
        <button className="primary" type="submit" disabled={busy || !question.trim()}>Ask</button>
      </form>
      <div className="examples">
        {[...pins, ...EXAMPLES.filter((e) => !isPinned(pins, e))].map((q) => (
          <button key={q} type="button" onClick={() => { setQuestion(q); void submit(q); }} disabled={busy}>{q}</button>
        ))}
      </div>
      {error ? <ErrorBox error={error} /> : null}
      {busy ? <p className="loading" role="status">Thinking…</p> : null}
      {answer && !busy ? (
        <section className={answer.refused ? "answer refused" : "answer"} data-testid="answer">
          <p className="answer-text">{withCitations(answer.answer)}</p>
          {canPin && !answer.refused ? (
            <div className="pin-row">
              {isPinned(pins, answer.question) ? (
                <>
                  <span className="chip"><span className="dot dot-good" />Pinned to Today</span>
                  <button type="button" onClick={() => void pin(answer.question, "unpin")}>Unpin</button>
                </>
              ) : (
                <button type="button" onClick={() => void pin(answer.question, "pin")}>Pin to Today</button>
              )}
            </div>
          ) : null}
          {pinError ? (
            <p className="error" role="alert" data-testid="not-pinned">
              <strong>Not pinned.</strong> {pinError.message.charAt(0).toUpperCase() + pinError.message.slice(1)}.
            </p>
          ) : null}
          <div className="meta">
            {answer.refused ? "Refused. " : `${answer.citations.length} citation(s). `}
            Answered by {answer.source === "offline" ? "the offline answerer" : `${answer.provider} (${answer.model ?? "unknown model"})`};
            prompt {answer.prompt}.{answer.fallback_reason ? ` Note: ${answer.fallback_reason}` : ""}
          </div>
        </section>
      ) : null}
    </div>
  );
}
