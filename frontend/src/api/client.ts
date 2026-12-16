const KEY = "ar_token";

export function initToken(): void {
  const match = location.hash.match(/^#token=([A-Za-z0-9_\-]+)/);
  if (match) {
    localStorage.setItem(KEY, match[1]);
    history.replaceState(null, "", location.pathname + "#/");
  }
}
export const getToken = () => localStorage.getItem(KEY) ?? "";
export const setToken = (value: string) => localStorage.setItem(KEY, value.trim());

export class ApiError extends Error {
  constructor(public status: number, public kind: string, message: string) {
    super(message);
  }
}

const headers = (extra?: HeadersInit): Headers => {
  const h = new Headers(extra);
  h.set("Authorization", `Bearer ${getToken()}`);
  return h;
};

async function request(path: string, init: RequestInit = {}): Promise<Response> {
  let response: Response;
  try {
    response = await fetch(`/api/v1${path}`, { ...init, headers: headers(init.headers) });
  } catch (error) {
    if ((error as Error).name === "AbortError") throw error;
    throw new ApiError(0, "offline", "Cannot reach the backend. Is `python -m app` running?");
  }
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new ApiError(response.status, body?.error?.type ?? "http", body?.error?.message ?? `HTTP ${response.status}`);
  }
  return response;
}

export async function api<T = any>(path: string, method = "GET", body?: unknown, signal?: AbortSignal, extra?: Record<string, string>): Promise<T> {
  const init: RequestInit = { method, signal, headers: extra };
  if (body instanceof FormData) init.body = body;
  else if (body !== undefined) {
    init.body = JSON.stringify(body);
    init.headers = { "Content-Type": "application/json", ...extra };
  }
  const response = await request(path, init);
  return (response.status === 204 ? undefined : await response.json()) as T;
}

export async function download(path: string, filename: string): Promise<void> {
  const blob = await (await request(path)).blob();
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export interface RunEvent { id: number; type: string; ts: string; payload: Record<string, any> }

/** Server-sent events over fetch (EventSource cannot send the token). Reconnects from the last id. */
export function streamEvents(runId: string, onEvents: (events: RunEvent[]) => void, onState: (state: "live" | "reconnecting" | "ended") => void): () => void {
  const controller = new AbortController();
  let cursor = 0;
  let queue: RunEvent[] = [];
  let timer: number | undefined;
  const flush = () => {
    timer = undefined;
    if (queue.length) onEvents(queue);
    queue = [];
  };
  (async () => {
    let delay = 500;
    while (!controller.signal.aborted) {
      try {
        const response = await request(`/runs/${runId}/stream`, { signal: controller.signal, headers: { "Last-Event-ID": String(cursor) } });
        onState("live");
        delay = 500;
        const reader = response.body!.pipeThrough(new TextDecoderStream()).getReader();
        let buffer = "";
        for (;;) {
          const { value, done } = await reader.read();
          if (done) break;
          buffer += value;
          const frames = buffer.split("\n\n");
          buffer = frames.pop()!;
          for (const frame of frames) {
            if (frame.startsWith("event: end")) {
              flush();
              onState("ended");
              return;
            }
            const data = frame.split("\n").find((line) => line.startsWith("data: "));
            if (!data) continue;
            const event = JSON.parse(data.slice(6)) as RunEvent;
            if (event.id <= cursor) continue;
            cursor = event.id;
            queue.push(event);
          }
          if (queue.length && timer === undefined) timer = window.setTimeout(flush, 250);
        }
      } catch {
        if (controller.signal.aborted) return;
      }
      onState("reconnecting");
      await new Promise((resolve) => setTimeout(resolve, delay));
      delay = Math.min(delay * 2, 10_000);
    }
  })();
  return () => {
    controller.abort();
    window.clearTimeout(timer);
  };
}
