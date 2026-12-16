import { useState } from "react";
import { useApi } from "../hooks/useApi";
import { Drawer, ErrorBox, Loading, Note, when } from "./ui";

export function SourceDrawer({ id, version, onClose }: { id: string; version: number; onClose: () => void }) {
  const [shown, setShown] = useState(version);
  const { data, error } = useApi<any>(`/sources/${id}/versions/${shown}`);
  return (
    <Drawer title={data?.title ?? "Source"} onClose={onClose}>
      <ErrorBox message={error?.message} />
      {!data ? <Loading /> : (
        <div className="space-y-3 text-sm">
          <Note>{data.source_type} · retrieved {when(data.fetched_at)} · published {data.published_at ?? "unknown"} · {data.access_level.replaceAll("_", " ")} · licence {data.license ?? "not stated"} · parser {data.parser_version}</Note>
          {data.url && <a className="break-all" href={data.url} target="_blank" rel="noreferrer noopener">{data.url} ↗</a>}
          {data.versions.length > 1 && <div className="flex gap-2">{data.versions.map((v: any) => <button key={v.version} className={`btn ${v.version === shown ? "btn-primary" : ""}`} onClick={() => setShown(v.version)}>v{v.version}</button>)}</div>}
          {data.same_family.length > 0 && <div><b>Same origin (not independent):</b><ul className="list-disc pl-5 text-mute">{data.same_family.map((s: any) => <li key={s.id}>{s.title}</li>)}</ul></div>}
          {data.warnings.map((w: string) => <Note key={w} tone="text-warn">{w}</Note>)}
          <pre className="max-h-[60vh] overflow-auto whitespace-pre-wrap rounded-md border border-ink-700 bg-ink-950 p-3 text-xs" tabIndex={0}>{data.text}</pre>
          {data.text_truncated && <Note>Text shown up to 200,000 characters.</Note>}
        </div>
      )}
    </Drawer>
  );
}
