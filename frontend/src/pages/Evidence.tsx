import { useState } from "react";
import { useApi } from "../hooks/useApi";
import { ClaimDrawer } from "../components/Evidence";
import { SourceDrawer } from "../components/Source";
import { Card, ErrorBox, Loading, Note, Page, Pager, Status } from "../components/ui";

const PAGE = 25;

export default function Evidence({ id }: { id: string }) {
  const runs = useApi<any>("/runs?limit=100");
  const [tab, setTab] = useState<"claims" | "sources">("claims");
  return (
    <Page title="Evidence explorer">
      <div>
        <label className="label" htmlFor="run">Investigation</label>
        <select id="run" className="field" value={id} onChange={(e) => { location.hash = `#/evidence/${e.target.value}`; }}>
          <option value="">Choose an investigation…</option>
          {runs.data?.items.map((r: any) => <option key={r.id} value={r.id}>{r.goal.slice(0, 100)} ({r.status})</option>)}
        </select>
      </div>
      <ErrorBox message={runs.error?.message} />
      {id && (
        <>
          <div className="flex gap-2" role="tablist">
            {(["claims", "sources"] as const).map((t) => <button key={t} role="tab" aria-selected={tab === t} className={`btn capitalize ${tab === t ? "btn-primary" : ""}`} onClick={() => setTab(t)}>{t}</button>)}
          </div>
          {tab === "claims" ? <Claims key={id} run={id} /> : <Sources key={id} run={id} />}
        </>
      )}
    </Page>
  );
}

function Claims({ run }: { run: string }) {
  const [filter, setFilter] = useState({ status: "", objective_id: "", q: "", sort: "objective", offset: 0 });
  const [open, setOpen] = useState("");
  const objectives = useApi<any>(`/runs/${run}/objectives`);
  const query = new URLSearchParams({ ...filter, offset: String(filter.offset), limit: String(PAGE) }).toString();
  const claims = useApi<any>(`/runs/${run}/claims?${query}`, 6000);
  const set = (patch: object) => setFilter({ ...filter, offset: 0, ...patch });
  return (
    <Card title="Claims">
      <div className="mb-3 grid gap-2 md:grid-cols-4">
        <input aria-label="Search claims" className="field" placeholder="Search claims" value={filter.q} onChange={(e) => set({ q: e.target.value })} />
        <select aria-label="Status filter" className="field" value={filter.status} onChange={(e) => set({ status: e.target.value })}>
          <option value="">All statuses</option>
          {["supported", "partially_supported", "disputed", "unsupported", "unverified", "hypothesis", "human_reviewed", "stale"].map((s) => <option key={s} value={s}>{s.replaceAll("_", " ")}</option>)}
        </select>
        <select aria-label="Objective filter" className="field" value={filter.objective_id} onChange={(e) => set({ objective_id: e.target.value })}>
          <option value="">All objectives</option>
          {objectives.data?.items.map((o: any) => <option key={o.id} value={o.id}>{o.question.slice(0, 60)}</option>)}
        </select>
        <select aria-label="Sort order" className="field" value={filter.sort} onChange={(e) => set({ sort: e.target.value })}>
          <option value="objective">By objective</option><option value="status">By status</option><option value="newest">Newest first</option>
        </select>
      </div>
      <ErrorBox message={claims.error?.message} />
      {!claims.data ? <Loading /> : claims.data.items.length === 0 ? <Note>No claims match.</Note> : (
        <div className="overflow-x-auto" tabIndex={0}><table className="w-full">
          <thead><tr><th className="th">Claim</th><th className="th">Status</th><th className="th">Evidence</th><th className="th">Independent families</th><th className="th">Retrieval score</th></tr></thead>
          <tbody>{claims.data.items.map((c: any) => (
            <tr key={c.id}><td className="td"><button className="cursor-pointer text-left hover:text-teal" onClick={() => setOpen(c.id)}>{c.proposition}</button></td>
              <td className="td"><Status value={c.status} /></td><td className="td">{c.evidence_count}</td><td className="td">{c.families}</td><td className="td text-mute">{c.relevance_raw?.toFixed(4) ?? "—"}</td></tr>
          ))}</tbody>
        </table></div>
      )}
      {claims.data && <Pager total={claims.data.total} limit={PAGE} offset={filter.offset} onChange={(offset) => setFilter({ ...filter, offset })} />}
      {open && <ClaimDrawer claimId={open} onClose={() => setOpen("")} onChanged={claims.reload} />}
    </Card>
  );
}

function Sources({ run }: { run: string }) {
  const [filter, setFilter] = useState({ status: "", q: "", offset: 0 });
  const [open, setOpen] = useState<{ id: string; version: number } | null>(null);
  const query = new URLSearchParams({ ...filter, offset: String(filter.offset), limit: String(PAGE) }).toString();
  const sources = useApi<any>(`/runs/${run}/sources?${query}`, 8000);
  return (
    <Card title="Discovered sources">
      <div className="mb-3 flex flex-wrap gap-2">
        <input aria-label="Search sources" className="field !w-72" placeholder="Search sources" value={filter.q} onChange={(e) => setFilter({ ...filter, offset: 0, q: e.target.value })} />
        <select aria-label="Access filter" className="field !w-56" value={filter.status} onChange={(e) => setFilter({ ...filter, offset: 0, status: e.target.value })}>
          <option value="">All outcomes</option><option value="retrieved">Retrieved</option><option value="abstract_only">Abstract only</option><option value="failed">Denied or failed</option><option value="discovered">Not fetched</option>
        </select>
      </div>
      <ErrorBox message={sources.error?.message} />
      {!sources.data ? <Loading /> : sources.data.items.length === 0 ? <Note>No sources match.</Note> : (
        <ul className="divide-y divide-ink-700">{sources.data.items.map((s: any) => (
          <li key={s.candidate_key} className="py-2 text-sm">
            <div className="flex flex-wrap justify-between gap-2">
              {s.source_id && s.version ? <button className="cursor-pointer text-left text-teal hover:underline" onClick={() => setOpen({ id: s.source_id, version: s.version.version })}>{s.title || s.url}</button> : <span>{s.title || s.url}</span>}
              <span><Status value={s.fetch_status} /></span>
            </div>
            <div className="break-all text-xs text-mute">{s.url} · found by {Array.isArray(s.providers) ? s.providers.join(", ") : s.providers} · discovery rank {s.discovery_rank}
              {s.version && ` · ${s.version.source_type} · family ${String(s.version.family_id).slice(0, 40)}`}{s.fetch_note && ` · ${s.fetch_note}`}
              {s.version?.retraction_status && <> <Status value={s.version.retraction_status} /></>}</div>
          </li>
        ))}</ul>
      )}
      {sources.data && <Pager total={sources.data.total} limit={PAGE} offset={filter.offset} onChange={(offset) => setFilter({ ...filter, offset })} />}
      {open && <SourceDrawer {...open} onClose={() => setOpen(null)} />}
    </Card>
  );
}
