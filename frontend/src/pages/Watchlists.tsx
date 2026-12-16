import { useState } from "react";
import { api } from "../api/client";
import { useAction, useApi } from "../hooks/useApi";
import { Card, ErrorBox, Loading, Note, Page, Status, when } from "../components/ui";

export default function Watchlists() {
  const list = useApi<any>("/watchlists", 8000);
  const [form, setForm] = useState({ name: "", goal: "", mode: "quick", interval_hours: 24, catch_up: "once" });
  const [history, setHistory] = useState("");
  const action = useAction();
  return (
    <Page title="Watchlists">
      <Note>Schedules run only while this workstation and the worker are running. Times are stored in UTC{list.data ? ` (configured time zone ${list.data.timezone})` : ""}. Missed occurrences run once or are skipped.</Note>
      <ErrorBox message={list.error?.message || action.error} />
      <Card title="New watchlist">
        <form className="grid gap-2 md:grid-cols-4" onSubmit={(e) => { e.preventDefault(); action.run(async () => { await api("/watchlists", "POST", form); setForm({ ...form, name: "", goal: "" }); list.reload(); }); }}>
          <input aria-label="Watchlist name" className="field" placeholder="Name" required value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} />
          <input aria-label="Watchlist goal" className="field md:col-span-3" placeholder="What to watch for" required minLength={8} value={form.goal} onChange={(e) => setForm({ ...form, goal: e.target.value })} />
          <label className="text-xs text-mute">Mode<select className="field" value={form.mode} onChange={(e) => setForm({ ...form, mode: e.target.value })}><option>quick</option><option>standard</option><option>deep</option></select></label>
          <label className="text-xs text-mute">Every N hours<input type="number" min={1} className="field" value={form.interval_hours} onChange={(e) => setForm({ ...form, interval_hours: Number(e.target.value) })} /></label>
          <label className="text-xs text-mute">If missed<select className="field" value={form.catch_up} onChange={(e) => setForm({ ...form, catch_up: e.target.value })}><option value="once">run once</option><option value="skip">skip</option></select></label>
          <button className="btn btn-primary self-end" disabled={action.busy}>Save (paused)</button>
        </form>
      </Card>
      {!list.data ? <Loading /> : list.data.items.length === 0 ? <Note>No watchlists.</Note> : list.data.items.map((w: any) => (
        <Card key={w.id} title={w.name} actions={<>
          <Status value={w.enabled ? "enabled" : "paused"} />
          <button className="btn" onClick={() => action.run(async () => { await api(`/watchlists/${w.id}`, "PATCH", { enabled: !w.enabled }); list.reload(); })}>{w.enabled ? "Pause" : "Enable"}</button>
          <button className="btn" onClick={() => action.run(async () => { await api(`/watchlists/${w.id}/run`, "POST"); list.reload(); })}>Run now</button>
          <button className="btn" aria-expanded={history === w.id} onClick={() => setHistory(history === w.id ? "" : w.id)}>History</button>
        </>}>
          <p className="text-sm">{w.goal}</p>
          <Note>{w.mode} · every {w.interval_hours}h · next: {w.enabled ? when(w.next_run_at) : "not scheduled"}{w.last_run_id && <> · <a href={`#/investigations/${w.last_run_id}`}>last run</a></>}</Note>
          {history === w.id && <History id={w.id} />}
        </Card>
      ))}
    </Page>
  );
}

function History({ id }: { id: string }) {
  const { data } = useApi<any>(`/watchlists/${id}/history`, 5000);
  if (!data) return <Loading />;
  return (
    <div className="mt-2 space-y-2 text-sm">
      <ul>{data.items.map((h: any) => <li key={h.id}>{h.occurrence} · {h.outcome.replaceAll("_", " ")}{h.missed > 0 && ` (${h.missed} missed)`} {h.run_id && <a href={`#/investigations/${h.run_id}`}>open</a>}</li>)}{data.items.length === 0 && <li className="text-mute">Never run.</li>}</ul>
      <b>New since earlier runs</b>
      <ul className="list-disc pl-5">{(data.delta?.new_claims ?? []).map((c: any) => <li key={c.id}>{c.proposition}</li>)}{!data.delta?.new_claims?.length && <li className="text-mute">Nothing new.</li>}</ul>
    </div>
  );
}
