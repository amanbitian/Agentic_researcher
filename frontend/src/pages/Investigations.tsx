import { memo, useEffect, useState } from "react";
import { api, streamEvents, type RunEvent } from "../api/client";
import { useAction, useApi } from "../hooks/useApi";
import { Card, ErrorBox, Loading, Note, Page, Pager, Status, num, when } from "../components/ui";

const ACTIVE = ["queued", "planning", "running", "cancelling"];
const FINISHED = ["completed", "partial", "failed", "cancelled"];
const STAGES = ["plan", "search", "fetch", "extract", "verify", "assess", "synthesize", "publish"];
const DOT: Record<string, string> = { done: "bg-good", leased: "bg-teal", pending: "bg-ink-600", failed: "bg-bad", cancelled: "bg-warn" };

export default function Investigations({ id }: { id: string }) {
  return id ? <Detail key={id} id={id} /> : <List />;
}

function List() {
  const [offset, setOffset] = useState(0);
  const [status, setStatus] = useState("");
  const [q, setQ] = useState("");
  const runs = useApi<any>(`/runs?limit=20&offset=${offset}&status=${status}&q=${encodeURIComponent(q)}`, 4000);
  return (
    <Page title="Investigations">
      <Card>
        <div className="mb-3 flex flex-wrap gap-2">
          <input aria-label="Filter by goal" className="field !w-72" placeholder="Filter by goal" value={q} onChange={(e) => { setQ(e.target.value); setOffset(0); }} />
          <select aria-label="Filter by status" className="field !w-48" value={status} onChange={(e) => { setStatus(e.target.value); setOffset(0); }}>
            <option value="">All statuses</option>
            {["queued", "planning", "running", "paused", "completed", "partial", "failed", "cancelled"].map((s) => <option key={s}>{s}</option>)}
          </select>
        </div>
        <ErrorBox message={runs.error?.message} />
        {!runs.data ? <Loading /> : runs.data.items.length === 0 ? <Note>No investigations match.</Note> : (
          <ul className="divide-y divide-ink-700">{runs.data.items.map((r: any) => (
            <li key={r.id} className="flex flex-wrap items-center justify-between gap-2 py-2 text-sm">
              <a href={`#/investigations/${r.id}`}>{r.goal}</a>
              <span className="flex gap-2 text-mute">{r.mode} · {when(r.created_at)} <Status value={r.status} /></span>
            </li>
          ))}</ul>
        )}
        {runs.data && <Pager total={runs.data.total} limit={20} offset={offset} onChange={setOffset} />}
      </Card>
    </Page>
  );
}

const EventLog = memo(function EventLog({ events }: { events: RunEvent[] }) {
  return (
    <ol className="max-h-64 space-y-1 overflow-y-auto font-mono text-xs text-mute" aria-label="Event log" tabIndex={0}>
      {[...events].reverse().slice(0, 200).map((e) => (
        <li key={e.id}><span>{new Date(e.ts).toLocaleTimeString()}</span> <span className="text-text">{e.type}</span>{" "}
          {Object.entries(e.payload).filter(([, v]) => v !== null && v !== "").map(([k, v]) => `${k}=${Array.isArray(v) ? v.join(",") || "none" : typeof v === "object" ? JSON.stringify(v) : v}`).join(" ")}</li>
      ))}
    </ol>
  );
});

function Detail({ id }: { id: string }) {
  const [events, setEvents] = useState<RunEvent[]>([]);
  const [link, setLink] = useState<"live" | "reconnecting" | "ended">("live");
  const [generation, setGeneration] = useState(0);
  const run = useApi<any>(`/runs/${id}`, 2000);
  const active = run.data ? ACTIVE.includes(run.data.status) : false;
  const every = active ? 2500 : 15000;
  const objectives = useApi<any>(`/runs/${id}/objectives`, every);
  const tasks = useApi<any>(`/runs/${id}/tasks?limit=200`, every);
  const budget = useApi<any>(`/runs/${id}/budget`, every);
  const queries = useApi<any>(`/runs/${id}/queries`, every);
  const conflicts = useApi<any>(`/runs/${id}/conflicts`, every);
  const action = useAction();

  useEffect(() => {
    setEvents([]);
    return streamEvents(id, (batch) => setEvents((old) => [...old, ...batch].slice(-500)), setLink);
  }, [id, generation]);

  if (run.error && !run.data) return <Page title="Investigation"><ErrorBox message={run.error.message} /></Page>;
  if (!run.data) return <Page title="Investigation"><Loading /></Page>;
  const r = run.data;
  const refresh = () => { run.reload(); tasks.reload(); setGeneration((g) => g + 1); };
  const act = (verb: string) => action.run(async () => {
    const result = await api(`/runs/${id}/${verb}`, "POST");
    if (verb === "rerun") location.hash = `#/investigations/${result.id}`;
    else refresh();
  });
  const byStage = STAGES.map((kind) => {
    const list = tasks.data?.items.filter((t: any) => t.kind === kind) ?? [];
    return { kind, list, done: list.filter((t: any) => t.status === "done").length };
  });

  return (
    <Page title={r.goal} actions={<>
      <button className="btn" disabled={action.busy || !["queued", "planning", "running"].includes(r.status)} onClick={() => act("pause")}>Pause</button>
      <button className="btn" disabled={action.busy || r.status !== "paused"} onClick={() => act("resume")}>Resume</button>
      <button className="btn btn-danger" disabled={action.busy || [...FINISHED, "cancelling"].includes(r.status)} onClick={() => act("cancel")}>Cancel</button>
      <button className="btn" disabled={action.busy || !["failed", "partial", "cancelled"].includes(r.status)} title="Re-queue the stage that failed or was cut short" onClick={() => act("retry")}>Retry</button>
      <button className="btn" disabled={action.busy} title="Start a new run with the same request" onClick={() => act("rerun")}>Rerun</button>
      <button className="btn btn-danger" disabled={action.busy || ![...FINISHED, "paused"].includes(r.status)} onClick={() => {
        if (confirm("Delete this investigation with its claims, reports and exports? This cannot be undone."))
          action.run(async () => { await api(`/runs/${id}`, "DELETE"); location.hash = "#/investigations"; });
      }}>Delete</button>
    </>}>
      <ErrorBox message={action.error} />
      <div className="flex flex-wrap items-center gap-2 text-sm text-mute" role="status" aria-live="polite">
        <Status value={r.status} /> <span>round {r.round + 1} · stage {r.stage} · {r.mode} · {r.request.scope} scope</span>
        {r.stop_reason && <span>· reason: {r.stop_reason.replaceAll("_", " ")}</span>}
        <span>· updates {link === "ended" ? "complete" : link}</span>
        {r.report && <a href={`#/reports/${r.report.id}`}>Open report (v{r.report.version})</a>}
        <a href={`#/evidence/${id}`}>Evidence explorer</a>
      </div>
      {r.error && <ErrorBox message={r.error} />}
      {r.status === "paused" && r.stop_reason === "plan_review" && <PlanEditor id={id} onDone={refresh} />}

      <Card title="Task graph">
        <ol className="flex flex-wrap items-stretch gap-2">
          {byStage.map(({ kind, list, done }, index) => (
            <li key={kind} className={`min-w-28 rounded-md border p-2 text-xs ${kind === r.stage && active ? "border-teal" : "border-ink-700"}`}>
              <div className="font-semibold">{index + 1}. {kind}</div>
              <div className="text-mute">{list.length ? `${done} of ${list.length} done` : "not queued"}</div>
              <div className="mt-1 flex flex-wrap gap-1">{list.map((t: any) => (
                <span key={t.id} title={`${t.status}${t.error ? `: ${t.error}` : ""}`} role="img" aria-label={`${kind} task ${t.status}`} className={`h-2 w-2 rounded-full ${DOT[t.status]}`} />
              ))}</div>
            </li>
          ))}
        </ol>
        {tasks.data?.items.filter((t: any) => t.status === "failed" || (t.error && t.status === "pending")).map((t: any) => (
          <Note key={t.id} tone="text-warn">{t.kind}: {t.error} ({t.status}, attempt {t.attempts}/{t.max_attempts})</Note>
        ))}
      </Card>

      <div className="grid gap-4 lg:grid-cols-2">
        <Card title="Objective coverage">
          {!objectives.data?.items.length ? <Note>The plan is not ready yet.</Note> : (
            <ul className="space-y-3">{objectives.data.items.map((o: any) => (
              <li key={o.id} className="text-sm">
                <div className="flex justify-between gap-2"><span>{o.question}</span><span><Status value={o.status} /></span></div>
                <div className="text-xs text-mute">importance {o.importance}/3{o.coverage && ` · ${o.coverage.supported} supported · ${o.coverage.independent_families} independent families`}
                  {o.coverage?.gaps?.length ? ` · gaps: ${o.coverage.gaps.join(", ")}` : ""}</div>
              </li>
            ))}</ul>
          )}
        </Card>
        <Card title="Budget consumption">
          {!budget.data ? <Loading /> : (
            <div className="space-y-2">
              {Object.entries<any>(budget.data.budgets).map(([name, b]) => (
                <div key={name} className="text-xs">
                  <div className="flex justify-between"><span>{name.replaceAll("_", " ")}</span><span className="text-mute">{num(b.used)} / {num(b.limit)}</span></div>
                  <meter className="h-2 w-full" min={0} max={b.limit} value={Math.min(b.used, b.limit)} aria-label={`${name} used`} />
                </div>
              ))}
              <Note>{budget.data.model_calls.calls} model calls · {num(budget.data.model_calls.input_tokens)} in / {num(budget.data.model_calls.output_tokens)} out tokens ·
                average latency {num(budget.data.model_calls.avg_latency_ms)} ms · paid calls {budget.data.paid_calls}</Note>
            </div>
          )}
        </Card>
      </div>

      <Card title="Search history">
        {!queries.data?.items.length ? <Note>No queries yet.</Note> : (
          <div className="overflow-x-auto" tabIndex={0}><table className="w-full">
            <thead><tr><th className="th">Query</th><th className="th">Intent</th><th className="th">Round</th><th className="th">Results</th><th className="th">Providers</th></tr></thead>
            <tbody>{queries.data.items.map((q: any) => (
              <tr key={q.id}><td className="td">{q.text}</td><td className="td text-mute">{q.intent}</td><td className="td">{q.round + 1}</td><td className="td">{q.status === "done" ? q.result_count : q.status === "partial" ? `${q.result_count} (some providers failed)` : q.status === "failed" ? "all providers failed" : "pending"}</td>
                <td className="td text-xs">{Object.entries<any>(q.providers ?? {}).map(([name, p]) => (
                  <span key={name} className={`mr-2 ${["ok", "cached"].includes(p.status) ? "text-mute" : "text-warn"}`} title={p.error ?? ""}>{name}: {p.status}{p.count !== undefined && ` (${p.count})`}{p.reset_at && ` resets ${when(p.reset_at)}`}</span>
                ))}</td></tr>
            ))}</tbody>
          </table></div>
        )}
      </Card>

      {!!conflicts.data?.items.length && (
        <Card title="Conflicts">
          <ul className="space-y-2">{conflicts.data.items.map((c: any) => (
            <li key={c.id} className="text-sm"><Status value={c.status} /> <b>{c.kind.replaceAll("_", " ")}</b>: “{c.proposition_a}” vs “{c.proposition_b}”<div className="text-xs text-mute">{c.reason}</div></li>
          ))}</ul>
        </Card>
      )}
      <Card title="Events"><EventLog events={events} /></Card>
    </Page>
  );
}

function PlanEditor({ id, onDone }: { id: string; onDone: () => void }) {
  const { data } = useApi<any>(`/runs/${id}/plan`);
  const [plan, setPlan] = useState<any>(null);
  const action = useAction();
  useEffect(() => { if (data && !plan) setPlan(structuredClone(data.plan)); }, [data, plan]);
  if (!plan) return <Loading />;
  const update = (index: number, patch: object) => setPlan({ ...plan, objectives: plan.objectives.map((o: any, i: number) => (i === index ? { ...o, ...patch } : o)) });
  return (
    <Card title="Review the plan before searching">
      <ol className="space-y-4">{plan.objectives.map((o: any, i: number) => (
        <li key={i} className="space-y-2 rounded-md border border-ink-700 p-3">
          <label className="label" htmlFor={`q${i}`}>Objective {i + 1}</label>
          <input id={`q${i}`} className="field" value={o.question} onChange={(e) => update(i, { question: e.target.value })} />
          <div className="flex flex-wrap items-center gap-2">
            <label className="text-xs text-mute">Importance{" "}
              <select className="field !w-20" value={o.importance} onChange={(e) => update(i, { importance: Number(e.target.value) })}><option value={1}>1</option><option value={2}>2</option><option value={3}>3</option></select></label>
            <button type="button" className="btn btn-danger" disabled={plan.objectives.length === 1} onClick={() => setPlan({ ...plan, objectives: plan.objectives.filter((_: any, j: number) => j !== i) })}>Remove objective</button>
          </div>
          <label className="label" htmlFor={`s${i}`}>Search queries, one per line</label>
          <textarea id={`s${i}`} className="field" rows={o.queries.length + 1} value={o.queries.map((q: any) => q.text).join("\n")}
            onChange={(e) => update(i, { queries: e.target.value.split("\n").slice(0, 6).map((text, j) => ({ ...o.queries[j], text, intent: o.queries[j]?.intent ?? "overview" })) })} />
        </li>
      ))}</ol>
      <ErrorBox message={action.error} />
      <button className="btn btn-primary mt-3" disabled={action.busy} onClick={() => action.run(async () => {
        const cleaned = { ...plan, objectives: plan.objectives.map((o: any) => ({ ...o, queries: o.queries.filter((q: any) => q.text.trim().length >= 3) })) };
        if (JSON.stringify(cleaned) !== JSON.stringify(data.plan)) await api(`/runs/${id}/plan`, "PATCH", cleaned);
        await api(`/runs/${id}/resume`, "POST");
        onDone();
      })}>Approve plan and search</button>
    </Card>
  );
}
