import type { ReactNode } from "react";

// Transaction (a UUID, or bx- for an imported statement), alert (a_) and match (m_) IDs
// in answer text become small chips showing the first characters; the full ID is in the
// title and stays copyable.
const ID = /([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|bx-[0-9a-f]{20}|a_[0-9a-f]{16}|m_[0-9a-f]{16})/g;

export function withCitations(text: string): ReactNode[] {
  return text.split(ID).map((part, i) =>
    i % 2 === 1 ? (
      <span key={i} className="cite" title={part}>
        {part.slice(0, 8)}
      </span>
    ) : (
      part
    ),
  );
}
