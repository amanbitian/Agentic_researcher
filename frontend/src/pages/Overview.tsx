import { useApi } from "../hooks/useApi";
import { Card, ErrorBox, Loading, Note, Page, Status, when } from "../components/ui";

export default function Overview() {
  const runs = useApi<any>("/runs?limit=8", 4000);
  const reports = useApi<any>("/reports?limit=5", 8000);
  const health = useApi<any>("/system/health", 10000);
  const counts = useApi<any>("/system/metrics", 10000);
  return (
    <Page title="Overview" actions={<a className="btn btn-primary" href="#/new">New research</a>}>
      <ErrorBox message={runs.error?.message} />
      <div className="grid gap-4 md:grid-cols-3">
        <Card title="Runs by status">
          {counts.data ? (Object.keys(counts.data.runs).length ? (
            <ul className="space-y-1">{Object.entries(counts.data.runs).map(([k, v]) => <li key={k} className="flex justify-between text-sm"><Status value={k} /><span>{v as number}</span></li>)}</ul>
          ) : <Note>No runs yet.</Note>) : <Loading />}
        </Card>
        <Card title="System health">
          {health.data ? (
            <ul className="space-y-1">{Object.entries<any>(health.data.components).map(([k, v]) => (
              <li key={k} className="flex justify-between gap-2 text-sm"><span>{k}</span><Status value={v.status ?? (v.available ? "ok" : "unavailable")} /></li>
            ))}</ul>
          ) : <Loading />}
        </Card>
        <Card title="Cost guard">
          {counts.data ? <><p className="text-2xl">₹{counts.data.external_spend ?? 0}</p><Note>{counts.data.paid_calls} paid calls. Only no-charge providers can be enabled.</Note></> : <Loading />}
        </Card>
      </div>
      <Card title="Recent investigations">
        {!runs.data ? <Loading /> : runs.data.items.length === 0 ? <Note>Nothing yet. Start with “New research”.</Note> : (
          <ul className="divide-y divide-ink-700">{runs.data.items.map((r: any) => (
            <li key={r.id} className="flex flex-wrap items-center justify-between gap-2 py-2 text-sm">
              <a href={`#/investigations/${r.id}`}>{r.goal}</a>
              <span className="flex items-center gap-2 text-mute">{r.mode} · {when(r.created_at)} {r.fixture ? <Status value="fixture" /> : null}<Status value={r.status} /></span>
            </li>
          ))}</ul>
        )}
      </Card>
      <Card title="Recent reports">
        {!reports.data ? <Loading /> : reports.data.items.length === 0 ? <Note>No reports yet.</Note> : (
          <ul className="divide-y divide-ink-700">{reports.data.items.map((r: any) => (
            <li key={r.id} className="flex flex-wrap justify-between gap-2 py-2 text-sm"><a href={`#/reports/${r.id}`}>{r.title}</a><span><Status value={r.status} /> <span className="text-mute">v{r.version}</span></span></li>
          ))}</ul>
        )}
      </Card>
    </Page>
  );
}
