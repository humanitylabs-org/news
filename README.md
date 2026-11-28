# News

The owner's Watch list and News, the stories his morning report chose each day, with their links and the sources
being watched; also the Morning Report's Watch list and News sections (`GET /api/report`, format
`wizard.report-section/1`, ids `news.watch` and `news.headlines`).

- Collection stays in the owner's morning job (it already pays for the X/Bright Data calls and runs the one model that
  writes the summaries). That job sends the finished day here with `POST /api/ingest` (box-only, no Origin, no
  forwarded headers). News adds no paid or model calls.
- News owns the stored days, the no-repeat memory (`GET /api/freshness?exclude=<day>`: every story URL and topic shown
  on other days) and the retired stories (`POST /api/retire`, MCP `news_retire`).
- Screen: read-only; the day's items with links, older days, and the watched sources. **Reply** on a story opens an
  unsent main Chats draft with it attached (`WizardApp.nav.openContextDraft`, payload in each `/api/day` item's
  `reply`); the app never sends anything.

- X posts as cards (switch `news:x-cards`, off by default; humanitylabs-org/news#5): watch items may carry the X
  `post` behind them (name, @handle, avatar, date, full text, photos, one quoted post). It is always stored; with the
  switch on the screen draws it like the post on X, `GET /api/report` adds a `card` (`kind: xposts`) to `news.watch`
  next to the unchanged `lines`, and the box fetches the images once (photos as twimg's JPEG rendition, at most
  1200 px wide) and serves them from `GET /api/media/<sha>`, so reading the report never contacts X.

Run locally: `DATA_DIR=/tmp/news PORT=8846 BIND=127.0.0.1 python3 app/server.py`. Tests: `python3 -m unittest discover -s tests`.
Package: `python3 tools/package.py` then `wam check .`.
