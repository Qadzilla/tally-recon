import type { components } from "./api-types";

export type Schemas = components["schemas"];
export type Match = Schemas["Match"];
export type Alert = Schemas["Alert"];
export type ReconSummary = Schemas["ReconSummary"];
export type Health = Schemas["Health"];
export type BriefOut = Schemas["BriefOut"];
export type TodayFacts = Schemas["TodayFacts"];
export type SubscriptionsFacts = Schemas["SubscriptionsFacts"];
export type Subscription = Schemas["Subscription"];
export type BudgetsFacts = Schemas["BudgetsFacts"];
export type CategoryBudget = Schemas["CategoryBudget"];
export type AnswerOut = Schemas["AnswerOut"];
export type DecisionResult = Schemas["DecisionResult"];
export type UnmatchedBank = Schemas["UnmatchedBank"];
export type UnmatchedRecord = Schemas["UnmatchedRecord"];
export type SettingsOut = Schemas["SettingsOut"];
export type Vendor = Schemas["VendorOut"];
export type Account = Schemas["AccountOut"];
export type ImportOut = Schemas["ImportOut"];
export type PinnedFacts = Schemas["PinnedFacts"];
export type AccountType = "checking" | "savings" | "credit_card";

export interface Page<T> {
  schema_version: string;
  data: T[];
  next_cursor: string | null;
  total: number;
}

export interface Envelope<T> {
  schema_version: string;
  data: T;
  next_cursor?: string | null;
}

export const SCHEMA_MAJOR = "1";

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

// "/" means the API is on the page's own origin: the static build that `tally serve
// --dashboard` serves next to the API.
export function apiBase(configured = process.env.NEXT_PUBLIC_TALLY_API): string {
  if (configured === "/" && typeof window !== "undefined") return window.location.origin;
  return (configured ?? "http://127.0.0.1:8000").replace(/\/+$/, "");
}

type Params = Record<string, string | number | null | undefined>;

export function buildUrl(base: string, path: string, params: Params = {}): string {
  const url = new URL(base + path);
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== "") {
      url.searchParams.set(key, String(value));
    }
  }
  return url.toString();
}

async function parse<T>(response: Response): Promise<T> {
  let body: unknown;
  try {
    body = await response.json();
  } catch {
    throw new ApiError(response.status, "bad_response", `The API returned ${response.status} without JSON.`);
  }
  if (!response.ok) {
    const error = (body as { error?: { code?: string; message?: string } }).error;
    const detail = (body as { detail?: unknown }).detail;
    throw new ApiError(
      response.status,
      error?.code ?? "http_error",
      error?.message ?? (typeof detail === "string" ? detail : `Request failed with ${response.status}.`),
    );
  }
  const version = (body as { schema_version?: string }).schema_version ?? "";
  if (version.split(".")[0] !== SCHEMA_MAJOR) {
    throw new ApiError(response.status, "schema_version", `Unsupported API schema version "${version}".`);
  }
  return body as T;
}

export async function get<T>(path: string, params?: Params, fetcher: typeof fetch = fetch): Promise<T> {
  const response = await fetcher(buildUrl(apiBase(), path, params), { cache: "no-store" });
  return parse<T>(response);
}

export async function post<T>(path: string, body: unknown, fetcher: typeof fetch = fetch): Promise<T> {
  const response = await fetcher(buildUrl(apiBase(), path), {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  });
  return parse<T>(response);
}

export const api = {
  health: () => get<Envelope<Health>>("/v1/health"),
  reconciliation: () => get<Envelope<ReconSummary>>("/v1/reconciliation"),
  unmatchedBank: (cursor?: string | null, source?: string) =>
    get<Page<UnmatchedBank>>("/v1/reconciliation/unmatched-bank", { cursor, source, limit: 25 }),
  unmatchedRecords: (cursor?: string | null, source?: string) =>
    get<Page<UnmatchedRecord>>("/v1/reconciliation/unmatched-records", { cursor, source, limit: 25 }),
  review: (cursor?: string | null, source?: string) =>
    get<Page<Match>>("/v1/review", { cursor, source, limit: 20 }),
  decide: (matchId: string, verdict: "accept" | "reject", note: string) =>
    post<Envelope<DecisionResult>>(`/v1/review/${encodeURIComponent(matchId)}/${verdict}`, { note }),
  alerts: (cursor?: string | null, type?: string, severity?: string) =>
    get<Page<Alert>>("/v1/alerts", { cursor, type, severity, limit: 25 }),
  today: (since?: string | null) => get<Envelope<TodayFacts>>("/v1/today", { since }),
  subscriptions: () => get<Envelope<SubscriptionsFacts>>("/v1/subscriptions"),
  budgets: (month?: string | null) => get<Envelope<BudgetsFacts>>("/v1/budgets", { month }),
  setBudget: (category: string, monthlyCents: number | null) =>
    post<Envelope<BudgetsFacts>>("/v1/budgets", { category, monthly_cents: monthlyCents }),
  settings: () => get<Envelope<SettingsOut>>("/v1/settings"),
  setProfile: (profile: "business" | "personal") =>
    post<Envelope<SettingsOut>>("/v1/settings/profile", { profile }),
  setCategory: (name: string, action: "add" | "remove") =>
    post<Envelope<SettingsOut>>("/v1/settings/categories", { name, action }),
  setNickname: (bankName: string, nickname: string | null) =>
    post<Envelope<SettingsOut>>("/v1/settings/nicknames", { bank_name: bankName, nickname }),
  setRule: (keyword: string, category: string | null) =>
    post<Envelope<SettingsOut>>("/v1/settings/rules", { keyword, category }),
  importStatement: (accountName: string, accountType: AccountType | null, filename: string, text: string) =>
    post<Envelope<ImportOut>>("/v1/import", {
      account_name: accountName,
      account_type: accountType,
      filename,
      text,
    }),
  pinned: () => get<Envelope<PinnedFacts>>("/v1/pinned"),
  setPinned: (question: string, action: "pin" | "unpin") =>
    post<Envelope<SettingsOut>>("/v1/settings/pinned", { question, action }),
  brief: () => get<Envelope<BriefOut>>("/v1/brief"),
  ask: (question: string) => post<Envelope<AnswerOut>>("/v1/ask", { question }),
};
