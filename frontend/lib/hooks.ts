"use client";

import {
  useCallback,
  useEffect,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";

import { ApiError, AuthError, api, isLoggedIn, subscribeToAuth } from "./api";
import type { Paginated } from "./types";

/**
 * Whether a session token exists: `null` until the browser has been read.
 *
 * The token lives in localStorage, which does not exist during prerendering, so
 * the server snapshot is deliberately `null` — that is what lets the UI show a
 * neutral "checking" state instead of flashing a signed-out view.
 */
export function useAuthStatus(): boolean | null {
  return useSyncExternalStore(
    subscribeToAuth,
    () => isLoggedIn(),
    () => null,
  );
}

interface Resource<T> {
  data: T | null;
  error: string | null;
  loading: boolean;
  reload: () => void;
}

/**
 * Fetch a GET endpoint, with manual reload and optional polling.
 *
 * Polling matters here: a queued post becomes published by a background worker,
 * with nothing to notify the browser. Without a refresh interval the queue page
 * would quietly show stale statuses.
 */
export function useResource<T>(
  path: string | null,
  { refreshMs }: { refreshMs?: number } = {},
): Resource<T> {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(Boolean(path));
  const [nonce, setNonce] = useState(0);
  const mounted = useRef(true);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const reload = useCallback(() => setNonce((n) => n + 1), []);

  useEffect(() => {
    if (!path) return;
    let cancelled = false;

    async function load(showSpinner: boolean) {
      if (showSpinner) setLoading(true);
      try {
        const result = await api<T>(path!);
        if (!cancelled && mounted.current) {
          setData(result);
          setError(null);
        }
      } catch (err) {
        if (cancelled || !mounted.current) return;
        if (err instanceof AuthError) {
          setError("Your session expired. Please sign in again.");
        } else {
          setError(err instanceof ApiError ? err.message : "Something went wrong.");
        }
      } finally {
        if (!cancelled && mounted.current) setLoading(false);
      }
    }

    load(true);

    if (!refreshMs) return () => { cancelled = true; };

    // Background refreshes must not flash a spinner over good data.
    const timer = setInterval(() => load(false), refreshMs);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [path, refreshMs, nonce]);

  // With no path there is nothing to wait for, whatever the last fetch left behind.
  return { data, error, loading: path ? loading : false, reload };
}

interface PaginatedResource<T> {
  items: T[];
  /** Total matching rows on the server, not just the ones loaded. */
  count: number;
  hasMore: boolean;
  loading: boolean;
  loadingMore: boolean;
  error: string | null;
  loadMore: () => void;
  reload: () => void;
}

/**
 * Fetch a DRF paginated list, following `next` on demand.
 *
 * `useResource` reads `.results` and drops `next`, which silently caps any
 * list at PAGE_SIZE — the published queue would just stop showing history with
 * no indication rows were missing.
 *
 * Every refresh re-fetches all loaded pages so statuses stay live across the
 * whole list rather than only the first page. Results are de-duplicated by id
 * because offset pagination shifts when a row is inserted mid-list.
 */
export function usePaginatedResource<T extends { id: number }>(
  path: string | null,
  { refreshMs }: { refreshMs?: number } = {},
): PaginatedResource<T> {
  const [urls, setUrls] = useState<string[]>(path ? [path] : []);
  const [items, setItems] = useState<T[]>([]);
  const [count, setCount] = useState(0);
  const [nextUrl, setNextUrl] = useState<string | null>(null);
  const [loading, setLoading] = useState(Boolean(path));
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [nonce, setNonce] = useState(0);

  // Switching filters is a different list, so start over from page one.
  const [activePath, setActivePath] = useState(path);
  if (path !== activePath) {
    setActivePath(path);
    setUrls(path ? [path] : []);
    setItems([]);
    setCount(0);
    setNextUrl(null);
    setLoading(Boolean(path));
  }

  const reload = useCallback(() => setNonce((n) => n + 1), []);

  const loadMore = useCallback(() => {
    setNextUrl((current) => {
      if (current) {
        setLoadingMore(true);
        setUrls((existing) =>
          existing.includes(current) ? existing : [...existing, current],
        );
      }
      return current;
    });
  }, []);

  useEffect(() => {
    if (!urls.length) return;
    let cancelled = false;

    async function load() {
      try {
        const collected: T[] = [];
        const seen = new Set<number>();
        let lastPage: Paginated<T> | null = null;

        for (const url of urls) {
          const page = await api<Paginated<T>>(url);
          for (const item of page.results) {
            if (!seen.has(item.id)) {
              seen.add(item.id);
              collected.push(item);
            }
          }
          lastPage = page;
        }

        if (cancelled) return;
        setItems(collected);
        setCount(lastPage?.count ?? collected.length);
        setNextUrl(lastPage?.next ?? null);
        setError(null);
      } catch (err) {
        if (cancelled) return;
        if (err instanceof AuthError) {
          setError("Your session expired. Please sign in again.");
        } else {
          setError(err instanceof ApiError ? err.message : "Something went wrong.");
        }
      } finally {
        if (!cancelled) {
          setLoading(false);
          setLoadingMore(false);
        }
      }
    }

    load();

    if (!refreshMs) {
      return () => {
        cancelled = true;
      };
    }
    const timer = setInterval(load, refreshMs);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [urls, refreshMs, nonce]);

  return {
    items,
    count,
    hasMore: Boolean(nextUrl),
    loading,
    loadingMore,
    error,
    loadMore,
    reload,
  };
}

/** Wrap a mutating call with pending + error state for a button. */
export function useAction<Args extends unknown[], T>(
  action: (...args: Args) => Promise<T>,
) {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // `run` is a stable identity, but the callback it invokes must always be the
  // latest one. Memoizing `action` itself would freeze the component state it
  // closes over — a composer would submit the body as it was on first render.
  const actionRef = useRef(action);
  useEffect(() => {
    actionRef.current = action;
  });

  const run = useCallback(async (...args: Args): Promise<T | undefined> => {
    setPending(true);
    setError(null);
    try {
      return await actionRef.current(...args);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Something went wrong.");
      return undefined;
    } finally {
      setPending(false);
    }
  }, []);

  return { run, pending, error, setError };
}
