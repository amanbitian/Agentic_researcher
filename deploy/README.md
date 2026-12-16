# Deployment (local only)

Nothing here publishes a service to the internet. See docs/operations.md for the full guide.

- `compose.yml` — optional SearXNG on 127.0.0.1:8888 (needed for general web search).
- `systemd/agentic-researcher.service` — Ubuntu user service.

On Windows, run `python scripts/serve.py` in a terminal, or register it with Task Scheduler.
Neither the compose file nor the unit file has been exercised on a live host in this repository's
test runs; treat them as starting points.
