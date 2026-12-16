# Security and threat model

Single operator, one workstation. Assets: private documents and notes, the local access token, provider keys,
the GPUs' time, and the guarantee that nothing costs money.

## Threats and controls

| Threat | Control | Residual risk |
| --- | --- | --- |
| A web page instructs the model | Text is fenced as untrusted data; the model has no tools; claims need verbatim quotes; report citations are assigned by code | A page can still state falsehoods, or bias extraction and verification by the model |
| Fabricated citations | A quote must exist in the stored text; the renderer owns numbering | The verifier's judgement of meaning can be wrong |
| SSRF via result URLs | Only http(s) on 80/443/8080/8443; every resolved address must be public; the connection is pinned to the vetted IP; redirects rechecked | A public host can proxy elsewhere |
| Hostile files | Size, ratio, type and page limits; parsing in a child process with a time limit | The child is not an OS sandbox; a parser vulnerability runs with your user rights |
| Cross-site requests to the local API | Loopback bind, Host and Origin checks, no CORS, no cookies | No token on loopback (operator's choice): any program or user account on this machine can read your research and start runs |
| LAN exposure | Off by default; needs `host`, `allow_lan` and TLS files; a bearer token is then required | In LAN mode the token is the only authentication; not tested live |
| Private text leaving the machine | `local` scope and local-only mode block research requests; private passages are never used to form queries; a non-loopback model endpoint needs explicit opt-in | With `mixed` scope, search queries come from your goal and plan: do not put secrets in them |
| Accidental spend | Only no-charge providers; keyed or metered ones are off until you attest they cannot bill; Tavily is refused if pay-as-you-go is on; daily caps | Provider terms can change; review `docs/providers.md` |
| Running model-written or downloaded code | None. Experiments need an approval bound to the exact plan digest and run with no network, read-only root, limits, no GPU | A container is not a VM; never executed in testing |
| MCP client leaks data to a cloud model | Read-only public material by default; private access and run start are separate opt-ins; calls audited | Once enabled, the client decides where the text goes |
| Secrets in logs | Headers, keys and sensitive query parameters redacted; no access log; no telemetry service | Database, artifacts and exports are plain files |

## Data handling

- All data is under `data/`. Protect it with your OS account; it is not encrypted by the app.
- In LAN mode the web UI keeps the access token in the browser's local storage for this origin.
- Studio is asked not to archive prompts (`X-DGPU-No-History`). The app cannot verify that it complies.
- Deletion: investigations and collections can be deleted in the UI. Cited documents are protected until the
  investigations citing them are deleted. Original files on disk are never touched. Deletion is not a secure wipe,
  and earlier backups and exports you downloaded still hold copies.
- Retention: nothing is deleted automatically.
- `audit_log` records settings changes, imports, deletions, approvals and MCP calls. It is not tamper-proof.
