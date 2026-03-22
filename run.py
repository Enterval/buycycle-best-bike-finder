"""CLI entry point — scrape, score, and display top bike deals."""
import argparse
import re

from rich.console import Console
from rich.table import Table

from scraper import scrape_bikes, rescrape_missing, rescrape_all_details, _load_catalog, detect_locale, BASE_URL
from analyzer import analyze
from deep_review import deep_review


def parse_height_range(raw):
    """Parse recommended_height like '163-178cm' into (min, max) tuple."""
    if not raw:
        return None
    m = re.search(r'(\d{3})\s*-\s*(\d{3})', raw)
    if m:
        return int(m.group(1)), int(m.group(2))
    return None


def height_matches(bike, rider_height):
    """Check if a bike's height range includes the rider's height."""
    rng = parse_height_range(bike.get('recommended_height'))
    if not rng:
        return True  # unknown range — don't exclude
    return rng[0] <= rider_height <= rng[1]


def has_description_warning(bike):
    """Check if seller description has warning signals."""
    desc = (bike.get('seller_description') or '').lower()
    title = (bike.get('page_title') or '').lower()
    text = f"{desc} {title}"
    warnings = [
        r'crash|wypadek|upadek|sturz|incidente|accident',
        r'broken|kaputt|defekt|no funciona|roto',
        r'bez k[oó][łl]|without wheels|no wheels',
        r'frameset|frame only|zestaw ram',
    ]
    for pattern in warnings:
        if re.search(pattern, text, re.IGNORECASE):
            return True
    return False


def main():
    parser = argparse.ArgumentParser(description='Bike Value Scraper — find the best deals on buycycle.com')
    parser.add_argument('--url', type=str, default=None,
                        help='buycycle.com search URL (go to buycycle.com, set your filters, copy the URL)')
    parser.add_argument('--top', type=int, default=5, help='Number of top deals to show (default: 5)')
    parser.add_argument('--rescrape-missing', action='store_true', help='Re-scrape detail pages for bikes with missing data')
    parser.add_argument('--rescrape-all', action='store_true', help='Re-scrape ALL detail pages to backfill new fields')
    parser.add_argument('--height', type=int, default=None, help='Filter by rider height in cm (e.g. 180)')
    parser.add_argument('--review', action='store_true', help='Show detailed review cards instead of summary table')
    args = parser.parse_args()

    console = Console()

    # Detect locale and currency from URL (single call, used everywhere)
    url = args.url or BASE_URL
    locale, currency = detect_locale(url)

    # Handle rescrape modes
    if args.rescrape_missing:
        console.print("[bold]Re-scraping bikes with missing data...[/bold]")
        catalog = rescrape_missing(locale=locale)
    elif args.rescrape_all:
        console.print("[bold]Re-scraping ALL detail pages...[/bold]")
        catalog = rescrape_all_details(locale=locale)
    else:
        catalog = scrape_bikes(base_url=args.url, locale=locale)

    # Convert catalog to list
    bikes = list(catalog.values())
    console.print(f"\nTotal bikes in catalog: {len(bikes)}")

    # Height filter
    if args.height:
        before = len(bikes)
        bikes = [b for b in bikes if height_matches(b, args.height)]
        console.print(f"Height filter ({args.height}cm): {before} → {len(bikes)} bikes")

    # Score and rank
    top_bikes = analyze(bikes, top_n=args.top)

    if not top_bikes:
        console.print("[red]No bikes found matching criteria.[/red]")
        return

    # Display results
    if args.review:
        deep_review(top_bikes, console, currency=currency)
    else:
        # Summary table
        table = Table(title=f"Top {len(top_bikes)} Deals", show_lines=True)
        table.add_column("#", style="bold", width=3)
        table.add_column("Score", style="bold cyan", width=6)
        table.add_column("Brand", width=12)
        table.add_column("Model / Title", width=30)
        table.add_column("Price", justify="right", width=10)
        table.add_column("Groupset", width=20)
        table.add_column("Frame", width=8)
        table.add_column("Wheels", width=18)
        table.add_column("Cond", width=10)
        table.add_column("Height", width=12)
        table.add_column("Year", width=5)
        table.add_column("URL", width=40, no_wrap=True)

        for i, bike in enumerate(top_bikes, 1):
            price_str = f"{bike.get('price', 0):,} {currency}"
            wheel_str = bike.get('wheel_model') or bike.get('wheel_type', '')
            height_str = bike.get('recommended_height', '')
            title = bike.get('page_title', '')
            model = bike.get('model', '')
            # Show page_title if different from model
            model_display = title if title and title != model else model

            # Warning flag for flagged descriptions
            warn = ' [!]' if has_description_warning(bike) else ''

            table.add_row(
                str(i),
                str(bike.get('value_score', 0)),
                bike.get('brand', '?'),
                f"{model_display}{warn}",
                price_str,
                bike.get('groupset', '?'),
                bike.get('frame_material', '?'),
                wheel_str,
                bike.get('condition', '?'),
                height_str,
                str(bike.get('year', '?')),
                bike.get('url', ''),
            )

        console.print(table)


if __name__ == '__main__':
    main()
