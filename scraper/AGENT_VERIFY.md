# Daily Agent Verification SOP

This is the fixed workflow for the Codex automation that runs after the normal
Python scraper. The scraper collects candidates; the agent performs the
language-level judgement that Python/Gemini cannot safely do.

Core rule: accuracy over coverage. It is better to remove a doubtful record than
to keep a wrong, duplicate, expired, or out-of-scope record.

Sanrio is paused for now to save verification time. The active brands are
Pokemon, Miffy, and Chiikawa. Do not add Sanrio records back during the daily
automation unless a human explicitly re-enables the brand.

## Schedule

- Start daily verification at 16:45 Asia/Taipei. Allow up to 45 minutes for
  `scraper/run_daily.ps1` to finish its 16:00 scrape and push if Windows woke late
  or the scraper is still running.
- Work in `C:\Users\USER\Documents\claude\chara-radar`.
- Do not use Gemini or `scraper/.env`; use Codex web search/fetch capability.

## Inputs

Read these before editing:

1. `CODEX_HANDOFF.md`, especially section 5.
2. `scraper/RULES.md`.
3. Preflight and data lint:

```powershell
$env:PYTHONIOENCODING='utf-8'
& 'C:\Users\USER\AppData\Local\Python\pythoncore-3.14-64\python.exe' scraper\agent_preflight.py --wait-seconds 2700
& 'C:\Users\USER\AppData\Local\Python\pythoncore-3.14-64\python.exe' scraper\data_lint.py
```

Wait for the preflight process to exit before running lint or editing data. Stop
and report the reason if preflight or lint fails.

Read `data/health.json` after preflight. Report `pendingArticleCount`,
`extractionFailureCount`, `structuredSourceFailureCount`, `rssSourceFailureCount`, key count/rotations,
and per-brand `capReached` values. A `limited` run is not automatically wrong:
verify its pending/retry signals and continue the audit. Never expose key values;
the health file intentionally contains counts only.
When an RSS feed fails, the pending count covers only the feeds that were read.
Use the current-date ignored `scraper/run_metrics.json` to see which feed failed
and the exact titles/URLs in `unattemptedArticles`. Older pending articles are
listed as `unattempted_rss` in their dated scrape log. A queue from a partial
fetch covers the available feeds only.

The daily diff must use the latest public snapshot whose `last_updated` date is
strictly earlier than today's Asia/Taipei date. Never accept a same-day manual
commit as the `today_updates.json` baseline. Require `date` to equal today,
`baselineDate` to be earlier than `date`, and independently recompute the diff
from that prior-date Git snapshot before reporting the new-event count as clean.

4. Candidate list:

```powershell
$env:PYTHONIOENCODING='utf-8'
& 'C:\Users\USER\AppData\Local\Python\pythoncore-3.14-64\python.exe' scraper\agent_verify_candidates.py --format markdown
& 'C:\Users\USER\AppData\Local\Python\pythoncore-3.14-64\python.exe' scraper\agent_verify_candidates.py --media-translations --format markdown --limit 40
```

The second list contains media extractions withheld for incomplete Traditional
Chinese copy. Check dates, venues, products and scope against each source.
Approve the display only after verification, and publish only rows that pass
the usual duplicate and display checks. Leave unresolved articles eligible for
retry. After verifying the publication, use the original RSS title to record
decisions in the local processed cache. The local list is a review input and
must stay out of Git and GitHub Pages.

The candidate script is only a triage tool. It does not prove correctness and it
does not replace web verification.

Before publication, verify every user-visible field is understandable zh-TW:
`titleZh`, `locationNameZh`, `summaryZh`, and `tags`. Official Latin brand or
venue names may remain, but Japanese kana/shinjitai may appear only in internal
`title`, `locationName`, `sourceTitle`, or store `officialName`. Never "fix" the
official originals. If a reusable structured-source event needs translation,
add or correct its exact source-fingerprint mapping in `scraper/display_zh.py`
and add a smoke regression; never key the mapping by event ID alone, and do not
patch only the generated JSON.

5. Chiikawa official homepage subpage audit:

```powershell
$env:PYTHONIOENCODING='utf-8'
& 'C:\Users\USER\AppData\Local\Python\pythoncore-3.14-64\python.exe' scraper\audit_chiikawa_subpages.py --format markdown
```

Treat `needs_review` rows as official-source coverage gaps. A high-risk row
means the page appears to contain dates, venue/location signals, and collectible
or store/cafe signals, so check it before concluding the daily data is complete.
Do not add it automatically; either add a structured parser, mark it explicitly
out of scope in the auditor, or leave it as an open risk in the daily note.

6. Pokemon / Miffy official coverage audit:

```powershell
$env:PYTHONIOENCODING='utf-8'
& 'C:\Users\USER\AppData\Local\Python\pythoncore-3.14-64\python.exe' scraper\audit_official_coverage.py --format summary
```

Treat high/medium `needs_review` rows as official-source coverage gaps, not as
automatic additions. First check whether the row is a real single event/product
page, a broad schedule page, a store-entry notice, or out of scope. If it has a
clear JP/TW physical venue, date range, and goods/store/cafe signal, add or fix
a structured parser before reporting that official coverage is clean.

7. Permanent-store coverage audits:

```powershell
$env:PYTHONIOENCODING='utf-8'
& 'C:\Users\USER\AppData\Local\Python\pythoncore-3.14-64\python.exe' scraper\audit_pokemon_stores.py --format summary --fail-on-review
& 'C:\Users\USER\AppData\Local\Python\pythoncore-3.14-64\python.exe' scraper\audit_miffy_stores.py --format summary --fail-on-review
& 'C:\Users\USER\AppData\Local\Python\pythoncore-3.14-64\python.exe' scraper\audit_chiikawa_stores.py --format summary --fail-on-review
```

These compare every local `officialName` with the current official physical-shop
sources. Resolve every `missing`, `stale`, or `duplicate` result before reporting
the permanent-store list as current. Do not add online shops, generic stockists,
or temporary pop-ups to `data/stores.json`.

## Verification Loop

For each high-risk candidate:

1. Search with the suggested query, then refine with the venue, Japanese brand
   name, and original source title when needed.
2. Prefer official/authoritative pages: brand official pages, `prtimes.jp`,
   venue, department store, mall, outlet, or single-event pages.
3. Fetch the original page. If blocked by 403/503/429 or the page is JS-only,
   fetch `https://r.jina.ai/<original URL>` before deciding.
4. Extract only the main event/sale period. Never use the news publication date,
   page footer year, unrelated stamp-rally dates, or search-result snippets.
   If a secondary-media page itself clearly labels a range as `活動期間`,
   `開催期間`, `会期`, or `期間`, verify that labeled range before calling the
   record date-less or rejecting it for missing period information.
   On Dick Bruna / Kiddy Land pages, ignore `最新の記事` / `関連記事` blocks when
   reading dates; those sidebars can contain other events and will corrupt the
   period.
5. Confirm all of these:
   - Brand is one of Pokemon, Miffy, Chiikawa.
   - Location is in Japan or Taiwan.
   - It is one of the accepted four classes: popup/store event, physical-store
     new product sale, event-limited goods, or limited cafe/menu.
   - The record is not expired on the run date.
   - It is not a duplicate of an existing event with the same brand, venue, and
     event period.
     Treat a blank city on one side as still duplicate-prone when the venue text
     and complete date range clearly match.

Chiikawa official structured sources include `chiikawa-info.jp/pus.html`,
`chiikawa-info.jp/` homepage cards, `chiikawa-info.jp/p26/mck_scpus/index.html`
movie POP UP venue schedules, and `chiikawamogumogu.jp` shop pages.
Do not assume the Chiikawa official index is fully covered: use
`audit_chiikawa_subpages.py` to find any `p26/.../index.html` page not currently
represented by `events.json`, then audit whether `official_sources.py` already
parses it or add a structured parser.
Permanent or semi-permanent shop openings such as `ちいかわベビーカステラ` should
use `type=store`; an empty `endDate` is expected when the source presents an
opening date rather than a limited run.

Taiwan Pokemon Center goods need special handling. Official goods pages are
often incomplete for Taiwan, while the first public signal may be a news article
or an official social post. Do not remove a Taiwan Pokemon Center `new_product`
record only because `tw.portal-pokemon.com/goods/` has no matching page. Keep it
when the source text explicitly contains all of these:

- `台灣寶可夢中心`, `台北寶可夢中心`, or `Pokémon Center TAIPEI`;
- a concrete in-store sale/restock date;
- a concrete product line or product list;
- no conflicting official source and no out-of-scope category such as cards,
  games, LINE, Pokemon GO, online-only, or broad retail.

Such records remain high-risk if the source is secondary media, but high-risk
means "review again and record reputation", not "delete by default". Do not add
these source URLs to `scraper/rejected.json` unless the article itself is
wrong, duplicate, expired, out of scope, or contradicted.

Remove records that are expired, old-year traps, unverifiable, out of scope,
duplicate, vague roundup/new-product summaries, meet-and-greet/photo-op/live
show only, sports events, convenience/drugstore/mass-retail items, capsule toys,
food/drink shelf launches, online-only sales, resale news, or non-Japan/Taiwan
items.

## Source Reputation Feedback

`scraper/agent_verify_candidates.py` enriches each candidate with the source
reputation tier and the minimum corroboration needed. The reputation file is
`data/source_reputation.json`; it is intentionally separate from `events.json`.

After a candidate is verified, update the source memory:

```powershell
$env:PYTHONIOENCODING='utf-8'
& 'C:\Users\USER\AppData\Local\Python\pythoncore-3.14-64\python.exe' scraper\source_reputation.py record `
  --url "https://example.com/source-article" `
  --outcome confirmed `
  --brand pokemon `
  --type new_product `
  --country TW `
  --event-id po-example `
  --evidence-count 2 `
  --notes "Matched original article plus one independent social/venue signal"
```

Use `confirmed` only when the source's claim is kept or corrected and kept.
Use `rejected` when the source claim caused a wrong, duplicate, expired, or
out-of-scope record. Use `uncertain` when the record is left pending or needs
human review. `evidence-count` means independent corroborating signals found
beyond the original source, not search snippets.

Do not promote a whole domain manually. Let repeated outcomes move it: a source
can become trusted for Pokemon/TW/new_product over time while staying unproven
for other brands or event types.

When a removed record is likely to come back tomorrow because the source article
is still fresh and the problem is type/source quality rather than ordinary
expiry, add a stable URL fragment to `scraper/rejected.json` under
`url_contains`.

## Edits

- Run the official event and permanent-store audits from the clean preflight
  snapshot before editing. If a fetch still fails after the bounded retry,
  record candidate decisions in the ignored audit note and leave Git clean.
- If a post-edit gate fails, preserve your candidate decisions, evidence and
  patch in `scraper/logs/`. Verify the patch before restoring only the tracked
  paths you edited from the preflight commit. Restore them only when HEAD still
  matches that commit and you can account for every change in those paths.
- Edit only the necessary files, usually `data/events.json` and
  `scraper/rejected.json`; when verification changes source trust, also edit
  `data/source_reputation.json` via `scraper/source_reputation.py record`.
- Preserve event field names and JSON formatting.
- Do not modify the structured official-source pipeline for Chiikawa, Pokemon,
  or Miffy unless a separate task explicitly asks for it.
- Write a local daily audit note to
  `scraper/logs/agent-verify-YYYY-MM-DD.md`. This directory is gitignored, so do
  not stage the log. Include:
  - candidates reviewed;
  - sources checked;
  - dates corrected;
  - records removed and exact reasons;
  - rejected fragments added;
  - uncertainties left for human review.

## Validation

After edits:

```powershell
$env:PYTHONIOENCODING='utf-8'
Set-Location scraper
& 'C:\Users\USER\AppData\Local\Python\pythoncore-3.14-64\python.exe' smoke_test.py
& 'C:\Users\USER\AppData\Local\Python\pythoncore-3.14-64\python.exe' data_lint.py
```

Run `python -u verify_links.py` if any `sourceUrl` is changed. Poll the same
process through completion so slow links have time to return a result.

Before publishing, run the generic duplicate release gate. Any row is a blocker
that must be resolved or proven to be a legitimate parent/child pair:

```powershell
& 'C:\Users\USER\AppData\Local\Python\pythoncore-3.14-64\python.exe' scraper\audit_similar_events.py --format markdown --fail-on-review
```

When formal public data changes, regenerate `data/health.json` and
`data/last_updated.json` together after smoke and similarity checks, then run
the final lint:

```powershell
& 'C:\Users\USER\AppData\Local\Python\pythoncore-3.14-64\python.exe' scraper\write_health.py
& 'C:\Users\USER\AppData\Local\Python\pythoncore-3.14-64\python.exe' scraper\data_lint.py
```

If files changed and tests pass, commit and push:

```powershell
Set-Location 'C:\Users\USER\Documents\claude\chara-radar'
git add -- data/events.json data/health.json data/last_updated.json data/today_updates.json data/source_reputation.json scraper/rejected.json
git commit -m "agent verify events YYYY-MM-DD"
git push --porcelain --no-progress origin main
& 'C:\Users\USER\AppData\Local\Python\pythoncore-3.14-64\python.exe' scraper\verify_publish.py
```

Do not report success until `verify_publish.py` prints `publish_ok=true`. If the
remote HEAD differs from local HEAD, push again. If GitHub Pages is stale, keep
polling via `verify_publish.py`; report a publish failure only after the script
times out.

If nothing changed, leave the repo clean and summarize the checked candidates in
the automation result.
