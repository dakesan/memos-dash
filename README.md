# memos-dash

A side-by-side dashboard that pairs a [Memos](https://www.usememos.com/)
instance with today's Google Calendar agenda. The Memos UI is embedded in an
iframe; the calendar pane is rendered by a small FastAPI service that calls
the [`gog`](https://github.com/dakesan/gogcli) CLI to read events from Google
Calendar.

## Screenshot / Layout

```
+----------------------------+----------------------------+
| Memos (iframe @ :5230)     | Today (Google Calendar)    |
|                            | 09:00  Standup             |
|                            | 10:30  Design review       |
|                            | 13:00  1:1 ...             |
+----------------------------+----------------------------+
```

## Requirements

- Python 3.12 or later (managed via [`uv`](https://docs.astral.sh/uv/))
- A running [Memos](https://github.com/usememos/memos) instance reachable at
  `http://<this-host>:5230` (the iframe URL is derived from the browser's
  current hostname, so the dashboard and Memos must share a hostname)
- [`gog`](https://github.com/dakesan/gogcli) installed and authenticated for
  Google Calendar access (`gog calendar list --today -j` must succeed)

## Install

```bash
git clone https://github.com/dakesan/memos-dash.git
cd memos-dash
uv sync
cp .env.example .env  # then fill in GOG_KEYRING_PASSWORD
```

## Run

```bash
uv run uvicorn api:app --host 0.0.0.0 --port 5231
```

Open `http://<host>:5231/` in a browser.

The `/api/cal/today` endpoint returns the cached event list as JSON; pass
`?refresh=true` to bypass the 60-second cache.

## Configuration

| Variable | Purpose |
|----------|---------|
| `GOG_KEYRING_PASSWORD` | Keyring password forwarded to `gog` so it can unlock cached Google credentials non-interactively. |

The iframe URL is built from `location.hostname` + port `5230` in
`index.html`. Edit that file if your Memos instance lives elsewhere.

## License

MIT — see [LICENSE](LICENSE).

This project depends on external services that ship under their own
licenses; if you redistribute a bundle that includes them, comply with each:

- [Memos](https://github.com/usememos/memos) — MIT
- [memos-mcp](https://github.com/dakesan/memos-mcp) (fork of
  [`arrow2nd/ruru-memos-mcp`](https://github.com/arrow2nd/ruru-memos-mcp)) —
  MIT
- [gogcli](https://github.com/dakesan/gogcli) — see its repository
