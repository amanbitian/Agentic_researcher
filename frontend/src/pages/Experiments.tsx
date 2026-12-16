import { useState } from "react";
import { api } from "../api/client";
import { useAction, useApi } from "../hooks/useApi";
import { Card, ErrorBox, Loading, Note, Page, Status, when } from "../components/ui";

export default function Experiments() {
  const list = useApi<any>("/experiments", 5000);
  const [open, setOpen] = useState("");
  const [form, setForm] = useState({ hypothesis: "", code: "", max_seconds: 60, max_memory_mb: 512, max_cpus: 1, seed: 0 });
  const action = useAction();
  const availability = list.data?.availability;
  return (
    <Page title="Experiments">
      <ErrorBox message={list.error?.message || action.error} />
      {availability && !availability.available && (
        <div className="rounded-md border border-amber-800 bg-amber-950/50 px-3 py-2 text-sm text-warn">Execution is disabled: {availability.reason}. Plans can still be written and reviewed.</div>
      )}
      <Card title="Propose an experiment">
        <form className="space-y-2" onSubmit={(e) => { e.preventDefault(); action.run(async () => { const made = await api("/experiments/plan", "POST", form); setOpen(made.id); list.reload(); }); }}>
          <input aria-label="Hypothesis" className="field" placeholder="Hypothesis" required minLength={5} value={form.hypothesis} onChange={(e) => setForm({ ...form, hypothesis: e.target.value })} />
          <textarea aria-label="Python script" className="field font-mono" rows={6} placeholder="Python script (write results to /out)" required value={form.code} onChange={(e) => setForm({ ...form, code: e.target.value })} />
          <div className="flex flex-wrap gap-2 text-xs text-mute">
            {(["max_seconds", "max_memory_mb", "max_cpus", "seed"] as const).map((key) => (
              <label key={key}>{key.replaceAll("_", " ")}<input type="number" className="field !w-32" value={form[key]} onChange={(e) => setForm({ ...form, [key]: Number(e.target.value) })} /></label>
            ))}
          </div>
          <button className="btn" disabled={action.busy}>Create plan for review</button>
        </form>
      </Card>
      <Card title="Plans">
        {!list.data ? <Loading /> : list.data.items.length === 0 ? <Note>No experiment plans.</Note> : (
          <ul className="divide-y divide-ink-700">{list.data.items.map((x: any) => (
            <li key={x.id} className="py-2 text-sm"><button className="cursor-pointer text-teal hover:underline" aria-expanded={open === x.id} onClick={() => setOpen(open === x.id ? "" : x.id)}>{x.hypothesis ?? x.id}</button> <Status value={x.status} /> <span className="text-mute">{when(x.created_at)}</span>
              {open === x.id && <Detail id={x.id} available={!!availability?.available} onChange={list.reload} />}</li>
          ))}</ul>
        )}
      </Card>
    </Page>
  );
}

function Detail({ id, available, onChange }: { id: string; available: boolean; onChange: () => void }) {
  const { data, reload } = useApi<any>(`/experiments/${id}`, 3000);
  const [operator, setOperator] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const action = useAction();
  if (!data) return <Loading />;
  const act = (verb: string, body?: object) => action.run(async () => { await api(`/experiments/${id}/${verb}`, "POST", body); reload(); onChange(); });
  return (
    <div className="mt-2 space-y-2">
      <p>{data.plan.hypothesis}</p>
      <pre className="max-h-64 overflow-auto rounded-md border border-ink-700 bg-ink-950 p-3 text-xs" tabIndex={0}>{data.plan.code}</pre>
      <Note>Image {data.image ?? data.plan.image} · network none · read-only root · no GPU · limit {data.plan.max_seconds}s, {data.plan.max_memory_mb} MB, {data.plan.max_cpus} CPU · seed {data.plan.seed}</Note>
      <Note>Plan digest: <code className="break-all">{data.digest}</code></Note>
      <ErrorBox message={action.error} />
      {data.status === "awaiting_approval" && (
        <div className="space-y-2">
          <label className="flex gap-2 text-sm"><input type="checkbox" checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} />I have read this code and approve exactly this plan.</label>
          <input aria-label="Operator name" className="field !w-72" placeholder="Your name" value={operator} onChange={(e) => setOperator(e.target.value)} />
          <button className="btn btn-primary" disabled={!confirmed || !operator.trim() || action.busy} onClick={() => act("approve", { digest: data.digest, operator })}>Approve</button>
        </div>
      )}
      <div className="flex gap-2">
        <button className="btn" disabled={data.status !== "approved" || !available || action.busy} title={available ? "" : "Sandbox unavailable"} onClick={() => act("run")}>Run in sandbox</button>
        <button className="btn btn-danger" disabled={!["awaiting_approval", "approved", "running"].includes(data.status)} onClick={() => act("cancel")}>Cancel</button>
      </div>
      {data.results.map((result: any, i: number) => (
        <pre key={i} className="max-h-64 overflow-auto rounded-md border border-ink-700 p-3 text-xs" tabIndex={0}>{`exit ${result.exit_code ?? "—"} ${result.error ?? ""}\n${result.stdout ?? ""}\n${result.stderr ?? ""}\noutputs: ${(result.outputs ?? []).map((o: any) => `${o.name} (${o.size} B)`).join(", ") || "none"}`}</pre>
      ))}
    </div>
  );
}
