"use client";

import { ErrorBox, Loading } from "@/components/status";
import { api } from "@/lib/api";
import { renderMarkdown } from "@/lib/markdown";
import { useApi } from "@/lib/use-api";

export default function BriefPage() {
  const [brief] = useApi(() => api.brief());
  if (brief.state === "loading") return <Loading what="the brief" />;
  if (brief.state === "error") return <ErrorBox error={brief.error} />;
  const meta = brief.data.data.summary_meta as { source?: string; provider?: string; fallback_reason?: string | null };
  return (
    <>
      <div className="brief-meta">
        <span className="chip"><span className="dot dot-accent" />Brief</span>
        <span>
          Summary written by: {meta.source === "template" ? "the offline template" : `${meta.provider ?? "a model"}`}
          {meta.fallback_reason ? ` (fell back: ${meta.fallback_reason})` : ""}. Every figure is computed in code and checked.
        </span>
      </div>
      <article className="brief" data-testid="brief">{renderMarkdown(brief.data.data.markdown)}</article>
    </>
  );
}
