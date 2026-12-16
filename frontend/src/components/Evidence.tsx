import { useState } from "react";
import { api } from "../api/client";
import { useAction, useApi } from "../hooks/useApi";
import { Drawer, ErrorBox, Loading, Note, Status, when } from "./ui";

/** The exact quote highlighted inside its stored source text. */
export function Quote({ evidenceId }: { evidenceId: string }) {
  const { data, error } = useApi<any>(`/evidence/${evidenceId}/context`);
  if (error) return <ErrorBox message={error.message} />;
  if (!data) return <Loading />;
  return (
    <figure className="space-y-2" data-testid="quote">
      <figcaption className="text-xs text-mute">
        {data.title} · version {data.version} · {data.page ? `page ${data.page}` : data.section ? `section “${data.section}”` : `characters ${data.start}–${data.end}`} ·
        retrieved {when(data.fetched_at)} {data.access_level !== "full" && <Status value={data.access_level} />}
      </figcaption>
      <blockquote tabIndex={0} className="max-h-72 overflow-y-auto whitespace-pre-wrap rounded-md border border-ink-700 bg-ink-950 p-3 text-sm text-mute">
        {data.before}<mark className="text-text">{data.match}</mark>{data.after}
      </blockquote>
      {!data.integrity && <ErrorBox message="The stored quote no longer matches the source text." />}
      {data.warnings.map((w: string) => <Note key={w} tone="text-warn">{w}</Note>)}
      {(data.doi || data.url) && (
        <a className="text-xs" href={data.doi ? `https://doi.org/${data.doi}` : data.url} target="_blank" rel="noreferrer noopener">Open original ↗</a>
      )}
    </figure>
  );
}

export function ClaimDrawer({ claimId, onClose, onChanged }: { claimId: string; onClose: () => void; onChanged?: () => void }) {
  const { data: claim, error, reload } = useApi<any>(`/claims/${claimId}/evidence`);
  const [decision, setDecision] = useState("human_reviewed");
  const [reason, setReason] = useState("");
  const action = useAction();
  return (
    <Drawer title="Claim and evidence" onClose={onClose}>
      <ErrorBox message={error?.message ?? action.error} />
      {!claim ? <Loading /> : (
        <div className="space-y-5">
          <div>
            <p className="text-base">{claim.proposition}</p>
            <div className="mt-2 flex flex-wrap items-center gap-2 text-xs text-mute">
              <Status value={claim.status} /> {claim.claim_type} · importance {claim.importance}/3 · {claim.independent_families} independent source famil{claim.independent_families === 1 ? "y" : "ies"}
            </div>
            {claim.qualifiers && <Note>Qualifiers: {claim.qualifiers}</Note>}
            {claim.uncertainty && <Note>Decision reason: {claim.uncertainty}</Note>}
          </div>
          {claim.evidence.map((e: any) => (
            <div key={e.id} className="card space-y-2">
              <div className="flex flex-wrap gap-2 text-xs text-mute">
                <span>Relation: <Status value={e.relation} /></span>
                <span>Source type: {e.source_type}</span>
                <span>Retrieval score: {e.relevance_raw?.toFixed(4) ?? "—"}</span>
                <span>Entailment score: {e.entailment_raw?.toFixed(2) ?? "not measured"}</span>
                {e.retraction_status && <Status value={e.retraction_status} />}
              </div>
              <Quote evidenceId={e.id} />
            </div>
          ))}
          <div>
            <h3 className="mb-1 text-sm font-semibold">Verification record</h3>
            <ul className="space-y-1 text-xs text-mute">
              {claim.verifications.map((v: any) => (
                <li key={v.id}>{v.method} ({v.model}): <b>{v.result}</b> — {v.rationale}{v.limitations ? ` · ${v.limitations}` : ""}</li>
              ))}
            </ul>
          </div>
          <form className="card space-y-2" onSubmit={(event) => {
            event.preventDefault();
            action.run(async () => {
              await api(`/claims/${claimId}/review`, "POST", { decision, reason });
              setReason("");
              reload();
              onChanged?.();
            });
          }}>
            <h3 className="text-sm font-semibold">Your review</h3>
            <label className="label" htmlFor="decision">Decision</label>
            <select id="decision" className="field" value={decision} onChange={(e) => setDecision(e.target.value)}>
              <option value="human_reviewed">Accept (reviewed by me)</option>
              <option value="disputed">Disputed</option>
              <option value="unsupported">Unsupported</option>
              <option value="hypothesis">Hypothesis only</option>
            </select>
            <label className="label" htmlFor="reason">Reason (required)</label>
            <textarea id="reason" className="field" rows={2} value={reason} onChange={(e) => setReason(e.target.value)} />
            <button className="btn btn-primary" disabled={action.busy || reason.trim().length < 3}>Save review</button>
          </form>
        </div>
      )}
    </Drawer>
  );
}
