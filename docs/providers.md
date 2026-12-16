# Providers: terms checked 16 December 2026

Checked by reading public documentation pages. No provider API was called while building this app. Terms change:
re-check before heavy use. "Not verified" means exactly that.

| Provider | Default | What the documentation said | App limit |
| --- | --- | --- | --- |
| SearXNG (your instance) | on | `/search?q=&format=json`; JSON must be enabled. Response field names not re-verified | 0.5 s spacing, 1000/day |
| arXiv | on | 1 request per 3 s, one connection; metadata is CC0; Atom | 3.1 s spacing |
| OpenAlex | on | Keyless USD 0.10/day, 10 req/s; free key USD 1/day; prepaid usage only if you buy it | 90/day |
| Crossref | on | Public pool 1 query/s; polite pool (contact email) 3/s; free | 1 s spacing |
| GitHub search | on | 10/min anonymous, 30/min authenticated | 6.5 s spacing |
| Hugging Face | on | Anonymous 500 API requests per 5 min. Search parameters not re-verified | 1 s spacing |
| Semantic Scholar | off | Free; with key 1 request/s. Endpoints not verified | 1.1 s spacing |
| Unpaywall | off | Documentation page did not load: **not verified** | needs contact email |
| Europe PMC | off | Documentation returned 403: **not verified** | — |
| Tavily | off | Free 1,000 credits/month; pay-as-you-go USD 0.008/credit if turned on; `/usage` reports plan and limit | refused unless you confirm and `/usage` shows no paid limit; 30/day |
| RSS | off | Your own feed list | 200/day |

The Semantic Scholar, Unpaywall, Europe PMC and Hugging Face adapters are written from documented conventions and
tested only against fixtures; expect to adjust them on first live use.
