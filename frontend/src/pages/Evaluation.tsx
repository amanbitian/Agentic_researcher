import { api } from "../api/client";
import { useAction, useApi } from "../hooks/useApi";
import { Card, ErrorBox, Loading, Note, Page } from "../components/ui";

export default function Evaluation() {
  const evals = useApi<any>("/evals/runs", 4000);
  const action = useAction();
  const latest = evals.data?.items[0];
  return (
    <Page title="Evaluation" actions={<button className="btn" disabled={action.busy || evals.data?.running} onClick={() => action.run(async () => { await api("/evals/runs", "POST"); evals.reload(); })}>{evals.data?.running ? "Running…" : "Run offline evaluation"}</button>}>
      <ErrorBox message={evals.error?.message || action.error} />
      {!evals.data ? <Loading /> : !latest ? <Note>No evaluation results recorded yet.</Note> : (<>
        <Note>{latest.label} · dataset {latest.dataset_version} · config {latest.config_hash} · {latest.created_at}</Note>
        {latest.provenance && <Note tone="text-warn">{latest.provenance}</Note>}
        {latest.tables.map((t: any) => (
          <Card key={t.title} title={t.title}>
            <div className="overflow-x-auto" tabIndex={0}><table className="w-full"><thead><tr>{t.columns.map((c: string) => <th key={c} className="th">{c}</th>)}</tr></thead>
              <tbody>{t.rows.map((row: any[], i: number) => <tr key={i}>{row.map((v, j) => <td key={j} className="td">{v === null ? "n/a" : String(v)}</td>)}</tr>)}</tbody></table></div>
            {t.note && <Note>{t.note}</Note>}
          </Card>
        ))}
        <Card title="Regression gates">
          <ul className="text-sm">{latest.gates.map((g: any) => <li key={g.name} className={g.passed ? "text-good" : "text-bad"}>{g.passed ? "Passed" : "Failed"}: {g.name} ({g.observed})</li>)}</ul>
        </Card>
        {latest.failures?.length > 0 && <Card title="Failure cases"><ul className="list-disc pl-5 text-sm text-mute">{latest.failures.slice(0, 30).map((f: string) => <li key={f}>{f}</li>)}</ul></Card>}
      </>)}
    </Page>
  );
}
