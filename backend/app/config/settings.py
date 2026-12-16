"""Typed configuration. Sources, lowest to highest: defaults, agentic.toml, AR_* env vars,
runtime overrides saved through PUT /settings (stored versioned in the database)."""
from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

REPO_ROOT = Path(__file__).resolve().parents[3]
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class InferenceSettings(Strict):
    base_url: str = "http://127.0.0.1:8090/v1"
    fast_alias: str = ""  # empty = discover from what the server reports as loaded
    reasoning_alias: str = ""
    request_timeout_seconds: float = Field(300, ge=5, le=3600)
    max_concurrency_per_alias: int = Field(1, ge=1, le=8)
    context_window_override: int = Field(0, ge=0)  # 0 = use what the server reports
    default_context_window: int = Field(8192, ge=2048)  # used only when nothing reports one
    disable_thinking: bool = True
    # Extra output tokens for reasoning, per agent role (planner, review, extract, verify, conflict, followup,
    # synthesize, audit, triage). A role listed with more than 0 thinks; the others do not.
    thinking_budgets: dict[str, int] = Field(default_factory=dict)
    send_no_history: bool = True  # ask Studio not to archive prompt content
    allow_remote_endpoint: bool = False
    release_models_we_loaded: bool = True
    # Start an installed Dual GPU Studio with the app. File-only: these choose a program to run.
    autostart: bool = False
    studio_dir: str = ""
    studio_config: str = ""  # a Studio TOML owned by this app
    studio_python: str = ""  # empty = the base interpreter of this environment


class ProviderSettings(Strict):
    enabled: bool = False
    base_url: str = ""
    api_key_env: str = ""
    free_confirmed: bool = False  # operator attests the credential cannot be charged
    daily_cap: int = Field(200, ge=0)
    min_interval_seconds: float = Field(1.0, ge=0)


def default_providers() -> dict[str, ProviderSettings]:
    p = ProviderSettings
    return {
        "searxng": p(enabled=True, base_url="http://127.0.0.1:8888", daily_cap=1000, min_interval_seconds=0.5),
        "arxiv": p(enabled=True, base_url="https://export.arxiv.org/api/query", min_interval_seconds=3.1),
        "openalex": p(enabled=True, base_url="https://api.openalex.org", api_key_env="AR_OPENALEX_KEY",
                      daily_cap=90, min_interval_seconds=0.2),
        "crossref": p(enabled=True, base_url="https://api.crossref.org", daily_cap=1000, min_interval_seconds=1.0),
        "github": p(enabled=True, base_url="https://api.github.com", api_key_env="AR_GITHUB_TOKEN",
                    daily_cap=300, min_interval_seconds=6.5),
        "huggingface": p(enabled=True, base_url="https://huggingface.co", api_key_env="AR_HF_TOKEN",
                         daily_cap=300, min_interval_seconds=1.0),
        "semantic_scholar": p(base_url="https://api.semanticscholar.org/graph/v1", api_key_env="AR_S2_KEY",
                              min_interval_seconds=1.1),
        "unpaywall": p(base_url="https://api.unpaywall.org/v2", api_key_env="AR_UNPAYWALL_EMAIL"),
        "europepmc": p(base_url="https://www.ebi.ac.uk/europepmc/webservices/rest"),
        "tavily": p(base_url="https://api.tavily.com", api_key_env="AR_TAVILY_KEY", daily_cap=30),
        "rss": p(),  # base_url holds the feed URLs, space separated
    }


class RetrievalSettings(Strict):
    embedding_model: str = ""  # local sentence-transformers model directory or cached id
    reranker_model: str = ""
    nli_model: str = ""
    device: str = "cpu"
    vector_backend: Literal["sqlite"] = "sqlite"
    chunk_tokens: int = Field(500, ge=100, le=2000)
    chunk_overlap: float = Field(0.12, ge=0, le=0.4)
    rrf_k: int = Field(60, ge=1)
    shortlist: int = Field(50, ge=5, le=500)
    mode: Literal["fusion", "lexical", "dense"] = "fusion"
    rerank: bool = True
    # Without a cross-encoder, the local language model rates search results and passages by meaning.
    llm_rerank: bool = True


class FetchSettings(Strict):
    max_bytes: int = Field(15_000_000, ge=10_000)
    max_pdf_pages: int = Field(150, ge=1)
    timeout_seconds: float = Field(30, ge=1)
    max_redirects: int = Field(5, ge=0, le=10)
    per_domain_interval_seconds: float = Field(1.0, ge=0)
    respect_robots: bool = True
    user_agent: str = "AgenticResearcher/0.1 (local personal research tool)"
    contact_email: str = ""  # optional; sent to Crossref polite pool only if set
    parse_timeout_seconds: float = Field(60, ge=5)


class ExperimentSettings(Strict):
    enabled: bool = False
    runtime: Literal["docker", "podman"] = "docker"
    image: str = "python:3.12-slim"  # must already exist locally; never pulled


class Settings(Strict):
    data_dir: str = str(REPO_ROOT / "data")
    host: str = "127.0.0.1"
    port: int = Field(8765, ge=1, le=65535)
    allow_lan: bool = False
    tls_certfile: str = ""  # required, with tls_keyfile, for any non-loopback bind
    tls_keyfile: str = ""
    fixture_mode: bool = False
    local_only: bool = False
    timezone: str = "Asia/Kolkata"
    import_roots: list[str] = Field(default_factory=list)  # folders the library may read
    disk_limit_mb: int = Field(5000, ge=100)
    inference: InferenceSettings = Field(default_factory=InferenceSettings)
    providers: dict[str, ProviderSettings] = Field(default_factory=default_providers)
    retrieval: RetrievalSettings = Field(default_factory=RetrievalSettings)
    fetch: FetchSettings = Field(default_factory=FetchSettings)
    experiments: ExperimentSettings = Field(default_factory=ExperimentSettings)

    @property
    def data_path(self) -> Path:
        return Path(self.data_dir)

    def validate_policy(self) -> None:
        url = urlsplit(self.inference.base_url)
        if url.scheme not in {"http", "https"} or not url.hostname or url.username:
            raise ValueError("inference.base_url must be a plain http(s) URL")
        if url.hostname not in LOOPBACK_HOSTS and not self.inference.allow_remote_endpoint:
            raise ValueError("A non-loopback inference endpoint needs inference.allow_remote_endpoint=true "
                             "(prompts, including private text, would leave this machine).")
        if self.host not in LOOPBACK_HOSTS and not self.allow_lan:
            raise ValueError("Binding beyond loopback needs allow_lan=true")
        if self.host not in LOOPBACK_HOSTS and not (Path(self.tls_certfile).is_file() and Path(self.tls_keyfile).is_file()):
            raise ValueError("LAN access needs TLS: set tls_certfile and tls_keyfile to existing files")


# Only these may change through the API; paths, network binding and remote trust need the file.
EDITABLE = {"local_only", "timezone", "import_roots", "disk_limit_mb", "inference", "providers",
            "retrieval", "fetch", "experiments"}
NOT_EDITABLE_NESTED = {("inference", "allow_remote_endpoint"), ("inference", "base_url_remote"),
                       ("inference", "autostart"), ("inference", "studio_dir"), ("inference", "studio_config"),
                       ("inference", "studio_python")}


def deep_merge(base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in over.items():
        out[key] = deep_merge(out[key], value) if isinstance(value, dict) and isinstance(out.get(key), dict) else value
    return out


def load_settings(path: Path | None = None, overrides: dict[str, Any] | None = None) -> Settings:
    data = Settings().model_dump()
    path = path or Path(os.environ.get("AR_CONFIG", REPO_ROOT / "agentic.toml"))
    if path.is_file():
        with open(path, "rb") as handle:
            data = deep_merge(data, tomllib.load(handle))
    env = os.environ
    for name, target in (("AR_DATA_DIR", "data_dir"), ("AR_PORT", "port"), ("AR_HOST", "host")):
        if env.get(name):
            data[target] = env[name]
    for name, target in (("AR_FIXTURE_MODE", "fixture_mode"), ("AR_LOCAL_ONLY", "local_only")):
        if env.get(name):
            data[target] = env[name].lower() in {"1", "true", "yes"}
    if env.get("AR_STUDIO_BASE_URL"):
        data["inference"]["base_url"] = env["AR_STUDIO_BASE_URL"]
    if overrides:
        data = deep_merge(data, overrides)
    settings = Settings.model_validate(data)
    settings.validate_policy()
    return settings


def load_env_file(path: Path) -> None:
    """Load KEY=VALUE secrets without overriding the real environment."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"'))
