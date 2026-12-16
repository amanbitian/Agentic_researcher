import { useState } from "react";
import { api } from "../api/client";
import { useAction, useApi } from "../hooks/useApi";
import { SourceDrawer } from "../components/Source";
import { Card, ErrorBox, Loading, Note, Page, Status } from "../components/ui";

export default function Library() {
  const collections = useApi<any>("/collections");
  const [current, setCurrent] = useState("");
  const [name, setName] = useState("");
  const [path, setPath] = useState("");
  const [query, setQuery] = useState("");
  const [searched, setSearched] = useState("");
  const [result, setResult] = useState<any>(null);
  const [open, setOpen] = useState<{ id: string; version: number } | null>(null);
  const [graph, setGraph] = useState<any>(null);
  const sources = useApi<any>(current ? `/collections/${current}/sources?limit=200` : null);
  const hits = useApi<any>(searched ? `/library/search?q=${encodeURIComponent(searched)}${current ? `&collection_id=${current}` : ""}` : null);
  const action = useAction();
  const refresh = () => { collections.reload(); sources.reload(); };
  const upload = (files: File[]) => action.run(async () => {
    for (const file of files) {
      const body = new FormData();
      body.append("file", file);
      await api(`/collections/${current}/upload`, "POST", body);
    }
    refresh();
  });
  return (
    <Page title="Research library">
      <ErrorBox message={collections.error?.message || action.error} />
      <Card title="Collections">
        <div className="flex flex-wrap gap-2">
          {collections.data?.items.map((c: any) => <button key={c.id} className={`btn ${current === c.id ? "btn-primary" : ""}`} aria-pressed={current === c.id} onClick={() => setCurrent(c.id)}>{c.name} ({c.sources})</button>)}
          {collections.data?.items.length === 0 && <Note>No collections yet.</Note>}
        </div>
        <form className="mt-3 flex flex-wrap gap-2" onSubmit={(e) => { e.preventDefault(); action.run(async () => { const c = await api("/collections", "POST", { name }); setName(""); setCurrent(c.id); collections.reload(); }); }}>
          <input aria-label="New collection name" className="field !w-72" placeholder="New collection name" value={name} onChange={(e) => setName(e.target.value)} />
          <button className="btn" disabled={!name.trim() || action.busy}>Create</button>
        </form>
      </Card>
      {current && (
        <Card title="Documents" actions={<button className="btn btn-danger" disabled={action.busy} onClick={() => {
          if (confirm("Delete this collection and the stored copies of its documents? Original files on disk are not touched."))
            action.run(async () => { await api(`/collections/${current}`, "DELETE"); setCurrent(""); collections.reload(); });
        }}>Delete collection</button>}>
          <div className="flex flex-wrap items-end gap-3">
            <label className="text-xs text-mute">Upload files<input type="file" multiple className="field" accept=".pdf,.md,.txt,.html,.docx,.csv,.json"
              onChange={(e) => { upload(Array.from(e.target.files ?? [])); e.target.value = ""; }} /></label>
            <form className="flex grow flex-wrap gap-2" onSubmit={(e) => { e.preventDefault(); action.run(async () => { setResult(await api(`/collections/${current}/imports`, "POST", { path })); refresh(); }); }}>
              <input aria-label="Folder or file path to import" className="field !w-auto grow" placeholder="Path inside an allowed import folder" value={path} onChange={(e) => setPath(e.target.value)} />
              <button className="btn" disabled={!path || action.busy}>Import path</button>
            </form>
          </div>
          {result && <Note>Imported {result.imported.length}; skipped {result.skipped.length}. {result.skipped.map((s: any) => `${s.file}: ${s.reason}`).join(" · ")}</Note>}
          {!sources.data ? <Loading /> : sources.data.items.length === 0 ? <Note>No documents in this collection.</Note> : (
            <ul className="mt-3 divide-y divide-ink-700">{sources.data.items.map((s: any) => (
              <li key={s.id} className="flex flex-wrap items-center justify-between gap-2 py-2 text-sm">
                <button className="cursor-pointer text-left text-teal hover:underline" onClick={() => setOpen({ id: s.id, version: s.version })}>{s.title}</button>
                <span className="flex items-center gap-2 text-xs text-mute">{s.versions} version(s)
                  <button className="btn" onClick={() => action.run(async () => setGraph(await api(`/library/graph?start=${s.id}`)))}>Relations</button>
                  <button className="btn btn-danger" onClick={() => { if (confirm(`Delete “${s.title}” from the library? The original file on disk is not touched.`)) action.run(async () => { await api(`/sources/${s.id}`, "DELETE"); refresh(); }); }}>Delete</button></span>
              </li>
            ))}</ul>
          )}
        </Card>
      )}
      {graph && <Card title="Relations" actions={<button className="btn" onClick={() => setGraph(null)}>Hide</button>}>
        {graph.edges.length === 0 ? <Note>No recorded relations for this document yet.</Note> : (
          <ul className="space-y-1 text-sm">{graph.edges.map((e: any, i: number) => {
            const label = (n: string) => graph.nodes.find((x: any) => x.id === n)?.label ?? n;
            return <li key={i}>{label(e.src)} <span className="text-teal">{e.rel.replaceAll("_", " ")}</span> {label(e.dst)}</li>;
          })}</ul>
        )}</Card>}
      <Card title="Search the library">
        <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); setSearched(query); }}>
          <input aria-label="Search the library" className="field" placeholder="Search your documents" value={query} onChange={(e) => setQuery(e.target.value)} />
          <button className="btn" disabled={query.trim().length < 2}>Search</button>
        </form>
        <ErrorBox message={hits.error?.message} />
        {hits.data && (<>
          <Note>Mode: {hits.data.mode}{hits.data.status?.degraded && <> <Status value="degraded" /> {hits.data.status.degraded_reason}</>}</Note>
          <ul className="mt-2 space-y-2">{hits.data.results.map((h: any) => (
            <li key={h.id} className="rounded-md border border-ink-700 p-2 text-sm"><b>{h.title}</b> <span className="text-xs text-mute">{h.page ? `p. ${h.page}` : h.section ?? ""}</span><div className="text-mute">{h.text.slice(0, 400)}</div></li>
          ))}{hits.data.results.length === 0 && <li className="text-sm text-mute">No matches.</li>}</ul>
        </>)}
      </Card>
      {open && <SourceDrawer {...open} onClose={() => setOpen(null)} />}
    </Page>
  );
}
