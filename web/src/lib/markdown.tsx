import type { ReactNode } from "react";

// A renderer for the small Markdown subset the brief uses: headings, bullets, tables,
// paragraphs and **bold**. It builds React elements (never raw HTML), so text from the
// API cannot inject markup.

function inline(text: string, key: string): ReactNode[] {
  return text.split(/(\*\*[^*]+\*\*)/g).map((part, i) =>
    part.startsWith("**") && part.endsWith("**") && part.length > 4 ? (
      <strong key={`${key}-${i}`}>{part.slice(2, -2)}</strong>
    ) : (
      part
    ),
  );
}

function cells(row: string): string[] {
  return row.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());
}

export function renderMarkdown(source: string): ReactNode[] {
  const lines = source.split("\n");
  const out: ReactNode[] = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i] ?? "";
    const key = `md-${i}`;
    const heading = /^(#{1,3})\s+(.*)$/.exec(line);
    if (heading) {
      const level = heading[1]?.length ?? 1;
      const content = inline(heading[2] ?? "", key);
      out.push(level === 1 ? <h1 key={key}>{content}</h1> : level === 2 ? <h2 key={key}>{content}</h2> : <h3 key={key}>{content}</h3>);
      i += 1;
    } else if (line.startsWith("- ")) {
      const items: ReactNode[] = [];
      while (i < lines.length && (lines[i] ?? "").startsWith("- ")) {
        items.push(<li key={`${key}-${items.length}`}>{inline((lines[i] ?? "").slice(2), `${key}-${items.length}`)}</li>);
        i += 1;
      }
      out.push(<ul key={key}>{items}</ul>);
    } else if (line.startsWith("|")) {
      const rows: string[] = [];
      while (i < lines.length && (lines[i] ?? "").startsWith("|")) {
        rows.push(lines[i] ?? "");
        i += 1;
      }
      const [head, , ...body] = rows;
      out.push(
        <table key={key}>
          <thead>
            <tr>{cells(head ?? "").map((c, j) => <th key={j}>{inline(c, `${key}-h${j}`)}</th>)}</tr>
          </thead>
          <tbody>
            {body.map((row, r) => (
              <tr key={r}>{cells(row).map((c, j) => <td key={j}>{inline(c, `${key}-${r}-${j}`)}</td>)}</tr>
            ))}
          </tbody>
        </table>,
      );
    } else if (line.trim() === "") {
      i += 1;
    } else {
      const para: string[] = [];
      while (i < lines.length && (lines[i] ?? "").trim() !== "" && !/^(#|- |\|)/.test(lines[i] ?? "")) {
        para.push(lines[i] ?? "");
        i += 1;
      }
      out.push(<p key={key}>{inline(para.join(" "), key)}</p>);
    }
  }
  return out;
}
