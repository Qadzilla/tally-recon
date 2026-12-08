// Money arrives as an integer number of minor units (cents for USD, yen for JPY, fils
// for KWD). Formatting uses integer arithmetic only, so a figure on screen is exactly the
// figure the API computed, written the way the Python side writes it.

// Must agree with MINOR_UNITS and CURRENCY_SYMBOLS in python/src/tally/models/money.py;
// tests/models/test_web_format_tables.py checks that. Currencies not listed use 2.
export const MINOR_UNITS: Record<string, number> = {
  BHD: 3, CLP: 0, ISK: 0, JOD: 3, JPY: 0, KRW: 0, KWD: 3, OMR: 3, TND: 3, VND: 0,
};
export const SYMBOLS: Record<string, string> = { USD: "$", EUR: "€", GBP: "£", JPY: "¥" };

function group(whole: number): string {
  return whole.toString().replace(/\B(?=(\d{3})+(?!\d))/g, ",");
}

export function formatMoney(minor: number, currency = "USD"): string {
  if (!Number.isSafeInteger(minor)) {
    throw new RangeError(`not an integer amount of minor units: ${minor}`);
  }
  const places = MINOR_UNITS[currency] ?? 2;
  const scale = 10 ** places;
  const sign = minor < 0 ? "-" : "";
  const abs = Math.abs(minor);
  const whole = group(Math.trunc(abs / scale));
  const body = places === 0 ? whole : `${whole}.${(abs % scale).toString().padStart(places, "0")}`;
  const symbol = SYMBOLS[currency];
  return symbol ? `${sign}${symbol}${body}` : `${sign}${body} ${currency}`;
}

// Basis points (1/100 of a percent) to a percentage with one decimal, truncated.
export function formatBps(bps: number): string {
  const sign = bps < 0 ? "-" : "";
  const abs = Math.abs(Math.trunc(bps));
  return `${sign}${Math.trunc(abs / 100)}.${Math.trunc((abs % 100) / 10)}%`;
}

export function formatCount(n: number): string {
  return group(n);
}

export function shortId(id: string): string {
  return id.length > 13 ? `${id.slice(0, 8)}…${id.slice(-4)}` : id;
}

export function label(value: string): string {
  const text = value.replaceAll("_", " ");
  return text.charAt(0).toUpperCase() + text.slice(1);
}

// Parse an amount typed by a person ("2500", "2,500.00", "$2,500") into integer minor
// units without floating point. Returns null for anything else, including more decimal
// places than the currency has, misplaced commas, signs, or zero.
export function parseMoney(text: string, currency = "USD"): number | null {
  const places = MINOR_UNITS[currency] ?? 2;
  const symbol = SYMBOLS[currency];
  let s = text.trim();
  if (symbol && s.startsWith(symbol)) s = s.slice(symbol.length).trim();
  if (s.includes(",")) {
    if (!/^\d{1,3}(,\d{3})+(\.\d*)?$/.test(s)) return null;
    s = s.replaceAll(",", "");
  }
  const m = /^(\d+)(?:\.(\d*))?$/.exec(s);
  if (!m) return null;
  const frac = m[2] ?? "";
  if (frac.length > places) return null;
  const minor = Number(m[1]) * 10 ** places + Number(frac.padEnd(places, "0") || "0");
  return Number.isSafeInteger(minor) && minor > 0 ? minor : null;
}

// Basis points to a whole percentage, truncated ("82%").
export function formatPct(bps: number): string {
  return `${Math.trunc(bps / 100)}%`;
}

export function ordinal(n: number): string {
  const rem100 = n % 100;
  if (rem100 >= 11 && rem100 <= 13) return `${n}th`;
  return `${n}${{ 1: "st", 2: "nd", 3: "rd" }[n % 10] ?? "th"}`;
}

// Minor units to plain editable text ("2500", "2500.50"), no symbol or grouping.
export function toMajorText(minor: number, currency = "USD"): string {
  const places = MINOR_UNITS[currency] ?? 2;
  const scale = 10 ** places;
  const whole = Math.trunc(minor / scale);
  const frac = Math.abs(minor % scale);
  return frac === 0 || places === 0 ? String(whole) : `${whole}.${frac.toString().padStart(places, "0")}`;
}

// "2026-11" to "Nov 2026" (or "November 2026"), and "2026-12-05" to "Dec 5". Dates are
// calendar dates in the business time zone, so they are formatted as UTC to stay put.
export function monthLabel(key: string, month: "short" | "long" = "short"): string {
  const m = /^(\d{4})-(\d{2})$/.exec(key);
  if (!m) return key;
  return new Intl.DateTimeFormat("en-US", { month, year: "numeric", timeZone: "UTC" })
    .format(new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, 1)));
}

export function dayLabel(iso: string): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso);
  if (!m) return iso;
  return new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", timeZone: "UTC" })
    .format(new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]))));
}
