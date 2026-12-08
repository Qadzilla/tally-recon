// Money arrives as integer minor units (cents). Formatting uses integer arithmetic only,
// so a figure on screen is exactly the figure the API computed.

const SYMBOLS: Record<string, string> = { USD: "$", EUR: "€", GBP: "£" };

function group(whole: number): string {
  return whole.toString().replace(/\B(?=(\d{3})+(?!\d))/g, ",");
}

export function formatCents(cents: number, currency = "USD"): string {
  if (!Number.isSafeInteger(cents)) {
    throw new RangeError(`not an integer amount of cents: ${cents}`);
  }
  const sign = cents < 0 ? "-" : "";
  const abs = Math.abs(cents);
  const whole = Math.trunc(abs / 100);
  const minor = (abs % 100).toString().padStart(2, "0");
  const symbol = SYMBOLS[currency];
  const body = `${group(whole)}.${minor}`;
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
