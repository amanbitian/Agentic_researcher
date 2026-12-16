import { useEffect, useState } from "react";
import { setToken } from "./api/client";
import { useApi } from "./hooks/useApi";
import { ErrorBox } from "./components/ui";
import Overview from "./pages/Overview";
import NewResearch from "./pages/NewResearch";
import Investigations from "./pages/Investigations";
import Evidence from "./pages/Evidence";
import Reports from "./pages/Reports";
import Library from "./pages/Library";
import Watchlists from "./pages/Watchlists";
import Experiments from "./pages/Experiments";
import Health from "./pages/Health";
import Evaluation from "./pages/Evaluation";
import Settings from "./pages/Settings";

const NAV = [
  ["", "Overview"], ["new", "New research"], ["investigations", "Investigations"], ["evidence", "Evidence"],
  ["reports", "Reports"], ["library", "Research library"], ["watchlists", "Watchlists"], ["experiments", "Experiments"],
  ["health", "Models & GPU"], ["evaluation", "Evaluation"], ["settings", "Settings"],
] as const;

const VIEWS: Record<string, (props: { id: string }) => React.ReactNode> = {
  "": Overview, new: NewResearch, investigations: Investigations, evidence: Evidence, reports: Reports, library: Library,
  watchlists: Watchlists, experiments: Experiments, health: Health, evaluation: Evaluation, settings: Settings,
};

function useRoute(): [string, string] {
  const read = () => location.hash.replace(/^#\/?/, "");
  const [route, setRoute] = useState(read);
  useEffect(() => {
    const change = () => setRoute(read());
    window.addEventListener("hashchange", change);
    return () => window.removeEventListener("hashchange", change);
  }, []);
  const [page, id = ""] = route.split("/");
  return [page, id];
}

export default function App() {
  const [page, id] = useRoute();
  const [open, setOpen] = useState(false);
  const [draftToken, setDraftToken] = useState("");
  const health = useApi<any>("/system/health", 15000);
  useEffect(() => setOpen(false), [page, id]);

  const offline = health.error?.status === 0;
  const unauthorized = health.error?.status === 401;
  const View = VIEWS[page] ?? Overview;

  return (
    <div className="flex h-full flex-col md:flex-row">
      <a href="#main" className="sr-only focus:not-sr-only focus:absolute focus:z-30 focus:bg-ink-800 focus:p-2"
        onClick={(e) => { e.preventDefault(); document.getElementById("main")?.focus(); }}>Skip to content</a>
      <header className="flex items-center justify-between border-b border-ink-700 bg-ink-900 px-4 py-2 md:hidden">
        <span className="font-semibold text-teal">Agentic Researcher</span>
        <button className="btn" aria-expanded={open} aria-controls="nav" onClick={() => setOpen(!open)}>Menu</button>
      </header>
      <nav id="nav" aria-label="Main" className={`${open ? "block" : "hidden"} shrink-0 border-ink-700 bg-ink-900 p-3 md:block md:w-52 md:border-r`}>
        <div className="mb-4 hidden px-2 font-semibold text-teal md:block">Agentic Researcher</div>
        <ul className="space-y-0.5">
          {NAV.map(([path, label]) => (
            <li key={path}>
              <a href={`#/${path}`} aria-current={page === path ? "page" : undefined}
                className={`block rounded-md px-3 py-2 text-sm no-underline ${page === path ? "bg-ink-700 text-teal" : "text-text hover:bg-ink-800"}`}>{label}</a>
            </li>
          ))}
        </ul>
      </nav>
      <main id="main" tabIndex={-1} className="min-w-0 flex-1 overflow-y-auto">
        {health.data?.fixture_mode && (
          <div className="border-b border-amber-800 bg-amber-950 px-4 py-2 text-sm font-semibold text-warn" role="status">
            FIXTURE MODE — synthetic sources and a rule-based stand-in model. Nothing shown here is research.
          </div>
        )}
        {health.data?.local_only && <div className="border-b border-ink-700 bg-ink-800 px-4 py-1 text-sm text-mute">Local-only mode: outbound research requests are blocked.</div>}
        {offline && <div className="p-4"><ErrorBox message="Cannot reach the backend. Start it with `python -m app`; nothing can run until it is back." /></div>}
        {unauthorized ? (
          <form className="mx-auto mt-10 max-w-md space-y-3 p-4" onSubmit={(e) => { e.preventDefault(); setToken(draftToken); location.reload(); }}>
            <h1 className="text-lg font-semibold">Access token needed</h1>
            <p className="text-sm text-mute">Open the link printed by the backend, or paste the contents of <code>data/auth_token</code>.</p>
            <label className="label" htmlFor="token">Access token</label>
            <input id="token" type="password" className="field" value={draftToken} onChange={(e) => setDraftToken(e.target.value)} />
            <button className="btn btn-primary" disabled={!draftToken}>Continue</button>
          </form>
        ) : (
          <fieldset disabled={offline} className="min-w-0"><View id={id} /></fieldset>
        )}
      </main>
    </div>
  );
}
