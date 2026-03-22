# Bike Value Scraper

## Overview
Scrapes buycycle.com for used bikes, scores them by value, and displays top deals. Works with any bike type — the search URL determines what gets scraped. Uses incremental scraping with parallel page loading — first run fetches all listings (~5 minutes), subsequent runs only fetch new listings (~30 seconds).

## Tech Stack
Python 3.9+, Playwright (browser automation), Rich (terminal output).

## Key Commands
```bash
pip3 install -r requirements.txt    # Install deps
playwright install chromium          # Install browser
python3 run.py                       # Run with defaults (top 5)
python3 run.py --url "..."           # Custom buycycle.com search URL
python3 run.py --top 10              # Show top 10 deals
python3 run.py --rescrape-missing    # Re-scrape detail pages for bikes with missing data
python3 run.py --rescrape-all        # Re-scrape ALL detail pages to backfill new fields
python3 run.py --height 180          # Filter by rider height (cm)
python3 run.py --top 5 --review      # Deep review cards for top 5
```

## Architecture
- `scraper.py` — Incremental two-phase Playwright scraper with **parallel page loading**:
  1. **Listing phase (parallel)**: Loads page 1 to get total result count, then spawns `listing_workers` (default 5) parallel threads, each with its own Playwright browser instance, to scrape all pages simultaneously via direct URL navigation (`base_url/page/N`). No sequential clicking — each worker navigates directly to its assigned page URLs. All workers block unnecessary resources (images, fonts, CSS, analytics) for faster page loads.
  2. **Detail phase (parallel)**: Visits only **new** bikes' detail pages with `workers` (default 5) parallel threads to extract condition, frame material, wheel type/model, brake type, seller location, page title, seller description, recommended height, EUR price, wheels-included status, photo count, seller last active, seller fit opinion, replaced components, buyer protection price, and full component details via `scrape_detail()`. Uses a **fresh browser context per page** to avoid Cloudflare blocking. Blocks unnecessary resources. Saves catalog every 10 bikes for crash safety.
  - **Persistent catalog**: `data/bikes.json` — dict keyed by URL with `first_seen` and `last_seen` dates. Prices are updated on each run even for known bikes.
  - **No budget filter in code** — the URL pre-filters handle price range. All scraped bikes are stored and scored.
  - **Locale detection**: `detect_locale(url)` extracts the country code from the buycycle.com URL (e.g. `/en-pl/` → `pl-PL` locale, `zł` currency; `/en-de/` → `de-DE`, `€`). Used for browser context locale and display currency.
- `analyzer.py` — **Geometric scoring** across three non-overlapping axes (no hard filters — URL handles all filtering):
     - **Quality** (exponent 0.40): groupset tier 50% + frame material 30% + wheels 20%. No brand weight — brand value is embedded in MSRP.
     - **Deal** (exponent 0.35): MSRP discount %, normalized from 15% (score 0) to 60% (score 1). Uses soft confidence decay for MSRP sanity (full trust ≤2.5× price, linear decay to zero at 4×). Falls back to neutral 0.5 when MSRP is missing/untrusted. Bikes priced at or above MSRP get deal=0.0 (penalized, not neutral).
     - **Freshness** (exponent 0.25): condition label 75% + year freshness 25%. Handles both English and Polish condition labels (`Fabrycznie nowy`, `Nowy` → 1.0).
     - Final score = `quality^0.40 × deal^0.35 × freshness^0.25 × 100 × location_factor × listing_trust` (floors: q≥0.10, d≥0.10, f≥0.15).
     - **Listing trust multiplier** (0.90–1.08): Weighted average of photo count, seller reviews, receipt availability, description length, and seller last-active recency. Uses data-driven threshold tables via `_threshold_score()`. Missing fields are excluded from the average; falls back to 0.97 if no signals. Computed for display only — not multiplied into the value score.
     - **Market price check**: `check_market_price()` matches bike brand+model against `data/market_prices.json` (manually curated new prices in EUR). Flags as bad deal if used price > 85% of new price. Display-only — does not affect score.
     - **Mixed groupset detection**: `detect_mixed_groupset()` checks rear/front derailleur, crankset, and brakes from components for mixed brands (SRAM + Shimano) or mixed tiers (Ultegra + 105). Display-only flag — no score penalty.
  - **Groupset matching** detects electronic markers (Di2, AXS, eTap, EPS) independently from base name, so "Shimano GRX 820 Di2" or "SRAM Force AXS XPLR" correctly score as electronic. Uses `GROUPSET_BASE_MAP` with (mechanical, electronic) score pairs.
  - **Frameset detection**: `is_frameset()` checks model name and URL for keywords (frameset, telaio, kit cadre, etc.). Framesets are excluded from `analyze()` results since their component metadata is inherited from complete bike listings and produces inflated scores.
  - **Incomplete bike detection**: `is_incomplete_bike()` checks `wheels_included` field, scans seller description + page title for multilingual "without wheels" / "frame only" patterns, and detects ≥2 components with value "No" (frameset signal). Incomplete bikes are excluded from rankings alongside framesets.
  - **Height filtering**: `parse_height_range()` parses `recommended_height` like "163-178cm" into a tuple. `analyze()` accepts `height` param to exclude bikes outside the rider's range.
  - **Bike type classification**: `classify_bike_type()` classifies bikes as gravel/cx/endurance/aero/race/road/unknown based on model name patterns and category data.
- `deep_review.py` — Deep review mode for shortlisted bikes:
  - **Description pattern matcher**: Extracts structured signals (mileage, crash, scratches, upgrades, selling reason, service, warranty) from `seller_description` + `page_title` using multilingual regex (PL/EN/DE/IT/FR).
  - **Rich card output**: Renders detailed Rich Panels showing all bike data — scores, specs, components, seller info, description insights, and truncated raw description (300 chars). Includes:
    - **Listing quality** section: photo count, seller last active, seller fit opinion.
    - **Total cost** line: bike price + buyer protection fee in EUR.
    - **Replaced components** list with components flagged as replaced by seller.
    - **Mixed groupset warning** when drivetrain has mixed brands or tiers.
    - **Market price warning**: red "BAD DEAL" if used price > 85% of known new price, or dim reference line otherwise.
  - Called via `deep_review(bikes, console, currency)` from `run.py`.
- `data/market_prices.json` — Manually curated dict of `{model_pattern: new_price_eur}` for market price validation. Patterns are matched as substrings against `brand model` text.
- `run.py` — CLI entry point with argparse and Rich table output. Supports `--url`, `--rescrape-missing`, `--rescrape-all`, `--height N`, `--review` flags. `--review` shows detailed review cards for top N bikes instead of the summary table. Shows wheel model names, height ranges, page titles, and seller description warnings `[!]` for flagged bikes.

## Important Constraints
- buycycle.com is behind Cloudflare — **never use direct HTTP requests** (requests, httpx, etc.). Always use Playwright with headless Chromium. The `api.buycycle.com` JSON API exists but requires browser session cookies — cannot be called from raw HTTP.
- **Parallel scraping pattern**: Always use parallel workers with separate Playwright instances for both listing and detail phases. Each worker gets its own browser to avoid Cloudflare session flagging. For listings, navigate directly to `base_url/page/N` URLs — never use sequential client-side pagination clicking.
- **Resource blocking**: Always block images, fonts, CSS, and analytics (`context.route()` with abort) on all browser contexts to speed up page loads. This is critical for performance.
- **Cloudflare session management**: Each browser context must be **fresh** — reusing a burned session causes all `goto()` calls to hit Cloudflare challenges ("Just a moment...").
- `parse_card_text()` in `scraper.py` is fragile — it depends on the exact HTML structure of bike listing cards. Test carefully after any changes.
- `scrape_detail()` extracts condition and location using both English and Polish regex patterns (e.g. `Stan:` / `Condition:`, `Materiał ramy:` / `Frame material:`). Polish condition labels are mapped to English equivalents. If buycycle changes their detail page layout, these will silently return `None`.
- **Locale**: Auto-detected from the search URL. Price regex accepts `€`, `$`, and `zł`. MSRP is labeled "SCD" (not "MSRP") in the Polish locale.
- **URL filters**: The `--url` parameter (or default `BASE_URL`) pre-filters for the desired bike types, sizes, price range, etc. All filtering is done via URL — no duplicate filters in code. buycycle supports URL-based pagination via `/page/N` suffix.
- **Electronic shifting detection**: `scrape_detail()` checks rear derailleur and shifting type field (`Rodzaj zmiany biegów: Elektroniczne`) for electronic markers (AXS, Di2, EPS). If detected, `_apply_electronic_to_groupset()` appends the marker to the groupset string so the analyzer scores it correctly. This catches bikes where the header groupset says "SRAM Apex" but the components reveal "SRAM Apex AXS".
- **Detail scraping helper**: `_scrape_detail_batch()` is the shared core for all detail-scraping modes (new bikes, missing data, full backfill). Uses 5 parallel workers, fresh browser context per page with resource blocking, merges with `if val is not None` (preserving `False` values like `wheels_included=False`), saves every 10 bikes.
- **Listing page helper**: `_scrape_listing_page()` scrapes a single listing page by navigating directly to `base_url/page/N`. Uses its own Playwright instance with resource blocking. Called in parallel by `scrape_bikes()`.
- **Data storage**: `data/bikes.json` is the persistent catalog (single file). Delete it to force a full re-scrape. Missing detail data degrades gracefully: unknown groupset/frame/condition defaults to mid-range scores, unknown MSRP gets neutral deal score (0.5). Use `--rescrape-missing` to re-attempt detail scraping for incomplete entries. Use `--rescrape-all` to backfill new fields on all existing entries.
- **Detail page fields**: `scrape_detail()` extracts: `condition`, `color`, `shifting_type`, `frame_material`, `brake_type`, `receipt_available`, `wheel_type`, `wheel_model`, `wheels_included`, `location`, `electronic_shifting`, `page_title`, `seller_description`, `recommended_height`, `price_eur`, `bike_category` (from breadcrumb), `seller_name`, `seller_reviews`, `demand_info`, `photo_count` (gallery images via `img[alt^="Slide"]`), `seller_last_active` (e.g. "4h temu"), `seller_fit_height` (from OPINIA SPRZEDAWCY section), `replaced_components` (list of component names with "Wymienione" badge), `buyer_protection_price` (EUR fee from "z Ochroną kupującego"), `components` (dict with keys: fork, fork_material, front_derailleur, rear_derailleur, crankset, brakes, wheels, tires, saddle, pedals, handlebar, stem, seatpost).

## Code Conventions
- No type annotations
- Minimal dependencies (only playwright + rich)
- Flat project structure (no packages/subdirectories)
