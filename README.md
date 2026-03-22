# Bike Value Scraper

Scrapes [buycycle.com](https://buycycle.com) for used bikes, scores them by value, and displays the top deals in a rich terminal table.

Works with any bike type — road, gravel, mountain, etc. You control what gets scraped by providing a buycycle.com search URL.

## Quick Start

Requires **Python 3.9+**.

```bash
pip install -r requirements.txt
playwright install chromium
python3 run.py
```

> **First run** fetches all listings and their detail pages. This takes ~5 minutes depending on how many bikes match your filters. Subsequent runs only fetch new listings (~30 seconds).

## Customizing Your Search

1. Go to [buycycle.com](https://buycycle.com)
2. Set your filters — bike type, frame size, price range, year, region, etc.
3. Copy the URL from your browser
4. Pass it to the scraper:

```bash
python3 run.py --url "https://buycycle.com/en-de/shop/main-types/bikes/types/road-gravel/frame-sizes/l/min-price/1000/max-price/3000/sort-by/new"
```

The scraper auto-detects the locale and currency from the URL (`en-pl` → PLN, `en-de` → EUR, etc.).

## CLI Options

| Flag | Default | Description |
|------|---------|-------------|
| `--url` | (built-in example) | buycycle.com search URL with your filters |
| `--top` | 5 | Number of top deals to show |
| `--height` | — | Filter by rider height in cm (e.g. `--height 180`) |
| `--review` | — | Show detailed review cards instead of summary table |
| `--rescrape-missing` | — | Re-scrape detail pages for bikes with missing data |
| `--rescrape-all` | — | Re-scrape ALL detail pages (useful after code updates) |

```bash
python3 run.py --top 10                          # Top 10 deals
python3 run.py --height 175 --review             # Detailed cards filtered by height
python3 run.py --url "..." --top 15 --height 180 # Custom search
```

## How It Works

### Scraping (`scraper.py`)

Two-phase incremental scraper using Playwright (headless Chromium):

1. **Listing phase** — parallel workers scrape listing pages via direct URL navigation
2. **Detail phase** — parallel workers visit each new bike's detail page to extract full specs (condition, frame material, components, seller info, etc.)

Results are stored in `data/bikes.json`. Only new bikes are scraped on subsequent runs.

### Scoring (`analyzer.py`)

Each bike gets a value score (0–100) using a weighted geometric mean:

| Axis | Weight | What it measures |
|------|--------|-----------------|
| Quality | 40% | Groupset tier, frame material, wheels |
| Deal | 35% | MSRP discount percentage |
| Freshness | 25% | Condition label, model year |

Post-score listing trust multiplier adjusts for photos, reviews, and description quality.

The analyzer also detects bike types (gravel, road, endurance, aero, CX), framesets, incomplete bikes, mixed groupsets, and red flags — all excluded or flagged automatically.

### Deep Review (`deep_review.py`)

`--review` mode shows detailed cards for each bike with scores, full component specs, seller info, description analysis (mileage, crash mentions, upgrades), and red flags.

## Market Prices

You can optionally add known new prices to `data/market_prices.json` for market price validation:

```json
{
  "canyon grail cf sl": 3500,
  "specialized diverge comp": 3200
}
```

If a used bike is priced above 85% of its known new price, the review card flags it as a bad deal.

## Troubleshooting

- **Cloudflare blocks** — the scraper uses fresh browser contexts per page to avoid detection. If blocks occur, try running again after a few minutes.
- **No bikes found** — check that your URL works in a real browser and returns results.
- **Selector breakage** — buycycle.com may change their HTML structure. Card text parsing depends on the current layout.
- **Missing data** — some bikes may have incomplete specs after scraping. Run `--rescrape-missing` to retry.

## Disclaimer

This tool is for **educational and personal use**. It scrapes publicly available listing data. Please respect buycycle.com's Terms of Service and do not use this tool for commercial purposes or at a scale that could impact their service.

## License

[MIT](LICENSE)
