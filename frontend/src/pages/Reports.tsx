import { useState } from "react";
import { api, download } from "../api/client";
import { useAction, useApi } from "../hooks/useApi";
import { ClaimDrawer } from "../components/Evidence";
import { Card, ErrorBox, Loading, Note, Page, Status, when } from "../components/ui";

const FORMATS = ["md", "html", "docx", "pdf", "json", "csv", "bib", "csl"];

/** One mark per reference and role, so a source cited by several claims is listed once. */
function citationMarks(citations: any[]): { number: number; claim_id: string; against: boolean }[] {
  const marks = new Map<string, { number: number; claim_id: string; against: boolean }>();
  for (const c of citations) {
    const against = c.relation === "contradicts";
    const key = `${c.number}:${against}`;
    if (!marks.has(key)) marks.set(key, { number: c.number, claim_id: c.claim_id, against });
  }
  return [...marks.values()].sort((a, b) => Number(a.against) - Number(b.against) || a.number - b.number);
}

export default function Reports({ id }: { id: string }) {
  return id ? <Report key={id} id={id} /> : <List />;
}

function List() {
  const list = useApi<any>("/reports?limit=100", 8000);
  return (
    <Page title="Reports">
      <Card>
        <ErrorBox message={list.error?.message} />
        {!list.data ? <Loading /> : list.data.items.length === 0 ? <Note>No reports yet.</Note> : (
          <ul className="divide-y divide-ink-700">{list.data.items.map((r: any) => (
            <li key={r.id} className="flex flex-wrap justify-between gap-2 py-2 text-sm"><a href={`#/reports/${r.id}`}>{r.title}</a>
              <span className="flex gap-2 text-mute">v{r.version} · {when(r.created_at)} {r.fixture ? <Status value="fixture" /> : null}<Status value={r.status} /></span></li>
          ))}</ul>
        )}
      </Card>
    </Page>
  );
}

function Report({ id }: { id: string }) {
  const [version, setVersion] = useState<number | null>(null);
  const report = useApi<any>(version ? `/reports/${id}/versions/${version}` : `/reports/${id}`, 5000);
  const [claim, setClaim] = useState("");
  const [instruction, setInstruction] = useState<Record<string, string>>({});
  const [diff, setDiff] = useState<string[] | null>(null);
  const [notice, setNotice] = useState("");
  const [rating, setRating] = useState({ label: "accurate", rating: 4, reason: "" });
  const action = useAction();
  const r = report.data;
  if (report.error && !r) return <Page title="Report"><ErrorBox message={report.error.message} /></Page>;
  if (!r) return <Page title="Report"><Loading /></Page>;
  const latest = Math.max(...r.versions.map((v: any) => v.version));
  return (
    <Page title={r.title} actions={FORMATS.map((format) => (
      <button key={format} className="btn" disabled={action.busy} onClick={() => action.run(async () => {
        const made = await api(`/reports/${id}/export`, "POST", { format, version: r.version });
        await download(`/exports/${made.id}`, `report-v${r.version}.${format}`);
        setNotice(`Exported ${format.toUpperCase()} (${made.size.toLocaleString()} bytes, SHA-256 ${made.sha256.slice(0, 12)}…)`);
      })}>Export {format}</button>
    ))}>
      <ErrorBox message={action.error} />
      {notice && <p className="text-sm text-good" role="status">{notice}</p>}
      <div className="flex flex-wrap items-center gap-2 text-sm text-mute">
        <Status value={r.status} /><a href={`#/investigations/${r.run_id}`}>Investigation</a>
        <label>Version{" "}<select className="field !w-24" value={r.version} onChange={(e) => { setVersion(Number(e.target.value)); setDiff(null); }}>
          {r.versions.map((v: any) => <option key={v.version} value={v.version}>v{v.version}</option>)}</select></label>
        {r.version > 1 && <button className="btn" onClick={() => action.run(async () => setDiff((await api(`/reports/${id}/diff?a=${r.version - 1}&b=${r.version}`)).diff))}>Compare with v{r.version - 1}</button>}
      </div>
      {r.status !== "complete_under_rubric" && (
        <div className="rounded-md border border-amber-800 bg-amber-950/50 px-3 py-2 text-sm text-warn">
          {r.status === "needs_review" ? "Needs review: the audit removed text or critical claims are disputed." : "Partial: the rubric was not fully met. See limitations."}
        </div>
      )}
      {diff && <Card title="Changes" actions={<button className="btn" onClick={() => setDiff(null)}>Hide</button>}>
        <pre className="max-h-80 overflow-auto text-xs" tabIndex={0}>{diff.length ? diff.map((line, i) => <div key={i} className={line.startsWith("+") ? "text-good" : line.startsWith("-") ? "text-bad" : "text-mute"}>{line}</div>) : "No textual differences."}</pre></Card>}

      <div className="grid gap-4 lg:grid-cols-[14rem_1fr]">
        <nav aria-label="Report outline" className="card h-fit text-sm">
          <ul className="space-y-1">{[...r.sections.map((s: any) => [s.section_id, s.title]), ["limitations", "Limitations and gaps"], ["references", "References"]].map(([key, title]) => (
            <li key={key}><button className="cursor-pointer text-left hover:text-teal" onClick={() => document.getElementById(`sec-${key}`)?.scrollIntoView()}>{title}</button></li>
          ))}</ul>
        </nav>
        <div className="space-y-4">
          {r.sections.map((s: any) => (
            <article key={s.section_id} id={`sec-${s.section_id}`} className="card space-y-3">
              <h2 className="font-semibold">{s.title}</h2>
              {s.paragraphs.map((p: any, i: number) => (
                <p key={i} className="text-sm leading-relaxed">
                  {p.kind !== "observation" && <span className="mr-1 text-xs uppercase text-warn">{p.kind}:</span>}{p.text}{" "}
                  {citationMarks(p.citations).map((c) => (
                    <button key={`${c.number}:${c.against}`} className={`mr-0.5 cursor-pointer align-super text-xs hover:underline ${c.against ? "text-bad" : "text-teal"}`}
                      aria-label={`Open ${c.against ? "contradicting " : ""}evidence for reference ${c.number}`} onClick={() => setClaim(c.claim_id)}>
                      {c.against ? `[against: ${c.number}]` : `[${c.number}]`}</button>
                  ))}
                </p>
              ))}
              {s.objective_id && s.limitations?.length > 0 && <Note>Not settled by the evidence used for this section:</Note>}
              {s.limitations?.map((l: string) => <Note key={l}>· {l}</Note>)}
              {s.objective_id && r.version === latest && (
                <details className="text-sm"><summary className="cursor-pointer text-mute">Regenerate this section</summary>
                  <div className="mt-2 flex flex-wrap gap-2">
                    <input aria-label={`Revision instruction for ${s.title}`} className="field !w-96" placeholder="Optional instruction (focus, length…)"
                      value={instruction[s.section_id] ?? ""} onChange={(e) => setInstruction({ ...instruction, [s.section_id]: e.target.value })} />
                    <button className="btn" disabled={action.busy} onClick={() => action.run(async () => {
                      await api(`/reports/${id}/sections/${s.section_id}/revise`, "POST", { instruction: instruction[s.section_id] ?? "" });
                      setVersion(null);
                      setNotice("Revision queued. A new version appears here when it finishes.");
                    })}>Regenerate</button>
                  </div>
                </details>
              )}
            </article>
          ))}
          <section id="sec-limitations" className="card"><h2 className="mb-2 font-semibold">Limitations and gaps</h2>
            {r.limitations.length ? <ul className="list-disc pl-5 text-sm">{r.limitations.map((l: string) => <li key={l}>{l}</li>)}</ul> : <Note>None recorded.</Note>}
            <Note>{r.audit.sources_discovered === undefined ? `Screened ${r.audit.sources_screened} sources, retrieved ${r.audit.sources_retrieved}`
              : `Sources: ${r.audit.sources_discovered} discovered, ${r.audit.sources_screened} screened, ${r.audit.sources_retrieved} retrieved, ${r.audit.sources_cited} cited`}; {r.audit.queries} queries, {r.audit.rounds} round(s).</Note>
          </section>
          <section id="sec-references" className="card"><h2 className="mb-2 font-semibold">References</h2>
            <ol className="space-y-2 text-sm">{r.references.map((ref: any) => (
              <li key={ref.number}>[{ref.number}] {ref.title}
                <div className="break-all text-xs text-mute">{ref.source_type} · published {ref.published_at ?? "date unknown"} · retrieved {ref.fetched_at?.slice(0, 10)}
                  {ref.access_level !== "full" && ` · ${ref.access_level?.replaceAll("_", " ")}`} · {ref.doi ? <a href={`https://doi.org/${ref.doi}`} target="_blank" rel="noreferrer noopener">doi:{ref.doi}</a>
                    : ref.final_url?.startsWith("http") ? <a href={ref.final_url} target="_blank" rel="noreferrer noopener">{ref.final_url}</a> : "local file"}</div></li>
            ))}</ol>
          </section>
          <form className="card flex flex-wrap items-end gap-2" aria-label="Rate this report" onSubmit={(e) => {
            e.preventDefault();
            action.run(async () => { await api("/feedback", "POST", { target_type: "report", target_id: id, version: r.version, ...rating }); setNotice("Feedback saved."); setRating({ ...rating, reason: "" }); });
          }}>
            <label className="text-xs text-mute">Rubric<select className="field" value={rating.label} onChange={(e) => setRating({ ...rating, label: e.target.value })}>
              <option>accurate</option><option>complete</option><option>relevant</option><option>well_cited</option></select></label>
            <label className="text-xs text-mute">Rating 1–5<input type="number" min={1} max={5} className="field !w-20" value={rating.rating} onChange={(e) => setRating({ ...rating, rating: Number(e.target.value) })} /></label>
            <label className="grow text-xs text-mute">Reason<input className="field" value={rating.reason} onChange={(e) => setRating({ ...rating, reason: e.target.value })} /></label>
            <button className="btn" disabled={action.busy}>Save feedback</button>
          </form>
        </div>
      </div>
      {claim && <ClaimDrawer claimId={claim} onClose={() => setClaim("")} />}
    </Page>
  );
}
