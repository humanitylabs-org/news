---
name: news
description: Use when the owner asks about his Watch list or News, the sources watched for them, or says a story keeps showing up.
version: 0.1.1
license: GPL-3.0-only
metadata:
  hermes:
    tags: [news, watch-list, morning-report]
    related_skills: []
---
# News (job: news)

The day's Watch list (new things from the people and projects the owner follows) and News (a few headlines), the
stories his morning report chose, each with its source link. Tools on this app's MCP:

- `news_today(date?)` (read-only): one day's items (`watch`: source, url, verbatim, text, why; `news`: source, url,
  summary, bold) plus `gap` (sources that did not respond). Omit `date` for the latest day; pass the owner's local
  date (YYYY-MM-DD) otherwise.
- `news_sources()` (read-only): the people, feeds and X searches the collector watches.
- `news_retire(url)` or `news_retire(source, terms)`: when the owner says a story keeps coming back. A URL retires
  that one story; source plus terms (words that must all appear) retires a topic from that source. The person stays
  followed. Only on his request.
- `news_status()`: days stored, latest day, retired counts.

Quote item text literally and keep the links. The app never fetches, searches or summarises and makes no paid or model
calls; the morning collection job sends it the day's stories, so a missing day means that job did not run or failed:
say so, never invent stories. The Morning Report shows the same stories from `GET /api/report`.
