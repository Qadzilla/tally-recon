"use client";

import { useCallback, useEffect, useEffectEvent, useState } from "react";

import { ApiError } from "./api";

export type Load<T> =
  | { state: "loading" }
  | { state: "error"; error: ApiError }
  | { state: "ready"; data: T };

export function toApiError(err: unknown): ApiError {
  if (err instanceof ApiError) return err;
  const message = err instanceof Error ? err.message : String(err);
  return new ApiError(0, "network", `Could not reach the Tally API (${message}). Is \`tally serve\` running?`);
}

// Loads once per `key` (and again on reload). A result is shown only for the request
// that produced it, so a slow earlier response never overwrites a newer one.
export function useApi<T>(load: () => Promise<T>, key = ""): [Load<T>, () => void] {
  const [tick, setTick] = useState(0);
  const requestKey = `${key}#${tick}`;
  const [result, setResult] = useState<{ key: string; value: Load<T> } | null>(null);
  const run = useEffectEvent(() => load());

  useEffect(() => {
    let live = true;
    run().then(
      (data) => live && setResult({ key: requestKey, value: { state: "ready", data } }),
      (err: unknown) => live && setResult({ key: requestKey, value: { state: "error", error: toApiError(err) } }),
    );
    return () => {
      live = false;
    };
  }, [requestKey]);

  const value: Load<T> = result?.key === requestKey ? result.value : { state: "loading" };
  const reload = useCallback(() => setTick((t) => t + 1), []);
  return [value, reload];
}
