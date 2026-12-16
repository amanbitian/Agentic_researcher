import { useEffect, useRef, type ReactNode } from "react";

const TONES: Record<string, string> = {
  completed: "text-good", supported: "text-good", covered: "text-good", complete_under_rubric: "text-good", ok: "text-good", done: "text-good",
  running: "text-teal", planning: "text-teal", leased: "text-teal", queued: "text-teal",
  partial: "text-warn", partially_supported: "text-warn", paused: "text-warn", needs_review: "text-warn", weak: "text-warn", degraded: "text-warn",
  cancelling: "text-warn", disputed: "text-warn", contested: "text-warn", awaiting_approval: "text-warn", cancelled_with_results: "text-warn",
  failed: "text-bad", unsupported: "text-bad", stale: "text-bad", unavailable: "text-bad", unanswered: "text-bad",
};

export const Status = ({ value }: { value: string }) => (
  <span className={`inline-block whitespace-nowrap rounded border border-current/30 px-1.5 py-0.5 text-xs ${TONES[value] ?? "text-mute"}`}>
    {value.replaceAll("_", " ")}
  </span>
);

export const Page = ({ title, actions, children }: { title: string; actions?: ReactNode; children: ReactNode }) => (
  <div className="mx-auto max-w-6xl space-y-4 p-4 md:p-6">
    <div className="flex flex-wrap items-center justify-between gap-3">
      <h1 className="text-xl font-semibold">{title}</h1>
      <div className="flex flex-wrap gap-2">{actions}</div>
    </div>
    {children}
  </div>
);

export const Card = ({ title, children, actions }: { title?: string; children: ReactNode; actions?: ReactNode }) => (
  <section className="card" aria-label={title}>
    {(title || actions) && (
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        {title && <h2 className="text-sm font-semibold">{title}</h2>}
        <div className="flex flex-wrap gap-2">{actions}</div>
      </div>
    )}
    {children}
  </section>
);

export const ErrorBox = ({ message }: { message?: string | null }) =>
  message ? <div role="alert" className="rounded-md border border-red-900 bg-red-950/40 px-3 py-2 text-sm text-bad">{message}</div> : null;

export const Note = ({ children, tone = "text-mute" }: { children: ReactNode; tone?: string }) => <p className={`text-sm ${tone}`}>{children}</p>;

export const Loading = () => <p className="text-sm text-mute" role="status">Loading…</p>;

export function Pager({ total, limit, offset, onChange }: { total: number; limit: number; offset: number; onChange: (offset: number) => void }) {
  if (total <= limit) return null;
  return (
    <div className="mt-3 flex items-center gap-3 text-sm text-mute">
      <button className="btn" disabled={offset === 0} onClick={() => onChange(Math.max(0, offset - limit))}>Previous</button>
      <span>{offset + 1}–{Math.min(offset + limit, total)} of {total}</span>
      <button className="btn" disabled={offset + limit >= total} onClick={() => onChange(offset + limit)}>Next</button>
    </div>
  );
}

export function Drawer({ title, onClose, children }: { title: string; onClose: () => void; children: ReactNode }) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null;
    ref.current?.focus();
    const key = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
      if (event.key === "Tab" && ref.current) {
        const items = ref.current.querySelectorAll<HTMLElement>("a[href],button:not(:disabled),input,select,textarea");
        if (!items.length) return;
        const first = items[0], last = items[items.length - 1];
        if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
        else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
      }
    };
    document.addEventListener("keydown", key);
    return () => {
      document.removeEventListener("keydown", key);
      previous?.focus();
    };
    // focus is taken once per opening
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  return (
    <div className="fixed inset-0 z-20 flex justify-end bg-black/60" onClick={onClose}>
      <div ref={ref} role="dialog" aria-modal="true" aria-label={title} tabIndex={-1}
        className="h-full w-full max-w-2xl overflow-y-auto border-l border-ink-700 bg-ink-900 p-5" onClick={(e) => e.stopPropagation()}>
        <div className="mb-4 flex items-start justify-between gap-3">
          <h2 className="text-lg font-semibold">{title}</h2>
          <button className="btn" onClick={onClose}>Close</button>
        </div>
        {children}
      </div>
    </div>
  );
}

export const when = (value?: string | null) => (value ? new Date(value).toLocaleString() : "—");
export const num = (value?: number | null, digits = 0) => (value === null || value === undefined ? "unavailable" : value.toLocaleString(undefined, { maximumFractionDigits: digits }));
