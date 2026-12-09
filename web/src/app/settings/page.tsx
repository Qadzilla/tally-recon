"use client";

import { useId, useMemo, useState, type FormEvent } from "react";

import { BlockHead, ErrorBox, Loading, PageHead } from "@/components/status";
import {
  api,
  type Account,
  type AccountType,
  type ApiError,
  type Envelope,
  type ImportOut,
  type SettingsOut,
  type Vendor,
} from "@/lib/api";
import { announceDataChange } from "@/lib/data-events";
import { formatCount, formatMoney } from "@/lib/format";
import { filterVendors, ruleKeyword } from "@/lib/settings";
import { toApiError, useApi } from "@/lib/use-api";

const TYPE_LABELS: Record<string, string> = {
  checking: "Checking",
  savings: "Savings",
  credit_card: "Credit card",
  credit: "Credit",
};

const SOURCE_LABELS: Record<string, string> = {
  type: "from the transaction type",
  cache: "suggested by AI",
  llm: "suggested by AI",
  none: "no rule matched",
};

const PROFILES = [
  { id: "personal", label: "Personal", hint: "Groceries, Dining, Housing, Utilities…" },
  { id: "business", label: "Business", hint: "Software, Payroll, Cloud and hosting…" },
] as const;

// A change the API refused (422 or 403) is the person's to fix, not a failure of Tally.
function NotSaved({ error }: { error: ApiError }) {
  if (error.status !== 422 && error.status !== 403) return <ErrorBox error={error} />;
  return (
    <div className="error" role="alert" data-testid="not-saved">
      <strong>Not saved.</strong> <span>{error.message.charAt(0).toUpperCase() + error.message.slice(1)}.</span>
    </div>
  );
}

function dateRange(a: { first_date?: string | null; last_date?: string | null }): string {
  if (!a.first_date || !a.last_date) return "—";
  return a.first_date === a.last_date ? a.first_date : `${a.first_date} – ${a.last_date}`;
}

// -- import --------------------------------------------------------------------------

function ImportForm({ accounts, currency, onDone }: { accounts: Account[]; currency: string; onDone: (r: ImportOut) => void }) {
  const [name, setName] = useState(accounts[0]?.name ?? "");
  const [type, setType] = useState<AccountType | "">("");
  const [file, setFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<ApiError | null>(null);
  const [done, setDone] = useState<ImportOut | null>(null);

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!file || !name.trim()) return;
    setBusy(true);
    setFailure(null);
    setDone(null);
    try {
      const text = await file.text();
      const result = await api.importStatement(name.trim(), type || null, file.name, text);
      setDone(result.data);
      setFile(null);
      (e.target as HTMLFormElement).reset();
      onDone(result.data);
    } catch (err) {
      setFailure(toApiError(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="import-form" onSubmit={submit} data-testid="import-form">
      <div className="filters">
        <label>
          Account
          <input value={name} onChange={(e) => setName(e.target.value)} list="known-accounts" required
                 placeholder="BofA checking" maxLength={60} />
          <datalist id="known-accounts">
            {accounts.map((a) => <option key={a.id} value={a.name} />)}
          </datalist>
        </label>
        <label>
          Type
          <select value={type} onChange={(e) => setType(e.target.value as AccountType | "")}>
            <option value="">Work it out from the file</option>
            <option value="checking">Checking</option>
            <option value="savings">Savings</option>
            <option value="credit_card">Credit card</option>
          </select>
        </label>
        <label>
          Statement (CSV)
          <input type="file" accept=".csv,text/csv" required onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
        </label>
        <button type="submit" className="primary" disabled={busy || !file || !name.trim()}>
          {busy ? "Importing…" : "Import"}
        </button>
      </div>
      {failure ? <NotSaved error={failure} /> : null}
      {done ? (
        <div className="toast" role="status" data-testid="import-result">
          <strong>Imported.</strong>
          <span>
            {formatCount(done.added)} new transaction{done.added === 1 ? "" : "s"} in {done.account_name}
            {done.unchanged ? `, ${formatCount(done.unchanged)} already here` : ""}
            {done.first_date ? ` (${dateRange(done)})` : ""}.
            {done.skipped.length ? ` ${formatCount(done.skipped.length)} row${done.skipped.length === 1 ? "" : "s"} skipped.` : ""}
          </span>
        </div>
      ) : null}
      <p className="small muted">
        In your bank&apos;s online banking, open the account&apos;s activity, choose Download and pick the
        spreadsheet (CSV) format. Bank of America checking, savings and credit card exports are read as they
        come; other banks work when the file has date, description and amount columns. Importing the same
        file twice adds nothing. Amounts are in {currency}.
      </p>
    </form>
  );
}

function DataSection({ s, onImported }: { s: SettingsOut; onImported: (r: ImportOut) => void }) {
  const d = s.data;
  const currency = s.currency;
  return (
    <div className="block" data-testid="data-source">
      <BlockHead index="01" title="Data" aside={<span className="chip"><span className={d.kind === "sample" ? "dot dot-warn" : "dot dot-good"} />{d.kind === "sample" ? "sample data" : "your data"}</span>} />
      <p className="lede small">
        {d.label}. Updated {d.updated_at.slice(0, 10)}.
        {d.workspace ? <> Stored on this computer in <code className="mono">{d.workspace}</code>.</> : null}
      </p>
      <div className="table-wrap">
        <table data-testid="accounts">
          <thead>
            <tr><th>Account</th><th>Type</th><th className="num">Transactions</th><th>Dates</th><th className="num">Balance</th></tr>
          </thead>
          <tbody>
            {d.accounts.map((a) => (
              <tr key={a.id}>
                <td>{a.name}</td>
                <td>{TYPE_LABELS[a.type] ?? a.type}</td>
                <td className="num">{formatCount(a.transactions)}</td>
                <td className="tabular">{dateRange(a)}</td>
                <td className="num amount">
                  {a.balance_known ? formatMoney(a.balance_cents, currency) : <span className="muted" title="Card exports carry no balance">—</span>}
                  {a.balance_known && a.balance_as_of ? <div className="cell-sub">as of {a.balance_as_of}</div> : null}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {s.read_only ? null : d.kind === "bank_export" ? (
        <>
          <h3 className="sub-head">Import a statement</h3>
          <ImportForm accounts={d.accounts} currency={currency} onDone={onImported} />
        </>
      ) : (
        <p className="small muted">
          This folder holds {d.kind === "sample" ? "sample data" : "data from Rho"}, so statements cannot be imported
          into it. Start Tally on a folder of its own for your bank data (see the README), for example{" "}
          <code className="mono">tally --dir ~/Tally serve</code>.
        </p>
      )}
    </div>
  );
}

// -- categories ----------------------------------------------------------------------

function ProfileSection({ s, busy, run }: { s: SettingsOut; busy: boolean; run: Run }) {
  return (
    <div className="block" data-testid="profile">
      <BlockHead index="02" title="Profile" aside="which built-in categories and vendor rules apply" />
      <div className="segmented" role="radiogroup" aria-label="Profile">
        {PROFILES.map((p) => (
          <button key={p.id} type="button" role="radio" aria-checked={s.profile === p.id} aria-label={`${p.label}: ${p.hint}`}
                  className={s.profile === p.id ? "active" : ""} disabled={busy || s.read_only}
                  onClick={() => s.profile !== p.id && run(() => api.setProfile(p.id))}>
            <b>{p.label}</b>
            <span>{p.hint}</span>
          </button>
        ))}
      </div>
    </div>
  );
}

function CategoriesSection({ s, busy, run }: { s: SettingsOut; busy: boolean; run: Run }) {
  const [name, setName] = useState("");
  const own = new Set(s.categories);
  return (
    <div className="block" data-testid="categories">
      <BlockHead index="03" title="Categories" count={s.spend_categories.length}
                 aside="money in, transfers and bank fees come from the transaction type" />
      <div className="tags">
        {s.spend_categories.map((c) => (
          <span key={c} className={own.has(c) ? "tag own" : "tag"}>
            {c}
            {own.has(c) && !s.read_only ? (
              <button type="button" className="tag-remove" aria-label={`Remove ${c}`} disabled={busy}
                      onClick={() => run(() => api.setCategory(c, "remove"))}>×</button>
            ) : null}
          </span>
        ))}
      </div>
      {s.read_only ? null : (
        <form className="inline-form" onSubmit={(e) => { e.preventDefault(); if (name.trim()) run(() => api.setCategory(name.trim(), "add"), () => setName("")); }}>
          <label className="sr-only" htmlFor="new-category">New category</label>
          <input id="new-category" value={name} maxLength={48} placeholder="A category of your own, e.g. Pets"
                 onChange={(e) => setName(e.target.value)} />
          <button type="submit" disabled={busy || !name.trim()}>Add category</button>
        </form>
      )}
    </div>
  );
}

// -- vendors -------------------------------------------------------------------------

function NicknameEditor({ v, busy, onSave, onCancel }: { v: Vendor; busy: boolean; onSave: (name: string | null) => void; onCancel: () => void }) {
  const [text, setText] = useState(v.nickname ?? v.bank_name);
  const id = useId();
  return (
    <form className="inline-form" onSubmit={(e) => { e.preventDefault(); onSave(text.trim() || null); }}>
      <label className="sr-only" htmlFor={id}>Name for {v.bank_name}</label>
      <input id={id} autoFocus value={text} maxLength={48} onChange={(e) => setText(e.target.value)}
             onFocus={(e) => e.currentTarget.select()} onKeyDown={(e) => { if (e.key === "Escape") onCancel(); }} />
      <button type="submit" className="primary" disabled={busy}>Save</button>
      {v.nickname ? <button type="button" disabled={busy} onClick={() => onSave(null)}>Use bank name</button> : null}
      <button type="button" disabled={busy} onClick={onCancel}>Cancel</button>
    </form>
  );
}

function VendorRow({ v, s, ownKeywords, busy, run }: { v: Vendor; s: SettingsOut; ownKeywords: Set<string>; busy: boolean; run: Run }) {
  const [renaming, setRenaming] = useState(false);
  const fromType = v.category_source === "type";
  const ownRule = v.rule !== null && v.rule !== undefined && ownKeywords.has(v.rule);
  const how = v.category_source === "rule"
    ? (ownRule ? `your rule “${v.rule}”` : `built-in rule “${v.rule}”`)
    : SOURCE_LABELS[v.category_source] ?? v.category_source;
  return (
    <tr data-testid="vendor-row">
      <td>
        {renaming ? (
          <NicknameEditor v={v} busy={busy} onCancel={() => setRenaming(false)}
                          onSave={(name) => run(() => api.setNickname(v.bank_name, name), () => setRenaming(false))} />
        ) : (
          <>
            <span className="vendor-name">{v.nickname ?? v.bank_name}</span>
            {s.read_only ? null : <button type="button" className="link small" aria-label={`Rename ${v.nickname ?? v.bank_name}`} onClick={() => setRenaming(true)}>Rename</button>}
            {v.nickname ? <div className="cell-sub">bank: {v.bank_name}</div> : null}
          </>
        )}
      </td>
      <td>
        {fromType || s.read_only ? (
          <span>{v.category}</span>
        ) : (
          <select aria-label={`Category for ${v.nickname ?? v.bank_name}`} value={v.category} disabled={busy}
                  className={v.category === "Uncategorized" ? "unset" : ""}
                  onChange={(e) => {
                    const value = e.target.value;
                    if (value === "__clear") run(() => api.setRule(v.rule ?? ruleKeyword(v), null));
                    else if (value !== "Uncategorized") run(() => api.setRule(ruleKeyword(v), value));
                  }}>
            {v.category === "Uncategorized" ? <option value="Uncategorized">Choose…</option> : null}
            {s.spend_categories.includes(v.category) || v.category === "Uncategorized" ? null : <option value={v.category}>{v.category}</option>}
            {s.spend_categories.map((c) => <option key={c} value={c}>{c}</option>)}
            {ownRule ? <option value="__clear">Remove my rule</option> : null}
          </select>
        )}
        <div className="cell-sub">{how}</div>
      </td>
      <td className="num amount">{v.spent_cents ? formatMoney(v.spent_cents, s.currency) : <span className="muted">—</span>}
        {v.received_cents ? <div className="cell-sub">in {formatMoney(v.received_cents, s.currency)}</div> : null}
      </td>
      <td className="num">{formatCount(v.count)}</td>
      <td className="tabular">{v.last_date}</td>
    </tr>
  );
}

function VendorsSection({ s, busy, run }: { s: SettingsOut; busy: boolean; run: Run }) {
  const [query, setQuery] = useState("");
  const [onlyUnset, setOnlyUnset] = useState(false);
  const shown = useMemo(() => filterVendors(s.vendors, query, onlyUnset), [s.vendors, query, onlyUnset]);
  const ownKeywords = useMemo(() => new Set(s.rules.map((r) => r.keyword)), [s.rules]);
  return (
    <div className="block" data-testid="vendors">
      <BlockHead index="04" title="Vendors" count={s.vendors.length}
                 aside={`${formatCount(s.uncategorized)} uncategorized · ${formatCount(s.nicknames)} renamed`} />
      <div className="filters">
        <label>
          Search
          <input type="search" value={query} placeholder="Vendor name" onChange={(e) => setQuery(e.target.value)} />
        </label>
        <label className="check">
          <input type="checkbox" checked={onlyUnset} onChange={(e) => setOnlyUnset(e.target.checked)} />
          Uncategorized only
        </label>
        <span className="total">{formatCount(shown.length)} shown</span>
      </div>
      {shown.length === 0 ? (
        <div className="empty">{onlyUnset ? <><strong>Nothing uncategorized.</strong> Every vendor has a category.</> : "No vendor matches."}</div>
      ) : (
        <div className="table-wrap">
          <table className="vendor-table">
            <thead>
              <tr><th>Vendor</th><th>Category</th><th className="num">Spent</th><th className="num">Charges</th><th>Last</th></tr>
            </thead>
            <tbody>
              {shown.map((v) => <VendorRow key={v.bank_name} v={v} s={s} ownKeywords={ownKeywords} busy={busy} run={run} />)}
            </tbody>
          </table>
        </div>
      )}
      <p className="small muted">
        Choosing a category adds a rule: every vendor whose name contains the bank&apos;s name for it goes in that
        category, now and in future imports. Renaming changes only how a vendor is shown.
      </p>
    </div>
  );
}

function RulesSection({ s, busy, run }: { s: SettingsOut; busy: boolean; run: Run }) {
  return (
    <div className="block" data-testid="rules">
      <BlockHead index="05" title="Your rules" count={s.rules.length} aside="checked before the built-in rules" />
      {s.rules.length === 0 ? (
        <div className="empty">No rules of your own yet. Pick a category for a vendor above to add one.</div>
      ) : (
        <div className="table-wrap">
          <table>
            <thead><tr><th>Name contains</th><th>Category</th><th /></tr></thead>
            <tbody>
              {s.rules.map((r) => (
                <tr key={r.keyword}>
                  <td className="mono">{r.keyword}</td>
                  <td>{r.category}</td>
                  <td className="num">
                    {s.read_only ? null : (
                      <button type="button" className="danger" disabled={busy}
                              onClick={() => run(() => api.setRule(r.keyword, null))}>Delete</button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

// -- page ----------------------------------------------------------------------------

type Run = (change: () => Promise<Envelope<SettingsOut>>, after?: () => void) => void;

function PinnedSection({ s, busy, run }: { s: SettingsOut; busy: boolean; run: Run }) {
  return (
    <div className="block" data-testid="pinned-settings">
      <BlockHead index="06" title="Pinned questions" count={s.pinned.length} aside="answered on Today, without a model" />
      {s.pinned.length === 0 ? (
        <div className="empty">Nothing pinned. Ask a question, then choose Pin to Today under the answer.</div>
      ) : (
        <div className="table-wrap">
          <table>
            <tbody>
              {s.pinned.map((q) => (
                <tr key={q}>
                  <td>{q}</td>
                  <td className="num">
                    {s.read_only ? null : (
                      <button type="button" className="danger" disabled={busy} aria-label={`Unpin ${q}`}
                              onClick={() => run(() => api.setPinned(q, "unpin"))}>Unpin</button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function FirstImport({ onImported }: { onImported: (r: ImportOut) => void }) {
  return (
    <>
      <PageHead eyebrow="Getting started" title="Settings">
        <p className="lede">This folder has no data yet. Import a statement export from your bank to begin.</p>
      </PageHead>
      <div className="block" data-testid="first-import">
        <BlockHead index="01" title="Import a statement" />
        <ImportForm accounts={[]} currency="USD" onDone={onImported} />
      </div>
    </>
  );
}

export default function SettingsPage() {
  const [result, reload] = useApi(() => api.settings());
  const [fresh, setFresh] = useState<SettingsOut | null>(null);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<ApiError | null>(null);

  const run: Run = (change, after) => {
    setBusy(true);
    setFailure(null);
    change().then(
      (res) => {
        setFresh(res.data);
        after?.();
        announceDataChange();
      },
      (err: unknown) => setFailure(toApiError(err)),
    ).finally(() => setBusy(false));
  };

  function imported() {
    setFresh(null);
    reload();
    announceDataChange();
  }

  if (result.state === "loading") return <Loading what="settings" />;
  if (result.state === "error") {
    return result.error.code === "workspace_not_ready" ? <FirstImport onImported={imported} /> : <ErrorBox error={result.error} />;
  }
  const s = fresh ?? result.data.data;
  return (
    <>
      <PageHead eyebrow={<>{s.data.kind === "sample" ? "Sample data" : "Your data"} · {s.profile} profile</>} title="Settings">
        <p className="lede">Where the numbers come from, and how vendors are named and sorted into categories.</p>
      </PageHead>
      {s.read_only ? <div className="notice">This is a read-only demo; settings cannot be changed.</div> : null}
      {failure ? <NotSaved error={failure} /> : null}
      <DataSection s={s} onImported={imported} />
      <ProfileSection s={s} busy={busy} run={run} />
      <CategoriesSection s={s} busy={busy} run={run} />
      <VendorsSection s={s} busy={busy} run={run} />
      <RulesSection s={s} busy={busy} run={run} />
      <PinnedSection s={s} busy={busy} run={run} />
      {busy ? <span className="sr-only" role="status">Saving…</span> : null}
    </>
  );
}
