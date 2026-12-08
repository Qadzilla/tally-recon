"use client";

import { useEffect, useEffectEvent, useState } from "react";

import type { ApiError, Page } from "./api";
import { toApiError } from "./use-api";

export interface Paged<T> {
  items: T[];
  total: number | null;
  loading: boolean;
  error: ApiError | null;
  hasMore: boolean;
  loadMore: () => void;
  restart: () => void;
}

interface State<T> {
  key: string;
  items: T[];
  total: number;
  cursor: string | null;
  error: ApiError | null;
}

// Accumulates pages from a cursor-paginated endpoint, starting again whenever `key`
// (the filters) changes or `restart` is called. A stale cursor (the data changed, for
// example after a review decision) also starts again from the first page.
export function usePaged<T>(fetchPage: (cursor: string | null) => Promise<Page<T>>, key = ""): Paged<T> {
  const [generation, setGeneration] = useState(0);
  const requestKey = `${key}#${generation}`;
  const [state, setState] = useState<State<T> | null>(null);
  const [moreLoading, setMoreLoading] = useState(false);
  const first = useEffectEvent(() => fetchPage(null));

  useEffect(() => {
    let live = true;
    first().then(
      (page) =>
        live && setState({ key: requestKey, items: page.data, total: page.total, cursor: page.next_cursor, error: null }),
      (err: unknown) =>
        live && setState({ key: requestKey, items: [], total: 0, cursor: null, error: toApiError(err) }),
    );
    return () => {
      live = false;
    };
  }, [requestKey]);

  const current = state?.key === requestKey ? state : null;

  function loadMore() {
    if (!current?.cursor) return;
    setMoreLoading(true);
    fetchPage(current.cursor).then(
      (page) => {
        setState((old) =>
          old && old.key === requestKey
            ? { ...old, items: [...old.items, ...page.data], total: page.total, cursor: page.next_cursor }
            : old,
        );
        setMoreLoading(false);
      },
      (err: unknown) => {
        const apiError = toApiError(err);
        if (apiError.code === "stale_cursor") {
          setGeneration((g) => g + 1);
        } else {
          setState((old) => (old ? { ...old, error: apiError } : old));
        }
        setMoreLoading(false);
      },
    );
  }

  return {
    items: current?.items ?? [],
    total: current ? current.total : null,
    loading: current === null || moreLoading,
    error: current?.error ?? null,
    hasMore: Boolean(current?.cursor),
    loadMore,
    restart: () => setGeneration((g) => g + 1),
  };
}
