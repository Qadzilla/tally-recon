"use client";

import { type FormEvent, useState } from "react";

import { ErrorBox, PageHead } from "@/components/status";
import { api, type AnswerOut, type ApiError } from "@/lib/api";
import { withCitations } from "@/lib/citations";
import { toApiError } from "@/lib/use-api";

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
        {EXAMPLES.map((q) => (
          <button key={q} type="button" onClick={() => { setQuestion(q); void submit(q); }} disabled={busy}>{q}</button>
        ))}
      </div>
      {error ? <ErrorBox error={error} /> : null}
      {busy ? <p className="loading" role="status">Thinking…</p> : null}
      {answer && !busy ? (
        <section className={answer.refused ? "answer refused" : "answer"} data-testid="answer">
          <p className="answer-text">{withCitations(answer.answer)}</p>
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
