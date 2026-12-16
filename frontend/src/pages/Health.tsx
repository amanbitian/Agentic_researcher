import { useState } from "react";
import { api } from "../api/client";
import { useAction, useApi } from "../hooks/useApi";
import { Card, ErrorBox, Loading, Note, Page, Status, num, when } from "../components/ui";

const gb = (bytes?: number | null) => (bytes == null ? "unavailable" : `${(bytes / 1e9).toFixed(1)} GB`);
const unit = (value: number | null | undefined, suffix: string) => (value == null ? "unavailable" : `${value}${suffix}`);

export default function Health() {
  const health = useApi<any>("/system/health", 8000);
  const metrics = useApi<any>("/system/metrics", 5000);
  const providers = useApi<any>("/providers", 8000);
  const [probe, setProbe] = useState<any>(null);
  const action = useAction();
  const inference = health.data?.components.inference;
  const gpu = metrics.data?.gpu;
  return (
    <Page title="Models & GPU health">
      <ErrorBox message={health.error?.message || action.error} />
      <Card title="Dual GPU Studio" actions={<button className="btn" disabled={action.busy} title="Sends one tiny request per role; may load a model" onClick={() => action.run(async () => setProbe(await api("/inference/probe", "POST")))}>Test roles</button>}>
        {!inference ? <Loading /> : (<>
          <p className="text-sm">{inference.endpoint} <Status value={inference.reachable ? "ok" : "unavailable"} /></p>
          {inference.error && <Note tone="text-warn">{inference.error}</Note>}
          <div className="overflow-x-auto" tabIndex={0}><table className="mt-2 w-full"><thead><tr><th className="th">Role</th><th className="th">Alias</th><th className="th">Model</th><th className="th">Context</th><th className="th">State</th></tr></thead>
            <tbody>{Object.entries<any>(inference.aliases ?? {}).map(([role, a]) => (
              <tr key={role}><td className="td">{role}</td><td className="td">{a.alias || "—"}<div className="text-xs text-mute">{a.source}</div></td><td className="td">{a.model ?? "—"}</td><td className="td">{num(a.context_window)}</td>
                <td className="td">{a.available ? <Status value="ok" /> : <><Status value="unavailable" /> <span className="text-xs text-mute">{a.reason}</span></>}</td></tr>
            ))}</tbody></table></div>
          {probe && Object.entries<any>(probe).map(([role, p]) => <Note key={role} tone={p.ok ? "text-good" : "text-bad"}>{role}: {p.ok ? `replied in ${num(p.latency_ms)} ms` : p.error}</Note>)}
        </>)}
      </Card>
      <Card title="GPU telemetry">
        {!gpu ? <Loading /> : !gpu.available ? <Note>Unavailable: {gpu.reason}</Note> : (<>
          <Note>Source: {gpu.source}</Note>
          <div className="overflow-x-auto" tabIndex={0}><table className="w-full"><thead><tr><th className="th">GPU</th><th className="th">Busy</th><th className="th">VRAM</th><th className="th">Edge temperature</th><th className="th">Power</th></tr></thead>
            <tbody>{gpu.gpus.map((g: any, i: number) => (
              <tr key={i}><td className="td">{g.name}</td><td className="td">{unit(g.latest?.gpu_busy_pct, "%")}</td><td className="td">{gb(g.latest?.vram_used_bytes)} / {gb(g.vram_total_bytes)}</td>
                <td className="td">{unit(g.latest?.temp_edge_c, " °C")}</td><td className="td">{unit(g.latest?.power_w, " W")}</td></tr>
            ))}</tbody></table></div></>)}
      </Card>
      <Card title="Measured model calls">
        {!metrics.data ? <Loading /> : metrics.data.model_calls.length === 0 ? <Note>No model calls recorded yet.</Note> : (<>
          <Note>Latency p50 {num(metrics.data.model_latency_ms.p50)} ms · p95 {num(metrics.data.model_latency_ms.p95)} ms over {metrics.data.model_latency_ms.samples} calls</Note>
          <div className="overflow-x-auto" tabIndex={0}><table className="w-full"><thead><tr><th className="th">Role</th><th className="th">Alias</th><th className="th">Calls</th><th className="th">Failed</th><th className="th">Queue ms</th><th className="th">First token ms</th><th className="th">Latency ms</th><th className="th">Tokens in / out</th><th className="th">Decode tok/s</th></tr></thead>
            <tbody>{metrics.data.model_calls.map((m: any) => (
              <tr key={m.role + m.alias}><td className="td">{m.role}</td><td className="td">{m.alias}</td><td className="td">{m.calls}</td><td className="td">{m.failures}</td><td className="td">{num(m.avg_queue_ms)}</td><td className="td">{num(m.avg_ttft_ms)}</td><td className="td">{num(m.avg_latency_ms)}</td>
                <td className="td">{num(m.input_tokens)} / {num(m.output_tokens)}</td><td className="td">{num(m.decode_tokens_per_second, 1)}</td></tr>
            ))}</tbody></table></div></>)}
        {metrics.data?.cache.length > 0 && <Note>Cache hit rates: {metrics.data.cache.map((c: any) => `${c.kind} ${Math.round((100 * c.hits) / Math.max(1, c.hits + c.misses))}% (${c.hits}/${c.hits + c.misses})`).join(" · ")}</Note>}
      </Card>
      <Card title="Search providers">
        {!providers.data ? <Loading /> : (
          <div className="overflow-x-auto" tabIndex={0}><table className="w-full"><thead><tr><th className="th">Provider</th><th className="th">State</th><th className="th">Used today</th><th className="th">Resets</th><th className="th">Last error</th></tr></thead>
            <tbody>{providers.data.items.map((p: any) => (
              <tr key={p.id}><td className="td">{p.id}<div className="text-xs text-mute">{p.purpose}</div></td><td className="td"><Status value={p.usable ? "ok" : "unavailable"} /><div className="text-xs text-mute">{p.reason}</div></td>
                <td className="td">{p.used_today} / {p.daily_cap}</td><td className="td text-xs">{when(p.reset_at)}</td><td className="td text-xs text-mute">{p.last_error ?? "—"}</td></tr>
            ))}</tbody></table></div>
        )}
      </Card>
    </Page>
  );
}
