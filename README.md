# FashionPoosh SEO Agents — فشن پوش

An autonomous multi-agent SEO system for the Persian fashion & apparel store **FashionPoosh (فشن پوش)**, built with **LangGraph + LangChain**. It covers four layers:

1. **On-page SEO pipeline** — research the SERP, write Persian SEO copy, build structured data, audit it against a strict rubric, and deploy the accepted version to WordPress / WooCommerce (or a generic webhook). A conditional loop sends critic feedback back to the writer and technical agent until the score reaches **88/100** or the revision budget (**3**) runs out.
2. **Safe off-page SEO & Digital PR** — automated white-hat link prospecting, competitor backlink gap analysis, a backlink CRM, personalized Persian outreach drafts (for manual sending only), and linkable-asset ideas. Outputs go to `data/backlink_opportunities.csv` and the weekly `reports/offpage_action_plan.md`.
3. **Syndication** — whenever the deployer publishes a blog post or category page, it also creates a canonical-safe Virgool summary post and Pinterest pins to earn referral traffic and social signals.
4. **Autonomous growth engine (Phase 4)** — zero-keyword keyword & title strategist, seasonal trend & GSC decay watcher, site-wide internal-link graph, Torob/Emalls feeds with a FastAPI feed server, GSC-driven `--auto-pilot`, and a 24/7 scheduler. See section 10.

```text
On-page graph (Phase 4):
START -> keyword_strategist -> trend_watcher -> researcher -> writer -> internal_linker -> tech_seo -> critic
                                                                                                     |
      passed (score >= 88) -> deployer -> END  |  failed & revisions left -> writer  |  exhausted -> human_review -> END

Off-page job (weekly):
scheduler.py --run-now / main.py --offpage
  -> SERP prospecting -> page inspection -> CRM upsert -> LLM outreach drafts
  -> linkable asset ideas -> data/backlink_opportunities.csv + reports/offpage_action_plan.md
```

## Agents and jobs

| Node / module | Role | Output |
| --- | --- | --- |
| `keyword_strategist` | Runs first. Without a keyword, derives the primary keyword from page attributes (brand, garment, gender, material, model code) + SERP autocomplete/related + GSC queries. Engineers a clean H1 with standardized English model code, a <60-char meta title, and a Torob/Emalls title. | `KeywordStrategy` |
| `trend_watcher` | Detects the season, pulls live Iranian fashion trends (Tavily/Serper) and GSC rising/decaying signals, updates `data/trend_memory.json`, and flags content refresh when a page loses >15% clicks/impressions. | `TrendReport` |
| `internal_linker` | Maintains `data/site_knowledge_graph.json`, `data/site_catalog.json` and `data/site_index.json` (url, title, keyword, entity_type), picks 2–4 contextual internal links (preferring orphan pages) and injects them into the draft so they deploy as `<a href="...">anchor</a>`. The deployer registers every deployed page in `site_index.json`. | `internal_links` + graph/catalog/index JSON |
| `researcher` | Reads the target page, searches the top 3 Google competitors (Tavily or Serper), parses H1–H3, word count, LSI keywords, FAQs, schema types, content gaps. | `SEOBrief` (Persian) |
| `writer` | Writes Meta Title (<60), Meta Description (<155), H1, intro, structured category/product description, sizing & fabric guide, FAQ. Fixes critic notes on revision. | `DraftContent` |
| `tech_seo` | Builds valid `Product` / `CollectionPage` / `WebPage` / `FAQPage` / `BreadcrumbList` JSON-LD, image `alt` suggestions, internal-link anchors. | `schema_json`, `image_alts`, `internal_links` |
| `critic` | Runs deterministic hard checks (meta lengths, keyword placement & density, JSON-LD validity, FAQ, links, image alt, coverage) **and** an LLM rubric audit (6 weighted criteria). Hard failures cap the score at `PASS_SCORE - 4`. | `AuditReport` (`score`, `passed`, `critique_notes`, `rubric_scores`, `rule_check`) |
| `deployer` | Runs only on a pass. Writes backup + diff report to `outputs/`, then pushes to the CMS. `DRY_RUN=true` by default. For blog posts and category pages it also triggers the syndication pack. | `DeploymentReport` + files |
| `human_review` | Terminal node when the draft still fails after `MAX_REVISIONS`. Saves the draft with warnings to `outputs/human_review/`. | JSON + Markdown |
| `offpage_agent` (`agents/offpage_agent.py`) | Weekly off-page job: prospecting, CRM update, outreach drafts, linkable assets, action-plan report. Also builds Virgool/Pinterest syndication packs. | `OffPageRunResult`, `SyndicationPack` |
| `auto_pilot` (`agents/auto_pilot.py`) | Discovers targets from GSC (positions 4–20, low CTR, decaying pages) and unoptimized WooCommerce products/categories, then runs the full pipeline hands-free (batch size `AUTO_PILOT_BATCH_SIZE`). | `data/autopilot_runs.json` |
| `gsc_client` (`tools/gsc_client.py`) | Google Search Console service-account client: period comparison, rising queries, decaying pages, opportunities. Works safely without GSC. | `GSCData` |
| `marketplace_feeds` (`tools/marketplace_feeds.py`, impl in `tools/marketplace_sync.py`) | Builds/refreshes `outputs/feeds/torob_feed.json` + `torob_products.json` and `emalls_feed.json` + `emalls_products.json` with `product_id`, `page_url`, `title` (ASCII model code), `price` (IRT Toman), `old_price`, `availability`, `image_url`, `category_name`. Remembers titles in `data/title_strategies.json`. Served at `/api/feeds/torob` and `/api/feeds/emalls`. | Feed files + `FeedSyncResult` |
| `feed_server.py` | Lightweight FastAPI server exposing `GET /feeds/torob` and `GET /feeds/emalls`. | HTTP JSON |
| `scheduler.py` | 24/7 scheduler: daily (03:00) catalog + feed refresh + unoptimized-product discovery; every 3 days (04:00) `--auto-gsc` on top 5 GSC pages; weekly (Sat 09:00) off-page job + trend/decay audit + `reports/weekly_seo_summary.md` (also `executive_seo_report.md`). | `data/scheduler_state.json` |

`GraphState` (in `state/graph_state.py`) tracks `target_url`, `keyword`, `keyword_strategy`, `trend_report`, `page_data`, `competitor_data`, `seo_brief`, `draft_content`, `schema_json`, `internal_links`, `internal_linker_notes`, `image_alts`, `audit_report`, `revision_count`, `revision_feedback`, `audit_history`, `deployment_report`, `syndication_pack`, `final_status`, `warnings`, `errors`.

## Project structure

```text
fashionpoosh-seo-agents/
├── .env.example
├── requirements.txt
├── README.md
├── main.py                       # CLI: URL (keyword optional), batch CSV, --page-json, --live, --auto-pilot, --auto-gsc, --sync-feeds, --offpage
├── scheduler.py                  # 24/7 scheduler (--run-now | --run-daily | --run-autopilot | --loop | --status)
├── feed_server.py                # FastAPI server: /feeds/torob and /feeds/emalls
├── config/
│   ├── logging.py                # Rich console output shared by all agents
│   └── settings.py               # Pydantic settings, thresholds, CMS, off-page & schedule config
├── state/
│   ├── graph_state.py            # GraphState + on-page Pydantic contracts
│   └── offpage_state.py          # Off-page, outreach, linkable asset & syndication models
├── tools/
│   ├── serp_scraper.py           # Tavily/Serper search, HTML fetch (+Firecrawl fallback), competitor parser
│   ├── cms_connector.py          # WooCommerce / WordPress REST clients + generic webhook + page fetch
│   ├── schema_validator.py       # JSON-LD syntax/required-field checks + SEO hard rules
│   ├── llm.py                    # OpenAI-compatible LLM factory + structured output + JSON fallback
│   ├── prompt_utils.py           # Prompt digests of state objects
│   ├── text_utils.py             # Persian normalization, density, Markdown/HTML helpers
│   ├── backlink_prospecting.py   # Google-operator prospecting, scoring, link-status/contact inspection
│   ├── backlink_crm.py           # Backlink CRM (CSV upsert) + weekly action-plan Markdown builder
│   ├── gsc_client.py             # Google Search Console client (rising / decaying / opportunities)
│   ├── trend_tracker.py          # Seasonal trends + persistent data/trend_memory.json
│   ├── marketplace_feeds.py      # Torob/Emalls feeds (Phase 2 API) + model-code normalizer
│   ├── marketplace_sync.py       # Torob/Emalls feed generator, title memory, unoptimized product discovery
│   └── executive_report.py       # Weekly Persian reports/executive_seo_report.md builder
├── agents/
│   ├── keyword_strategist.py     # Autonomous keyword + H1 / meta / marketplace titles
│   ├── trend_watcher.py          # Trend & content-decay node
│   ├── internal_linker.py        # Site knowledge graph + contextual internal links
│   ├── auto_pilot.py             # Hands-free target discovery + full pipeline batch
│   ├── researcher.py
│   ├── writer.py
│   ├── tech_seo.py
│   ├── critic.py
│   ├── deployer.py
│   ├── human_review.py
│   └── offpage_agent.py          # Off-page/PR agent + linkable assets + syndication pack
├── graph/
│   └── workflow.py               # StateGraph compilation + conditional loop + run_pipeline()
├── outputs/                      # Runtime: backups, diffs, feeds/ (torob_products.json, emalls_products.json)
├── data/                         # Runtime: CRM, scheduler_state.json, trend_memory.json, site_knowledge_graph.json, title_strategies.json, unoptimized_products.json, autopilot_runs.json
└── reports/                      # Runtime: offpage_action_plan.md, executive_seo_report.md + archive/
```

## Requirements

- Python 3.11+ (developed and tested on Python 3.15, Windows)
- An LLM API key for any OpenAI-compatible provider (OpenAI, OpenRouter, Gemini)
- A SERP key: **Tavily** or **Serper.dev** (Firecrawl is optional)
- Optional: WooCommerce REST keys and/or a WordPress Application Password for live deployment

## 1. Setup

```bash
cd fashionpoosh-seo-agents
python -m venv .venv
# Windows (Git Bash):
source .venv/Scripts/activate
# macOS / Linux:
# source .venv/bin/activate

pip install -r requirements.txt
cp .env.example .env
```

Then edit `.env`:

### LLM provider (OpenAI-compatible)

| Provider | `.env` values |
| --- | --- |
| OpenAI | `LLM_PROVIDER=openai`, `LLM_MODEL=gpt-4.1-mini`, `LLM_API_KEY=sk-...` |
| OpenRouter | `LLM_PROVIDER=openrouter`, `LLM_MODEL=openai/gpt-4.1-mini`, `LLM_API_KEY=sk-or-...` |
| Gemini (OpenAI-compatible) | `LLM_PROVIDER=gemini`, `LLM_MODEL=gemini-2.5-flash`, `LLM_API_KEY=AIza...` |
| Custom gateway | `LLM_PROVIDER=custom`, `LLM_BASE_URL=https://your-gateway/v1`, `LLM_MODEL=...`, `LLM_API_KEY=...` |

If `LLM_API_KEY` is empty, the system falls back to `OPENAI_API_KEY`, `OPENROUTER_API_KEY` or `GEMINI_API_KEY` based on `LLM_PROVIDER`.

### SERP & scraping

```dotenv
SEARCH_PROVIDER=auto          # auto | tavily | serper
TAVILY_API_KEY=tvly-...
SERPER_API_KEY=...            # alternative to Tavily
FIRECRAWL_API_KEY=...         # optional fallback when direct fetch fails
MAX_COMPETITORS=3
```

`auto` picks Tavily when its key is set, otherwise Serper, otherwise the researcher/off-page job stops with a clear configuration error.

### Brand

```dotenv
SITE_NAME=فشن پوش
SITE_BRAND_EN=FashionPoosh
SITE_DOMAIN=fashionpoosh.ir   # your real domain (used in -site: operators, link checks, breadcrumbs)
```

## 2. CMS integration

`CMS_BACKEND`: `none` (default) | `woocommerce` | `wordpress` | `webhook`.

### WooCommerce (products + product categories)

```dotenv
CMS_BACKEND=woocommerce
CMS_BASE_URL=https://fashionpoosh.ir
WOO_CONSUMER_KEY=ck_...
WOO_CONSUMER_SECRET=cs_...
# Optional: needed to save category meta and WordPress pages/posts
WP_USERNAME=editor
WP_APP_PASSWORD=xxxx xxxx xxxx xxxx xxxx xxxx
STORE_CURRENCY=IRR
```

Generate keys in **WooCommerce → Settings → Advanced → REST API** (read/write). Generate the WordPress Application Password in **Users → Profile → Application Passwords**. A read-only key is enough for research; a read/write key is needed for deployment.

- **Fetch:** products via `wc/v3/products` (by slug or ID), categories via `wc/v3/products/categories`, and pages/posts via `wp/v2` when WP credentials are present.
- **Update product:** `PUT wc/v3/products/{id}` → long `description` (HTML) + `meta_data` keys: `_yoast_wpseo_title`, `_yoast_wpseo_metadesc`, `rank_math_title`, `rank_math_description`, `_fashionpoosh_jsonld`, `_fashionpoosh_seo_meta`.
- **Update category:** `PUT wc/v3/products/categories/{id}` → `description`; SEO meta + JSON-LD are then sent to `POST wp/v2/product_cat/{id}` when WP credentials exist (WordPress may require registered term meta for custom keys).
- **Update page/post:** `POST wp/v2/pages/{id}` or `wp/v2/posts/{id}` → `content` + SEO meta.
- **JSON-LD on the frontend:** the product/page JSON-LD is saved in `_fashionpoosh_jsonld`. If your theme or SEO plugin does not print it, add this to the theme's `functions.php`:

```php
add_action('wp_head', function () {
    if (!is_singular()) { return; }
    $json = get_post_meta(get_the_ID(), '_fashionpoosh_jsonld', true);
    if (!empty($json)) {
        echo '<script type="application/ld+json">' . $json . '</script>';
    }
}, 20);
```

### WordPress only (posts & pages)

```dotenv
CMS_BACKEND=wordpress
CMS_BASE_URL=https://fashionpoosh.ir
WP_USERNAME=editor
WP_APP_PASSWORD=xxxx xxxx xxxx xxxx xxxx xxxx
```

### Generic webhook (write-only)

```dotenv
CMS_BACKEND=webhook
CMS_WEBHOOK_URL=https://your-app.example/hooks/seo
CMS_WEBHOOK_TOKEN=bearer-token-if-any
```

The webhook receives `POST` JSON: `{event, action, target_url, cms_entity, cms_id, payload: {keyword, meta_title, meta_description, h1, intro, content_html, json_ld, json_ld_script, image_alts, internal_links, faq, audit_score, revision_count, generated_at}}`. Because a webhook cannot read pages, the target page is scraped from `--url` (or supplied with `--page-json`).

### Safety flag

`DRY_RUN=true` is the default. The deployer still writes the local backup, diff report, schema, payload and (for blog posts/categories) a **preview** syndication pack, but no write request is sent to the CMS. Real writes happen only with `DRY_RUN=false` or the CLI flag `--live`.

## 3. Run the on-page pipeline

From the project root (with `.env` configured):

```bash
# Single page — dry run (default); keyword is OPTIONAL and auto-discovered
python main.py --url "https://fashionpoosh.ir/product-category/manto-koti/"

# With an explicit keyword
python main.py --url "https://fashionpoosh.ir/product-category/manto-koti/" --keyword "خرید مانتو کتی زنانه"

# Single product with a supplied page context (useful when CMS/scrape is unavailable)
python main.py --url "https://fashionpoosh.ir/product/manto-koti/" --page-json page.json

# Batch CSV (UTF-8, column url required; keyword optional — Persian headers «آدرس» و «کلیدواژه» are also accepted)
python main.py --csv batch.csv

# Hands-free auto-pilot: top GSC opportunities + unoptimized WooCommerce products
python main.py --auto-pilot
# GSC-only auto discovery: striking-distance, low-CTR and traffic-drop pages
python main.py --auto-gsc --limit 5
# Only refresh data/site_catalog.json and Torob/Emalls feeds
python main.py --sync-feeds

# Real CMS deployment (only after reviewing the dry-run diff report)
python main.py --url "https://fashionpoosh.ir/product/manto-koti/" --keyword "مانتو کتی زنانه" --live
```

Example `batch.csv`:

```csv
url,keyword
https://fashionpoosh.ir/product-category/manto-koti/,خرید مانتو کتی زنانه
https://fashionpoosh.ir/product/manto-koti-zeytooni/,مانتو کتی زیتونی
https://fashionpoosh.ir/product-category/shirt/,خرید شومیز زنانه
```

The console streams the debate live with Rich: research summary, draft meta lengths/word count, JSON-LD types & internal links, the critic's rubric table and numbered notes, each revision attempt, and the deployment plan. At the end it prints a summary panel and the paths of all output files.

### `page.json` (for `--page-json`)

Any subset of `PageContext` fields; only `url` is required:

```json
{
  "url": "https://fashionpoosh.ir/product/manto-koti/",
  "page_type": "product",
  "name": "مانتو کتی زنانه مدل الیزه",
  "description_html": "<p>مانتو کتی زنانه با پارچه کرپ کش...</p>",
  "price": 1850000,
  "currency": "IRR",
  "sku": "FP-MK-101",
  "categories": ["مانتو کتی"],
  "attributes": {"جنس": ["کرپ کش"], "سایز": ["38", "40", "42"]},
  "images": [
    {"src": "https://fashionpoosh.ir/wp-content/uploads/manto-koti-1.jpg", "alt": ""}
  ],
  "meta_title": "مانتو کتی زنانه",
  "meta_description": ""
}
```

## 4. Self-correction loop & QA rubric

The critic score is computed from six weighted criteria:

| Criterion | Weight |
| --- | --- |
| Keyword placement & density | 25 |
| Natural Persian quality (no stuffing / no machine tone) | 20 |
| Meta tags & click-through quality | 15 |
| JSON-LD validity & completeness | 20 |
| Content coverage vs top 3 competitors | 12 |
| FAQ, internal linking & UX | 8 |

Deterministic hard checks (in `tools/schema_validator.py`) run before the LLM critic and take precedence:

- Meta Title 1–60 chars and Meta Description 1–155 chars, both containing the exact keyword.
- Keyword in H1, in the first 100 words, and in at least one H2/H3.
- Keyword density between `MIN_KEYWORD_DENSITY` (0.3%) and `MAX_KEYWORD_DENSITY` (3.5%) on the visible body including FAQ answers.
- Body word count ≥ `COMPLETENESS_MIN_RATIO` (0.6) of the brief's `recommended_word_count`.
- At least `MIN_FAQ_ITEMS` (3) non-empty, unique FAQs with answers ≥ 20 chars.
- Valid JSON-LD with the right page-type schema (`Product` / `CollectionPage` / `WebPage`), `FAQPage` and `BreadcrumbList`.
- Every page image has an `alt` suggestion ≤ 125 chars.
- At least `MIN_INTERNAL_LINKS` (2) unique internal links, not pointing to the page itself.

If any hard check fails, the final score is capped at `PASS_SCORE - 4` (84) and `passed=false`. The conditional edge then routes back to `writer` (which feeds `critic` feedback into `writer` and `tech_seo` via `revision_feedback`) while `revision_count < MAX_REVISIONS`. `revision_count` equals the number of revisions actually performed: 1 initial attempt + up to 3 revisions (4 audits). After the last failed attempt the run ends in `human_review`.

Adjust thresholds in `.env`: `PASS_SCORE`, `MAX_REVISIONS`, `META_TITLE_MAX_CHARS`, `META_DESCRIPTION_MAX_CHARS`, `MIN_KEYWORD_DENSITY`, `MAX_KEYWORD_DENSITY`, `MIN_FAQ_ITEMS`, `MIN_INTERNAL_LINKS`, `COMPLETENESS_MIN_RATIO`, `MAX_IMAGE_ALT_CHARS`.

## 5. Outputs (on-page pipeline)

Each accepted run creates `outputs/<YYYYMMDD-HHMMSS>_<keyword-slug>/` containing:

| File | Content |
| --- | --- |
| `backup_before.json` | Full `PageContext` before changes, audit report, audit history, competitor URLs |
| `draft_content.json` | Final accepted draft (meta, H1, sections, FAQ) |
| `schema.jsonld` | Final JSON-LD graph / script-independent JSON |
| `content.html` | Final HTML body (description + sizing/fabric guide + FAQ section) |
| `seo_update_payload.json` | Exact normalized payload prepared for the CMS |
| `diff_report.md` | Persian before/after diff: meta tags, content, schema, image alts, internal links, audit summary, planned CMS requests, warnings |
| `deployment_report.json` | Status (`dry_run` / `deployed` / `failed` / `skipped` / `blocked`), planned requests, CMS response summary, `syndication_pack_path` when generated |
| `syndication_pack.json` + `syndication_pack.md` | Created for blog posts and category pages only — Virgool summary + Pinterest pins (see section 7) |

Rejected runs that exhaust revisions are saved to `outputs/human_review/<timestamp>_<keyword-slug>.json` and `.md` with remaining critique notes and the full draft.

`final_status` values: `dry_run`, `deployed`, `failed`, `skipped`, `human_review`, `blocked`.

## 6. Off-Page SEO, Digital PR & Backlink CRM

The off-page job is white-hat only: it **reads** public search results and public pages, and writes draft messages for a human to send. It never sends email, submits forms, posts comments, buys links, or joins link exchanges.

### 6.1 Prospecting (`tools/backlink_prospecting.py`)

Each run executes Google operator queries through the configured SERP provider (Tavily/Serper) and merges results by domain:

| Prospect type | Operator queries (examples, with `-site:fashionpoosh.ir`) | What it finds |
| --- | --- | --- |
| Unlinked brand mentions | `"فشن پوش" OR "FashionPoosh" -site:fashionpoosh.ir` | Blogs, forums and magazines that mention the brand. The page is inspected to check whether it already links to FashionPoosh. |
| Guest post / fashion PR | `"ارسال رپورتاژ" OR "همکاری با نویسندگان" (پوشاک OR مد OR لباس) -site:fashionpoosh.ir` and `"مجله مد و پوشاک" OR "مجله مد" ("ارسال رپورتاژ" OR "همکاری با ما") -site:fashionpoosh.ir` | Iranian fashion, lifestyle and women's magazines that accept articles or PR collaboration. |
| Competitor backlink footprint | `"<competitor domain or brand>" -site:<competitor>` | Pages that mention competitors: roundups, directories, startup lists. Competitor domains come from `OFFPAGE_COMPETITOR_DOMAINS` (with optional `OFFPAGE_COMPETITOR_BRANDS`) or are auto-detected from the top results of `OFFPAGE_SEED_KEYWORDS` plus the optional focus keyword. |
| Directories / roundups | `("فهرست فروشگاه‌های اینترنتی پوشاک" OR "دایرکتوری فروشگاه‌های پوشاک" OR "معرفی فروشگاه اینترنتی پوشاک") -site:fashionpoosh.ir` | Store directories and "best shops" lists. |

Filtering and scoring:

- Social networks, marketplaces and search engines are excluded (`EXCLUDED_DOMAINS`), as are own domain, cart/login URLs and file URLs. One result per domain is kept (first/highest-value task wins).
- Every candidate is scored 0–100: base by type (mention 55, guest/PR 50, competitor footprint 42, directory 38), + fashion relevance, + guest-post keywords, + directory/roundup keywords, + confirmed unlinked mention, + public contact found, + `.ir` domain. Priority: ≥68 high, ≥45 medium, else low. Pages that already link to FashionPoosh are marked `already_linked` with low priority and get no draft.
- If `OFFPAGE_LOOKUP_ENABLED=true`, up to `OFFPAGE_MAX_LOOKUPS` pages are fetched politely (with `OFFPAGE_LOOKUP_DELAY_SECONDS` delay) to detect: (a) whether the page already links to `SITE_DOMAIN`, (b) a public contact/about/advertise page, (c) a public email from `mailto:` links or page text. Only public pages are read.

### 6.2 Off-page agent (`agents/offpage_agent.py`)

1. **Outreach drafts** — for every active prospect (status `new`/`drafted`, no message yet), ordered by priority and capped at `OFFPAGE_MAX_DRAFTS`, the LLM writes a short, polite, personalized Persian message. Types have distinct angles: unlinked mention (request a link addition + opt-out), guest post (two content ideas, editorial guidelines, sponsored labeling for paid content), competitor footprint (suggest adding FashionPoosh to a roundup), directory (registration request). If the LLM is unavailable or omits a prospect, a deterministic standard Persian template is used and a warning is logged. The prompts forbid buying links or link exchanges.
2. **Linkable assets** — the LLM proposes 5–7 shareable asset ideas (e.g. «راهنمای جامع انتخاب سایز و فرم بدن در پوشاک زنانه», «اینفوگرافیک ترندهای رنگ سال در ایران»), each with format, target keyword, summary, why it is linkable, outreach angle, needed data and priority. A curated 6-idea fallback list is used if the LLM fails. Capped at `OFFPAGE_MAX_ASSETS`.
3. **CRM update** — prospects are upserted into the CSV; human-owned fields (status, notes, already-written messages) are preserved.
4. **Weekly report** — `reports/offpage_action_plan.md` is rewritten, and a dated copy is archived in `reports/archive/`.

### 6.3 Backlink CRM — `data/backlink_opportunities.csv`

UTF-8 with BOM so Excel shows Persian correctly. Columns:

| Column | Meaning |
| --- | --- |
| `id`, `discovered_at`, `last_seen_at` | Stable prospect id (hash of URL) and timestamps |
| `prospect_type`, `prospect_type_label` | `unlinked_mention` / `guest_post` / `competitor_footprint` / `directory` and its Persian label |
| `status`, `status_label` | `new` → `drafted` → `contacted` → `won` / `rejected`; `already_linked` for pages that already link to you. Labels are regenerated on save. |
| `priority`, `priority_score` | `high` / `medium` / `low` and 0–100 score |
| `domain`, `url`, `title`, `snippet`, `domain_category`, `source_query` | Where the prospect came from |
| `contact_url`, `contact_email` | Public contact page / email found during inspection (may be empty) |
| `links_to_us` | `true`, `false` or `unknown` |
| `outreach_channel` | `email` / `contact_page` / `manual` |
| `outreach_subject`, `outreach_message` | Ready-to-send Persian draft (manual sending only) |
| `notes` | Your own follow-up notes (never overwritten) |

**Human-owned fields:** `status`, `notes`, `outreach_subject`, `outreach_message`, `outreach_channel` and `discovered_at` are preserved across runs. Automation only fills empty drafts for `new`/`drafted` rows and updates discovery facts (contact info, link status, priority, last seen). To request a fresh draft for a row, clear its `outreach_message` and run the job again.

### 6.4 Weekly action plan — `reports/offpage_action_plan.md`

Review it once a week (for example every Saturday morning). It contains:

1. **Summary** — total prospects, new this run, high priority, drafts ready, contacted, won, already linked.
2. **Urgent actions** — high-priority prospects with full ready-to-copy outreach messages, target page, domain category, contact page, public email, link status and suggested channel.
3. **Other ready drafts** — medium/low prospects that already have a message.
4. **Remaining prospects** — table of rows without a draft, already linked, or already contacted/won/rejected.
5. **Linkable asset ideas** — titles, formats, keywords, summaries, why they attract links, outreach angle, needed data.
6. **How to execute in a few minutes** — copy the message → send manually from the brand's official email or contact page → set `status` to `contacted` and add the follow-up date in `notes` → set `won` or `rejected` later.
7. **White-hat rules** — never buy dofollow links; no bulk link exchanges, PBNs or comment spam; paid PR must be labeled and `sponsored`/`nofollow`; personalize messages and respect opt-outs.
8. **Queries used & warnings** — the exact Google operators executed in this run, plus any fetch/LLM warnings.

**Weekly review checklist:**

1. Open `reports/offpage_action_plan.md` and read the summary + section 2.
2. For each draft in sections 2–3, send it manually (email or contact page). Never send bulk identical messages.
3. Update its row in `data/backlink_opportunities.csv`: `status=contacted`, add date to `notes`.
4. Follow up on older `contacted` rows from the previous week; when a link goes live set `status=won` and write the live URL in `notes`. If declined, set `rejected`.
5. Check section 5: pick one linkable asset idea to produce and publish on the FashionPoosh blog so outreach has something to offer.
6. Run the job again next week (`python scheduler.py --run-now` or `python main.py --offpage`) to discover new prospects and refresh the report.

### 6.5 Running the off-page job

```bash
# One-off run from the main CLI (optional focus keyword for linkable asset ideas)
python main.py --offpage
python main.py --offpage --keyword "مانتو کتی زنانه"

# Scheduler
python scheduler.py --status      # next run time, last attempt, last report
python scheduler.py --run-now     # run the weekly job once and exit
python scheduler.py --loop        # keep running; trigger on the configured weekday/time
```

Schedule settings (`.env`):

```dotenv
OFFPAGE_SCHEDULE_WEEKDAY=sat      # sat|sun|mon|tue|wed|thu|fri (local time)
OFFPAGE_SCHEDULE_TIME=09:00
SCHEDULER_POLL_SECONDS=300
```

`--loop` checks the schedule every poll interval and stores its state in `data/scheduler_state.json` (so a job does not run twice on the same day, and a failed run is not retried every poll interval). For production you can instead let the operating system call it weekly:

```bash
# Linux/macOS cron — every Saturday 09:00
0 9 * * 6 cd /path/to/fashionpoosh-seo-agents && .venv/bin/python scheduler.py --run-now

# Windows Task Scheduler (run from cmd/PowerShell)
schtasks /Create /SC WEEKLY /D SAT /ST 09:00 /TN "FashionPoosh Offpage" ^
  /TR "C:\path\to\fashionpoosh-seo-agents\.venv\Scripts\python.exe C:\path\to\fashionpoosh-seo-agents\scheduler.py --run-now"
```

Off-page settings (`.env`):

| Variable | Default | Purpose |
| --- | --- | --- |
| `OFFPAGE_RESULTS_PER_QUERY` | 8 | SERP results per operator query |
| `OFFPAGE_MAX_PROSPECTS` | 20 | Cap on prospects discovered per run |
| `OFFPAGE_LOOKUP_ENABLED` | true | Inspect pages for link status, contact page, public email |
| `OFFPAGE_MAX_LOOKUPS` | 10 | Maximum page fetches per run |
| `OFFPAGE_LOOKUP_DELAY_SECONDS` | 0.5 | Delay between page fetches |
| `OFFPAGE_SEED_KEYWORDS` | `خرید لباس زنانه,خرید مانتو کتی زنانه` | Used to auto-detect competitor domains |
| `OFFPAGE_COMPETITOR_DOMAINS` | empty | Optional competitor domains (comma separated) |
| `OFFPAGE_COMPETITOR_BRANDS` | empty | Optional competitor brand names aligned by index |
| `OFFPAGE_MAX_COMPETITOR_DOMAINS` | 2 | Max competitor domains for footprint queries |
| `OFFPAGE_MAX_DRAFTS` | 15 | Max LLM outreach drafts per run |
| `OFFPAGE_MAX_ASSETS` | 6 | Max linkable asset ideas per run |
| `OFFPAGE_PINTEREST_PINS` | 4 | Max Pinterest pins per syndication pack |
| `DATA_DIR`, `REPORTS_DIR` | `data`, `reports` | CRM and report locations |

## 7. Syndication pack (Virgool + Pinterest)

**When it runs:** automatically inside `deployer.py` whenever a deployment reaches `dry_run` or `deployed` for a page that is a **blog post** (`cms_entity == "post"`) or a **category page** (`page_type == "category"`). Product pages and other pages get no pack. In live mode the pack is generated right after a successful publish (`mode="published"`); in DRY_RUN it is a preview (`mode="dry_run_preview"`). A syndication failure is logged as a warning and never fails the deployment.

**Files:** `syndication_pack.json` + `syndication_pack.md` in the same `outputs/<run>/` folder as the deployment report; `deployment_report.json` gets `syndication_pack_path`. The pack is also stored in `GraphState["syndication_pack"]`.

**Canonical-safe Virgool post:**

- A rewritten summary (250–400 words), not a copy of the full article — avoids duplicate content competing with the original page.
- A different, engaging title (≤ 80 chars), excerpt (≤ 200 chars), 3–6 Persian tags.
- The canonical URL is enforced in code: if the LLM did not include it, the agent appends a "منبع و نسخهٔ کامل" line with the link; the `canonical_note` tells you to keep the link and not republish the full text.
- Publishing on Virgool is manual.

**Pinterest pins:**

- 3–5 varied pins (capped by `OFFPAGE_PINTEREST_PINS`): title ≤ 100 chars, description ≤ 500 chars with a CTA and at most a few Persian hashtags, `alt_text` ≤ 125 chars, suggested board.
- `destination_url` is always the canonical page URL. `image_url` is restricted to images on that page; if the model proposes an unknown URL it is replaced by a real page image, and if the page has no image it stays empty.
- Structured like this in Markdown:

```text
## بخش ویرگول + متن آمادهٔ کپی (Markdown)
## پین‌های پینترست (عنوان، توضیحات، تصویر، لینک مقصد، alt، بورد)
## نکات ایمنی و سئو
```

If the LLM is unavailable, a deterministic fallback pack is generated (summary from the intro/headings, 3 pins from the draft title/description and real page images).

## 8. Architecture notes

- **LLM abstraction:** `tools/llm.py` uses `ChatOpenAI` with `base_url` for OpenAI-compatible providers. `invoke_structured` first requests the Pydantic schema natively (`with_structured_output`) and falls back to a JSON-only completion + Pydantic validation for providers without structured output. Auth errors are surfaced as configuration errors.
- **Deterministic assembly:** the LLM supplies semantic fields for schemas; URLs, breadcrumb positions, prices, FAQ graph wiring and JSON serialization are done in code (`agents/tech_seo.py`) and re-checked by `tools/schema_validator.py`. The same principle applies to syndication (canonical link, pin destination, image allow-list, length limits) and the CRM (ids, statuses, preservation of human edits).
- **Persian handling:** `tools/text_utils.py` normalizes Arabic/Persian letter variants (ي→ی, ك→ک), removes diacritics, treats ZWNJ as a word boundary for keyword matching, computes density on normalized tokens, and produces LSI n-grams with a Persian stopword list. Markdown output and reports use Persian digits.
- **Graceful degradation:** if the CMS cannot serve the target page, the researcher scrapes `--url`; if scraping fails, it continues with URL + keyword. Competitor fetch failures are recorded per competitor. For the off-page job, LLM failures fall back to standard Persian templates and curated asset ideas; missing SERP keys raise a clear `SearchConfigError`.
- **Safety:** the deployer verifies `audit_report.passed` and `score >= PASS_SCORE` itself before any write. Client refuses to deploy without it. Dry run is the default. The off-page job only reads public data and saves drafts; it never sends messages or buys links.

## 9. Troubleshooting

- **«کلید LLM تنظیم نشده است»** → set `LLM_API_KEY` (or provider-specific key) in `.env`. In `--offpage` mode the job still runs with standard templates, but outreach personalization and fresh asset ideas need the LLM.
- **401 / authentication from LLM** → wrong key or wrong `LLM_BASE_URL` for the selected provider.
- **SearchConfigError** → set `TAVILY_API_KEY` or `SERPER_API_KEY`; check `SEARCH_PROVIDER`.
- **Off-page report has zero new prospects** → check the "Queries used & warnings" section; broad queries may return few Persian results, so pin `OFFPAGE_COMPETITOR_DOMAINS` / `OFFPAGE_COMPETITOR_BRANDS` and try a different `--keyword` focus.
- **No contact email in the CRM** → many Persian sites hide emails behind forms; use the `contact_url` and the `contact_page` channel. The lookup is capped by `OFFPAGE_MAX_LOOKUPS`; raise it if needed.
- **CMS answers 401/403** → Woo keys need read/write permissions; WordPress requires an Application Password, not the login password.
- **Category meta not saved** → WordPress only stores meta keys registered with `register_term_meta`; the description update still succeeds. Use the webhook backend or register the meta keys if you need category meta.
- **`scheduler.py --run-now` fails with SearchConfigError** → the same SERP key is needed for the off-page job; fix `.env` and run again (the failed attempt is recorded in `data/scheduler_state.json`).
- **Windows console shows garbled Persian** → run in Windows Terminal or Git Bash; the CLI and scheduler force UTF-8 at startup.
- **Image ALT or internal link targets look generic/hallucinated** → review `diff_report.md`; every proposed link is listed there with its rationale before deployment.

## 10. Phase 4 — Autonomous growth engine

### 10.1 Zero-keyword strategist & multi-channel titles (`agents/keyword_strategist.py`)

`--keyword` is optional everywhere (single URL, CSV, auto-pilot). When it is missing, the strategist loads the page (CMS or scraped) and combines:

- page attributes: garment type, gender, material, brand, model code;
- live Google suggestions (`serper /autocomplete` and related searches; Tavily-derived candidates when only Tavily is configured);
- GSC historical queries for the page;
- seasonal/rising trend terms.

It produces `KeywordStrategy` with `primary_keyword`, 3–5 `secondary_keywords`, LSI keywords, and three titles:

1. `optimized_h1` — clean Persian H1; model codes are standardized to ASCII letters/digits (e.g. `S۴۱۴۵۲Z۸` → `S41452Z8`) so buyers searching model codes find the product.
2. `meta_title` — high-CTR Google title ≤ 60 characters, always containing the primary keyword.
3. `marketplace_title` — Torob/Emalls title with the pattern «نوع پوشاک + جنسیت + برند + مدل + جنس/ویژگی کلیدی» (≤ `MARKETPLACE_TITLE_MAX_CHARS`, default 120).

Hard limits and model-code normalization are enforced in code, so the pipeline still works deterministically when the LLM or search keys are missing. `ENABLE_TITLE_OPTIMIZATION=false` disables LLM title engineering while keeping the keyword strategy.

The strategist runs first in the graph: `keyword_strategist → trend_watcher → researcher → writer → internal_linker → tech_seo → critic → (deployer | writer | human_review)`.

### 10.2 Seasonal trend & decay intelligence (`agents/trend_watcher.py`, `tools/trend_tracker.py`)

Before research/writing, the watcher:

- detects the Iranian apparel season (spring/summer vs autumn/winter) and pulls live trend terms via Tavily/Serper (`ترند پوشاک ...` queries), merged with curated rising style terms (بگ، مام استایل، لینن، دورس سه نخ، تدی، ...);
- reads GSC: **rising queries** (more impressions/clicks in the last 28 days vs the previous 28 days) are passed to the researcher/writer for copy and FAQs;
- detects **decaying pages** (> `GSC_DECAY_THRESHOLD_PERCENT` = 15% drop in clicks or impressions) and flags content refresh; decaying pages are also queued in `data/trend_memory.json` (`content_refresh_queue`) and targeted first by auto-pilot;
- updates the persistent lifecycle database `data/trend_memory.json` (keywords, statuses, page URLs, snapshots).

Without GSC/SERP keys the watcher still runs with curated seasonal terms and logs an informational note (GSC is optional).

### 10.3 Google Search Console (`tools/gsc_client.py`)

1. Enable the Search Console API in Google Cloud and create a service account.
2. Add the service-account email as a **restricted/full user** of the property in Search Console.
3. Save the JSON key in the project and set:

```dotenv
GSC_CREDENTIALS_PATH=credentials/gsc-service-account.json
GSC_SITE_URL=https://fashionpoosh.ir/
# or: GSC_SITE_URL=sc-domain:fashionpoosh.ir
GSC_LOOKBACK_DAYS=28
GSC_DECAY_THRESHOLD_PERCENT=15
GSC_MIN_IMPRESSIONS=30
```

`fetch_gsc_data()` compares the last `GSC_LOOKBACK_DAYS` window with the previous window (accounting for Google's ~2-day data delay) and classifies rows as rising, decaying, opportunity (position 4–20 with enough impressions) or low CTR (CTR below half the expected CTR for the position). If GSC is not configured or the API fails, it returns an empty `GSCData` with a clear message; the pipeline continues normally.

### 10.4 Auto-pilot (`--auto-pilot`, `agents/auto_pilot.py`)

```bash
python main.py --auto-pilot          # dry run (default)
python main.py --auto-pilot --live   # real CMS writes
```

Targets = GSC opportunities (positions 4–20 with high impressions), low-CTR pages, decaying pages (priority) **plus** published WooCommerce products/categories that lack SEO meta (`_fashionpoosh_seo_meta` or both Yoast/Rank Math title + description). Targets are deduped by URL and capped to `AUTO_PILOT_BATCH_SIZE` (default 5). For each target the full pipeline runs with no manual keyword (GSC target's top query is passed as a hint). Results and errors are stored in `data/autopilot_runs.json`. When neither GSC nor WooCommerce is configured it logs clear warnings and exits without error.

### 10.5 Internal linking graph (`agents/internal_linker.py`)

- `data/site_knowledge_graph.json` indexes categories, products, posts and pages from WooCommerce/WordPress (refreshed from CMS when older than 24h, or created from the current page + related links when no CMS is configured).
- Every generated draft gets 2–4 natural Markdown internal links in a short «پیشنهاد مطالعه از فشن پوش» paragraph (blog guides → categories, categories → products, products → related products/categories). Selection prefers **orphan pages** (no inbound link) so orphan pages get linked automatically; injected edges are recorded in the graph. Expandable link limits are also enriched by `tech_seo` suggestions; duplicates are removed.

The graph only links pages that exist in the graph or in the page's real `related_links`, so it never invents URLs.

### 10.6 Torob & Emalls feeds + feed server (`tools/marketplace_sync.py`, `feed_server.py`)

On every successful product deploy/dry-run (when `CMS_BACKEND=woocommerce`) and every 24h in the scheduler, the system regenerates:

- `outputs/feeds/torob_products.json`
- `outputs/feeds/emalls_products.json`

Each product uses the `marketplace_title` from WooCommerce meta `_fashionpoosh_torob_title` (written by the deployer via `meta_data`), falling back to the local title memory `data/title_strategies.json`, then to a deterministic attribute-rich title. Prices are real WooCommerce prices converted to **IRT** (Toman: IRR ÷ 10), with real stock status (`instock` / `outofstock` / `preorder`), image and additional image URLs, permalink, SKU, brand and category. Files are written atomically; if WooCommerce is unavailable the old feeds are kept and a warning is logged.

Serve the feeds:

```bash
python feed_server.py --host 127.0.0.1 --port 8080
# GET /feeds/torob | GET /feeds/emalls | GET /health
```

If a feed file is missing, the server tries to build it from WooCommerce once and returns HTTP 503 when that is not possible.

### 10.7 24/7 scheduler (`scheduler.py`)

```bash
python scheduler.py --status          # all schedules, next runs, last results, reports
python scheduler.py --run-daily       # now: feeds refresh + unoptimized product discovery
python scheduler.py --run-autopilot   # now: one auto-pilot batch
python scheduler.py --run-now         # now: weekly off-page + trend/decay audit + executive report
python scheduler.py --loop            # keep running; each job triggers when due
```

Cadence (local time from `.env`):

| Job | When | What |
| --- | --- | --- |
| Daily | every 24h at `DAILY_SCHEDULE_TIME` (02:00) | Refresh Torob/Emalls feeds; discover unoptimized WooCommerce products into `data/unoptimized_products.json` |
| Auto-pilot | every `AUTOPILOT_INTERVAL_DAYS` (3) days at `AUTOPILOT_SCHEDULE_TIME` (04:00) | Top `AUTO_PILOT_BATCH_SIZE` GSC opportunities + unoptimized products; pauses `AUTO_PILOT_DELAY_SECONDS` between targets |
| Weekly | `OFFPAGE_SCHEDULE_WEEKDAY` (sat) at `OFFPAGE_SCHEDULE_TIME` (09:00) | Off-page/PR prospecting + trend & content-decay audit; writes `reports/executive_seo_report.md` (+ archive copy) |

The executive report (Persian) summarises season/trend terms, GSC rising queries, decaying pages with recommended refresh actions, off-page results, feed status, unoptimized queue, scheduler history and next-week actions. State is stored in `data/scheduler_state.json`. For production you can still call the individual `--run-*` commands from Windows Task Scheduler or cron instead of `--loop`.

### 10.8 New environment variables (`.env.example`)

| Variable | Default | Purpose |
| --- | --- | --- |
| `GSC_CREDENTIALS_PATH` | empty | Service-account JSON path (relative to project root or absolute) |
| `GSC_SITE_URL` | empty | Search Console property URL |
| `GSC_LOOKBACK_DAYS` | 28 | Comparison window in days |
| `GSC_DECAY_THRESHOLD_PERCENT` | 15 | Decay threshold (% drop in clicks/impressions) |
| `GSC_MIN_IMPRESSIONS` | 30 | Minimum impressions to classify a row |
| `AUTO_PILOT_BATCH_SIZE` | 5 | Max targets per auto-pilot run |
| `AUTO_PILOT_DELAY_SECONDS` | 5 | Pause between auto-pilot targets (rate limiting) |
| `ENABLE_TITLE_OPTIMIZATION` | true | Multi-channel title engineering on/off |
| `MARKETPLACE_TITLE_MAX_CHARS` | 120 | Max Torob/Emalls title length |
| `DAILY_SCHEDULE_TIME` | 02:00 | Daily feed/discovery slot |
| `AUTOPILOT_INTERVAL_DAYS` | 3 | Auto-pilot cadence in days |
| `AUTOPILOT_SCHEDULE_TIME` | 04:00 | Auto-pilot slot time |

`requirements.txt` adds `google-api-python-client`, `google-auth`, `fastapi` and `uvicorn`. The WooCommerce query-string authentication (`consumer_key` / `consumer_secret` in params), the JSON leading-noise stripper in `tools/cms_connector.py`, and the sliding-window Persian keyword matcher in `tools/text_utils.py` are preserved.

## Notes

- All LLM prompts are written in Persian and instruct natural Persian phrasing, correct half-spaces (نیم‌فاصله), and avoiding keyword stuffing, machine-translation tone, link buying and spam.
- AI output is never error-free: review `diff_report.md` before using `--live`, review `reports/offpage_action_plan.md` weekly and send outreach manually, and review `syndication_pack.md` before publishing on Virgool or Pinterest. `DRY_RUN=true` remains the safe default.
