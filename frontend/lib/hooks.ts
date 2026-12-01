"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError } from "./api";

export interface Resource<T> {
  data: T | null; error: ApiError | null; loading: boolean; reload: () => void;
}

/** Fetch a resource, optionally polling while `pollWhile(data)` is true. Polling stops on
 *  unmount and backs off after errors, so a stopped backend never causes a request storm. */
export function useResource<T>(fetcher: (() => Promise<T>) | null, deps: unknown[],
                               opts: { pollMs?: number; pollWhile?: (d: T) => boolean } = {}): Resource<T> {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [loading, setLoading] = useState<boolean>(!!fetcher);
  const [tick, setTick] = useState(0);
  const fetcherRef = useRef(fetcher);
  fetcherRef.current = fetcher;
  const optsRef = useRef(opts);
  optsRef.current = opts;

  useEffect(() => {
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let failures = 0;
    const run = async () => {
      const f = fetcherRef.current;
      if (!f) { setLoading(false); return; }
      try {
        const d = await f();
        if (cancelled) return;
        failures = 0;
        setData(d); setError(null);
        const { pollMs, pollWhile } = optsRef.current;
        if (pollMs && (!pollWhile || pollWhile(d))) timer = setTimeout(run, pollMs);
      } catch (e) {
        if (cancelled) return;
        failures += 1;
        setError(e instanceof ApiError ? e : new ApiError(0, String(e)));
        const { pollMs } = optsRef.current;
        if (pollMs && failures < 5) timer = setTimeout(run, pollMs * 2 ** failures);
      } finally {
        if (!cancelled) setLoading(false);
      }
    };
    setLoading(true);
    run();
    return () => { cancelled = true; if (timer) clearTimeout(timer); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, tick]);

  const reload = useCallback(() => setTick((t) => t + 1), []);
  return { data, error, loading, reload };
}

export const isActive = (s: string | undefined | null) => s === "PENDING" || s === "RUNNING";

/** W1: whether a CSS media query matches (false on the server and where matchMedia is unavailable). One layout is
 *  rendered at a time, so content never exists twice in the DOM. */
export function useMediaQuery(query: string): boolean {
  const [matches, setMatches] = useState(false);
  useEffect(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") return;
    const mq = window.matchMedia(query);
    const update = () => setMatches(mq.matches);
    update();
    mq.addEventListener?.("change", update);
    return () => mq.removeEventListener?.("change", update);
  }, [query]);
  return matches;
}
