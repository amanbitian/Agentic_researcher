import { useState, type FormEvent } from "react";
import { api } from "../api/client";
import { useAction, useApi } from "../hooks/useApi";
import { Card, ErrorBox, Note, Page } from "../components/ui";

const DRAFT = "ar_draft";
const BUDGETS = [["sources", "Sources"], ["queries", "Search queries"], ["rounds", "Rounds"], ["wall_seconds", "Time limit (s)"],
  ["llm_input_tokens", "Model input tokens"], ["llm_output_tokens", "Model output tokens"]];

export default function NewResearch() {
  const [form, setForm] = useState(() => ({
    goal: "", mode: "standard", scope: "web", collections: [] as string[], date_from: "", language: "en", source_types: [] as string[],
    review_plan: true, template: "research", budgets: {} as Record<string, number>, role_aliases: {} as Record<string, string>,
    ...JSON.parse(sessionStorage.getItem(DRAFT) || "{}"),
  }));
  const [files, setFiles] = useState<File[]>([]);
  const presets = useApi<any>("/presets");
  const collections = useApi<any>("/collections");
  const aliases = useApi<any>("/inference/aliases", 10000);
  const capabilities = useApi<any>("/inference/capabilities", 10000);
  const action = useAction();
  const set = (patch: Partial<typeof form>) => {
    const next = { ...form, ...patch };
    setForm(next);
    sessionStorage.setItem(DRAFT, JSON.stringify(next));
  };
  const toggle = (list: string[], value: string) => (list.includes(value) ? list.filter((v) => v !== value) : [...list, value]);
  const needsCollection = form.scope !== "web" && form.collections.length === 0 && files.length === 0;
  const unavailable = aliases.data ? Object.entries<any>(aliases.data).filter(([, a]) => !a.available) : [];

  const submit = (event: FormEvent) => {
    event.preventDefault();
    action.run(async () => {
      let selected: string[] = form.collections;
      const scope = files.length && form.scope === "web" ? "mixed" : form.scope;
      if (files.length) {
        const created = await api("/collections", "POST", { name: `Attachments ${new Date().toISOString().slice(0, 19)}` });
        for (const file of files) {
          const body = new FormData();
          body.append("file", file);
          await api(`/collections/${created.id}/upload`, "POST", body);
        }
        selected = [...selected, created.id];
      }
      const run = await api("/runs", "POST", { ...form, scope, collections: scope === "web" ? [] : selected });
      sessionStorage.removeItem(DRAFT);
      location.hash = `#/investigations/${run.id}`;
    });
  };

  return (
    <Page title="New research">
      <form onSubmit={submit} className="space-y-4">
        <Card>
          <label className="label" htmlFor="goal">Research goal or question</label>
          <textarea id="goal" className="field" rows={4} required minLength={8} maxLength={4000} value={form.goal} onChange={(e) => set({ goal: e.target.value })}
            placeholder="What do you want to find out? State the constraints that matter." />
          <div className="mt-3 grid gap-3 md:grid-cols-3">
            <div><label className="label" htmlFor="mode">Mode</label>
              <select id="mode" className="field" value={form.mode} onChange={(e) => set({ mode: e.target.value, budgets: {} })}>
                <option value="quick">Quick</option><option value="standard">Standard</option><option value="deep">Deep</option><option value="exhaustive">Exhaustive</option>
              </select></div>
            <div><label className="label" htmlFor="template">Report template</label>
              <select id="template" className="field" value={form.template} onChange={(e) => set({ template: e.target.value })}>
                {["research", "literature_review", "comparison", "decision_support", "fact_check", "experiment", "update"].map((t) => <option key={t} value={t}>{t.replaceAll("_", " ")}</option>)}
              </select></div>
            <div><label className="label" htmlFor="date">Developments since</label>
              <input id="date" type="date" className="field" value={form.date_from} onChange={(e) => set({ date_from: e.target.value })} /></div>
          </div>
          <label className="mt-3 flex items-center gap-2 text-sm"><input type="checkbox" checked={form.review_plan} onChange={(e) => set({ review_plan: e.target.checked })} />
            Pause after planning so I can review and edit the plan</label>
        </Card>

        <Card title="Scope and privacy">
          <fieldset className="flex flex-wrap gap-4 text-sm"><legend className="label">Where to look</legend>
            {[["web", "Public web sources"], ["local", "Private: my library only (no outbound requests)"], ["mixed", "Both"]].map(([value, label]) => (
              <label key={value} className="flex items-center gap-2"><input type="radio" name="scope" checked={form.scope === value} onChange={() => set({ scope: value })} />{label}</label>
            ))}
          </fieldset>
          {form.scope !== "web" && (
            <fieldset className="mt-3"><legend className="label">Collections</legend>
              {collections.data?.items.length ? collections.data.items.map((c: any) => (
                <label key={c.id} className="mr-4 inline-flex items-center gap-2 text-sm"><input type="checkbox" checked={form.collections.includes(c.id)}
                  onChange={() => set({ collections: toggle(form.collections, c.id) })} />{c.name} ({c.sources})</label>
              )) : <Note>No collections yet. Attach files below or import in the Research library.</Note>}
            </fieldset>
          )}
          <label className="label mt-3" htmlFor="files">Attachments (stored locally as a private collection)</label>
          <input id="files" type="file" multiple className="field" accept=".pdf,.md,.txt,.html,.docx,.csv,.json" onChange={(e) => setFiles(Array.from(e.target.files ?? []))} />
          {form.scope !== "local" && <fieldset className="mt-3"><legend className="label">Source types (all if none ticked)</legend>
            {["web", "paper", "repository", "model_card"].map((t) => (
              <label key={t} className="mr-4 inline-flex items-center gap-2 text-sm"><input type="checkbox" checked={form.source_types.includes(t)} onChange={() => set({ source_types: toggle(form.source_types, t) })} />{t.replace("_", " ")}</label>
            ))}</fieldset>}
        </Card>

        <Card title="Budgets and models">
          {presets.data && (
            <div className="grid gap-3 md:grid-cols-3">
              {BUDGETS.map(([key, label]) => (
                <div key={key}><label className="label" htmlFor={key}>{label}</label>
                  <input id={key} type="number" min={1} className="field" placeholder={`preset: ${presets.data[form.mode]?.[key] ?? "?"}`} value={form.budgets[key] ?? ""}
                    onChange={(e) => { const budgets = { ...form.budgets }; if (e.target.value) budgets[key] = Number(e.target.value); else delete budgets[key]; set({ budgets }); }} /></div>
              ))}
            </div>
          )}
          <div className="mt-3 grid gap-3 md:grid-cols-2">
            {["fast", "reasoning"].map((tier) => (
              <div key={tier}><label className="label" htmlFor={tier}>{tier === "fast" ? "Extraction model" : "Planning and synthesis model"}</label>
                <select id={tier} className="field" value={form.role_aliases[tier] ?? ""} onChange={(e) => {
                  const role_aliases = { ...form.role_aliases }; if (e.target.value) role_aliases[tier] = e.target.value; else delete role_aliases[tier]; set({ role_aliases });
                }}>
                  <option value="">Default{aliases.data?.[tier]?.alias ? ` (${aliases.data[tier].alias})` : ""}</option>
                  {capabilities.data?.models.map((m: any) => <option key={m.id} value={m.id}>{m.id}{m.loaded === false ? " (loads on demand)" : ""}</option>)}
                </select></div>
            ))}
          </div>
          {unavailable.length > 0 && (
            <Note tone="text-warn">Model not ready: {unavailable.map(([tier, a]) => `${tier} (${a.reason})`).join("; ")}. The run will pause at planning until it is.</Note>
          )}
        </Card>
        <ErrorBox message={action.error} />
        <button className="btn btn-primary" disabled={action.busy || form.goal.trim().length < 8 || needsCollection}>{action.busy ? "Starting…" : "Start research"}</button>
        {needsCollection && <Note tone="text-warn">Pick a collection or attach a file for private or mixed scope.</Note>}
      </form>
    </Page>
  );
}
