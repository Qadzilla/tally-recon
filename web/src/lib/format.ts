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
