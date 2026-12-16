import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError } from "../api/client";

/** Server data lives here only; previous data stays on screen while it is refreshed. */
export function useApi<T = any>(path: string | null, interval = 0) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [tick, setTick] = useState(0);
  const lastPath = useRef<string | null>(null);
  const lastBody = useRef("");

  useEffect(() => {
    if (path === null) return;
    if (lastPath.current !== path) {
      lastPath.current = path;
      lastBody.current = "";
      setData(null);
    }
    const controller = new AbortController();
    api<T>(path, "GET", undefined, controller.signal)
      .then((value) => {
        const body = JSON.stringify(value);
        if (body !== lastBody.current) {
          lastBody.current = body;
          setData(value);
        }
        setError(null);
      })
      .catch((reason) => {
        if (reason.name !== "AbortError") setError(reason);
      });
    const timer = interval ? window.setTimeout(() => setTick((t) => t + 1), interval) : undefined;
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [path, tick, interval]);

  const reload = useCallback(() => setTick((t) => t + 1), []);
  return { data, error, reload, loading: data === null && error === null && path !== null };
}

/** Run a mutation once at a time and surface its error. */
export function useAction() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const run = useCallback(async (work: () => Promise<unknown>) => {
    setBusy(true);
    setError("");
    try {
      await work();
      return true;
    } catch (reason) {
      setError((reason as Error).message);
      return false;
    } finally {
      setBusy(false);
    }
  }, []);
  return { busy, error, run };
}
