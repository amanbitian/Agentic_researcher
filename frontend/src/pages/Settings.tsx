import { useEffect, useState } from "react";
import { api } from "../api/client";
import { useAction, useApi } from "../hooks/useApi";
import { Card, ErrorBox, Loading, Note, Page } from "../components/ui";

/** The keys of `next` that differ from `base`; nested objects are compared key by key. */
function changes(base: any, next: any): Record<string, any> {
  const out: Record<string, any> = {};
  for (const [key, value] of Object.entries<any>(next)) {
    if (JSON.stringify(value) === JSON.stringify(base?.[key])) continue;
    out[key] = value && typeof value === "object" && !Array.isArray(value) ? changes(base?.[key], value) : value;
  }
  return out;
}

export default function Settings() {
  const view = useApi<any>("/settings");
  const [draft, setDraft] = useState<any>(null);
  const [tests, setTests] = useState<Record<string, string>>({});
  const [saved, setSaved] = useState("");
  const [version, setVersion] = useState<number | null>(null);
  const [baseline, setBaseline] = useState<any>(null);
  const action = useAction();
  useEffect(() => { if (view.data && !draft) { setDraft(structuredClone(view.data.settings)); setBaseline(view.data.settings); setVersion(view.data.version); } }, [view.data, draft]);
  if (!draft) return <Page title="Settings"><ErrorBox message={view.error?.message} /><Loading /></Page>;

  const get = (path: string[]) => path.reduce((node, key) => node[key], draft);
  const set = (path: string[], value: unknown) => {
    const next = structuredClone(draft);
    let node = next;
    path.slice(0, -1).forEach((k) => (node = node[k]));
    node[path[path.length - 1]] = value;
    setDraft(next);
    setSaved("");
  };
  const text = (label: string, path: string[], type = "text") => (
    <label className="text-xs text-mute">{label}
      <input type={type} className="field" value={get(path) ?? ""} onChange={(e) => set(path, type === "number" ? Number(e.target.value) : e.target.value)} /></label>
  );
  const check = (label: string, path: string[]) => (
    <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={!!get(path)} onChange={(e) => set(path, e.target.checked)} />{label}</label>
  );
  const save = () => action.run(async () => {
    // Send only what was edited, so values from agentic.toml or the environment are not frozen as overrides.
    const next = { ...draft, import_roots: draft.import_roots.filter(Boolean) };
    const body = changes(baseline, next);
    if (!Object.keys(body).length) return setSaved("Nothing changed.");
    const result = await api("/settings", "PUT", body);
    setDraft(structuredClone(result.settings));
    setBaseline(result.settings);
    setVersion(result.version);
    setSaved(`Saved as settings version ${result.version}.`);
  });

  return (
    <Page title="Settings" actions={<button className="btn btn-primary" disabled={action.busy} onClick={save}>Save settings</button>}>
      <ErrorBox message={action.error} />
      {saved && <p className="text-sm text-good" role="status">{saved}</p>}
      <Card title="Dual GPU Studio">
        <div className="grid gap-2 md:grid-cols-3">
          {text("OpenAI-compatible base URL (loopback)", ["inference", "base_url"])}
          {text("Fast model alias (blank = auto)", ["inference", "fast_alias"])}
          {text("Reasoning model alias (blank = auto)", ["inference", "reasoning_alias"])}
          {text("Request timeout (s)", ["inference", "request_timeout_seconds"], "number")}
          {text("Concurrent requests per alias", ["inference", "max_concurrency_per_alias"], "number")}
          {text("Context window override (0 = server)", ["inference", "context_window_override"], "number")}
        </div>
        <div className="mt-2 space-y-1">
          {check("Turn model thinking off", ["inference", "disable_thinking"])}
          {check("Ask Studio not to archive prompt content", ["inference", "send_no_history"])}
          {check("Unload models this app loaded when work ends", ["inference", "release_models_we_loaded"])}
        </div>
      </Card>
      <Card title="Privacy and local files">
        {check("Local-only mode (block all outbound research requests)", ["local_only"])}
        <label className="label mt-2" htmlFor="roots">Folders the library may import from, one per line</label>
        <textarea id="roots" className="field" rows={3} value={draft.import_roots.join("\n")} onChange={(e) => set(["import_roots"], e.target.value.split("\n"))} />
        <div className="mt-2 grid gap-2 md:grid-cols-3">{text("Time zone", ["timezone"])}{text("Disk limit (MB)", ["disk_limit_mb"], "number")}</div>
      </Card>
      <Card title="Search providers (no-charge only)">
        <Note>Keys are read from environment variables or data/secrets.env and are never shown here. A metered account stays disabled until you confirm it cannot bill you.</Note>
        <ul className="mt-2 divide-y divide-ink-700">{Object.entries<any>(draft.providers).map(([name, p]) => (
          <li key={name} className="grid items-end gap-2 py-2 md:grid-cols-[10rem_1fr_7rem_10rem]">
            <div>{check(name, ["providers", name, "enabled"])}{p.api_key_env && <div className="text-xs text-mute">key variable {p.api_key_env}</div>}</div>
            {text(`${name} base URL`, ["providers", name, "base_url"])}
            {text(`${name} daily cap`, ["providers", name, "daily_cap"], "number")}
            <div className="space-y-1">
              {name === "tavily" && check("Free plan only, no pay-as-you-go", ["providers", name, "free_confirmed"])}
              <button className="btn" aria-label={`Test ${name}`} onClick={() => action.run(async () => { const r = await api(`/providers/${name}/test`, "POST"); setTests((t) => ({ ...t, [name]: r.ok ? `ok: ${r.results} result(s)` : r.error })); })}>Test</button>
              {tests[name] && <div className="text-xs text-mute" role="status">{tests[name]}</div>}
            </div>
          </li>
        ))}</ul>
      </Card>
      <Card title="Retrieval (local models only; blank = not used)">
        <div className="grid gap-2 md:grid-cols-3">
          {text("Embedding model path or cached id", ["retrieval", "embedding_model"])}
          {text("Reranker model", ["retrieval", "reranker_model"])}
          {text("NLI model", ["retrieval", "nli_model"])}
          {text("Device", ["retrieval", "device"])}
          {text("Chunk size (tokens)", ["retrieval", "chunk_tokens"], "number")}
          {text("Shortlist per branch", ["retrieval", "shortlist"], "number")}
        </div>
      </Card>
      <Card title="Fetching and experiments">
        <div className="grid gap-2 md:grid-cols-3">{text("Max file size (bytes)", ["fetch", "max_bytes"], "number")}{text("Max PDF pages", ["fetch", "max_pdf_pages"], "number")}{text("Contact email for Crossref (optional)", ["fetch", "contact_email"])}</div>
        <div className="mt-2 space-y-1">{check("Respect robots.txt", ["fetch", "respect_robots"])}{check("Enable sandboxed experiments (each plan still needs approval)", ["experiments", "enabled"])}</div>
      </Card>
      <Card title="Versions and backup">
        <Note>Settings version {version}. Network binding and remote inference trust can only be changed in agentic.toml.</Note>
        <Note>Back up: <code>python scripts/backup.py DEST</code> · Restore: <code>python scripts/restore.py SOURCE</code> (verifies checksums).</Note>
      </Card>
    </Page>
  );
}
