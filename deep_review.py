"""Deep review mode — rich detail cards for shortlisted bikes."""
import re

from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from scraper import DEFAULT_CURRENCY

# --- Description pattern matcher ---

DESCRIPTION_PATTERNS = [
    {
        'name': 'mileage',
        'icon': '✓',
        'patterns': [
            r'(\d[\d\s.,]*)\s*km',
            r'przejechane?\s+(\d[\d\s.,]*)',
            r'ridden\s+(\d[\d\s.,]*)',
            r'gefahren\s+(\d[\d\s.,]*)',
        ],
        'label': lambda m: f"~{m.group(1).strip()} km",
    },
    {
        'name': 'crash',
        'icon': '⚠',
        'patterns': [
            r'wypadek|crash|upadek|sturz|incidente|accident|kolizj',
        ],
        'label': lambda m: "Crash/accident mentioned",
    },
    {
        'name': 'scratches',
        'icon': '⚠',
        'patterns': [
            r'rys[aey]|scratch|kratzer|odprysk|graffio|rayure|zadrapan',
        ],
        'label': lambda m: "Scratches/marks mentioned",
    },
    {
        'name': 'upgrades',
        'icon': '✓',
        'patterns': [
            r'upgrade[ds]?|wymienion|ausgetauscht|migliorat|new wheels|nowe koła',
        ],
        'label': lambda m: "Upgrades mentioned",
    },
    {
        'name': 'reason',
        'icon': '✓',
        'patterns': [
            r'za duży|za mały|wrong size|too (?:small|big|large|tall)',
            r'nicht pass|taglia sbagliata|pas la bonne taille',
            r'nie pasuje|n-?1|size (?:up|down)',
        ],
        'label': lambda m: "Reason: wrong size",
    },
    {
        'name': 'service',
        'icon': '✓',
        'patterns': [
            r'serwis|service[d]?|przegląd|wartung|revisione|manutenzione|overhauled',
        ],
        'label': lambda m: "Serviced",
    },
    {
        'name': 'warranty',
        'icon': '✓',
        'patterns': [
            r'gwarancj|warranty|garantie|garanzia',
        ],
        'label': lambda m: "Warranty",
    },
]

# Compile patterns
for p in DESCRIPTION_PATTERNS:
    p['_compiled'] = [re.compile(pat, re.IGNORECASE) for pat in p['patterns']]


def extract_description_signals(text):
    """Extract structured signals from seller description text."""
    if not text:
        return []
    signals = []
    for pattern in DESCRIPTION_PATTERNS:
        for regex in pattern['_compiled']:
            m = regex.search(text)
            if m:
                signals.append((pattern['name'], pattern['icon'], pattern['label'](m)))
                break
    return signals


def _get_snippet(text, match, context=40):
    """Get a short snippet around a regex match."""
    start = max(0, match.start() - context)
    end = min(len(text), match.end() + context)
    snippet = text[start:end].replace('\n', ' ').strip()
    if start > 0:
        snippet = '...' + snippet
    if end < len(text):
        snippet = snippet + '...'
    return snippet


def render_bike_card(bike, rank, console, currency=DEFAULT_CURRENCY):
    """Render a detailed Rich panel for a single bike."""
    brand = bike.get('brand', '?')
    model = bike.get('model', '?')
    price = bike.get('price', 0)
    discount = bike.get('discount_pct')
    score = bike.get('value_score', 0)
    q = bike.get('quality_score', 0)
    d = bike.get('deal_score', 0)
    f = bike.get('freshness_score', 0)

    # Title line
    discount_str = f" ({discount:.0f}% off)" if discount and discount > 0 else ""
    title = f"#{rank} {brand} {model} — {price:,} {currency}{discount_str}"

    lines = []

    # Score line
    bike_type = bike.get('bike_type', '')
    trust = bike.get('trust_factor', 1.0)
    extras_bonus = bike.get('extras_bonus', 0)
    desc_mod = bike.get('desc_condition_mod', 0)
    type_str = f"  Type: {bike_type}" if bike_type and bike_type != 'unknown' else ""
    lines.append(f"[bold]Score: {score}[/bold]  Q: {q:.2f}  D: {d:.2f}  F: {f:.2f}  Trust: ×{trust:.3f}{type_str}")
    if extras_bonus or desc_mod:
        mods = []
        if extras_bonus:
            mods.append(f"extras +{extras_bonus}")
        if desc_mod > 0:
            mods.append(f"desc condition +{desc_mod}")
        elif desc_mod < 0:
            mods.append(f"desc condition {desc_mod}")
        lines.append(f"[dim]Modifiers: {', '.join(mods)}[/dim]")
    lines.append("")

    # Bike details
    frame = bike.get('frame_material', '—')
    groupset = bike.get('groupset', '—')
    wheel_model = bike.get('wheel_model')
    wheel_type = bike.get('wheel_type', '')
    wheels_str = wheel_model if wheel_model else (f"{wheel_type} wheels" if wheel_type else '—')
    condition = bike.get('condition', '—')
    year = bike.get('year', '—')
    height = bike.get('recommended_height', '—')
    location = bike.get('location', '—')
    loc_str = location
    seller = bike.get('seller_name', '—')
    reviews = bike.get('seller_reviews')
    seller_str = f"{seller} ({reviews} reviews)" if reviews else seller
    receipt = bike.get('receipt_available', '—')
    demand = bike.get('demand_info', '')
    msrp = bike.get('msrp')
    msrp_str = f"MSRP: {msrp:,} {currency}" if msrp else "MSRP: —"

    lines.append(f"Frame: {frame}  ·  Wheels: {wheels_str}")
    lines.append(f"Groupset: {groupset}")
    lines.append(f"Condition: {condition}  ·  Year: {year}  ·  {msrp_str}")
    lines.append(f"Height: {height}  ·  Location: {loc_str}")
    lines.append(f"Seller: {seller_str}  ·  Receipt: {receipt}")
    if demand:
        lines.append(f"Demand: {demand}")

    # Mixed groupset warning
    if bike.get('mixed_groupset'):
        lines.append(f"[bold yellow]mixed groupset: {bike.get('mixed_groupset_desc', '?')}[/bold yellow]")

    # Listing quality section
    listing_info = []
    photos = bike.get('photo_count')
    if photos is not None:
        listing_info.append(f"Photos: {photos}")
    active = bike.get('seller_last_active')
    if active:
        listing_info.append(f"Last active: {active}")
    fit = bike.get('seller_fit_height')
    if fit:
        listing_info.append(f"Fit opinion: {fit}")
    if listing_info:
        lines.append("")
        lines.append("[bold]Listing quality:[/bold]")
        for info in listing_info:
            lines.append(f"  {info}")

    # Total cost with buyer protection
    prot_price = bike.get('buyer_protection_price')
    if prot_price:
        price_eur = bike.get('price_eur')
        if price_eur:
            lines.append(f"[dim]Total with protection: ~{price_eur + prot_price} EUR (protection fee: {prot_price} EUR)[/dim]")
        else:
            lines.append(f"[dim]Buyer protection fee: {prot_price} EUR[/dim]")

    # Market price warning
    market_eur = bike.get('market_price_eur')
    if market_eur:
        if bike.get('market_bad_deal'):
            lines.append(f"[bold red]BAD DEAL — available new for ~{market_eur} EUR[/bold red]")
        else:
            lines.append(f"[dim]Market ref: new ~{market_eur} EUR[/dim]")

    # Components section
    comps = bike.get('components', {})
    if comps:
        lines.append("")
        lines.append("[bold]Components:[/bold]")
        comp_pairs = []
        for key in ['fork', 'crankset', 'brakes', 'wheels', 'tires', 'saddle',
                     'pedals', 'handlebar', 'stem', 'seatpost', 'front_derailleur',
                     'rear_derailleur', 'fork_material']:
            val = comps.get(key)
            if val:
                label = key.replace('_', ' ').title()
                comp_pairs.append(f"{label}: {val}")
        # Show two per line
        for i in range(0, len(comp_pairs), 2):
            pair = comp_pairs[i:i+2]
            lines.append("  " + "  ·  ".join(pair))

    # Replaced components
    replaced = bike.get('replaced_components', [])
    if replaced:
        lines.append("")
        lines.append("[bold]Replaced components:[/bold]")
        for comp in replaced:
            lines.append(f"  [cyan]{comp}[/cyan]")

    # Seller description insights
    desc = bike.get('seller_description', '')
    signals = extract_description_signals(desc)

    lines.append("")
    lines.append("[bold]Seller description insights:[/bold]")
    if signals:
        for name, icon, label in signals:
            color = "green" if icon == '✓' else "yellow"
            lines.append(f"  [{color}]{icon} {label}[/{color}]")
    else:
        if desc:
            lines.append("  [dim]No notable patterns detected[/dim]")
        else:
            lines.append("  [dim]— No seller description[/dim]")

    # Check for missing key signals
    signal_names = {s[0] for s in signals}
    if 'mileage' not in signal_names and desc:
        lines.append("  [dim]✗ No mileage info[/dim]")

    # Extras
    extras = bike.get('extras', {})
    if extras:
        lines.append("")
        lines.append("[bold]Extras detected:[/bold]")
        if extras.get('power_meter'):
            lines.append("  [green]⚡ Power meter[/green]")
        if extras.get('carbon_wheel_tier'):
            lines.append(f"  [green]◉ Carbon wheels ({extras['carbon_wheel_tier']} tier)[/green]")
        if extras.get('multi_wheelset'):
            lines.append("  [green]🔄 Multiple wheelsets[/green]")

    # Red flags
    red_flags = bike.get('red_flags', [])
    if red_flags:
        lines.append("")
        lines.append("[bold red]Red flags:[/bold red]")
        for flag_label, flag_text in red_flags:
            lines.append(f"  [red]⚠ {flag_label}: \"{flag_text}\"[/red]")

    # MSRP anomaly
    if bike.get('msrp_anomaly'):
        lines.append("  [red]⚠ MSRP looks inflated/anomalous for this groupset tier[/red]")

    # Raw description
    if desc:
        lines.append("")
        lines.append("[bold]Description:[/bold]")
        truncated = desc[:300].replace('\n', ' ').strip()
        if len(desc) > 300:
            truncated += '...'
        lines.append(f"  [dim]{truncated}[/dim]")

    # Page title
    page_title = bike.get('page_title', '')
    if page_title and page_title.lower() != f"{brand} {model}".lower():
        lines.append("")
        lines.append(f"[dim italic]Page: {page_title}[/dim italic]")

    # URL
    lines.append("")
    lines.append(f"[dim]{bike.get('url', '')}[/dim]")

    panel_content = "\n".join(lines)
    console.print(Panel(panel_content, title=f"[bold cyan]{title}[/bold cyan]", expand=True))
    console.print()


def deep_review(bikes, console=None, currency=DEFAULT_CURRENCY):
    """Render detailed review cards for a list of bikes."""
    if console is None:
        console = Console()
    console.print(f"\n[bold]Deep Review — {len(bikes)} bikes[/bold]\n")
    for i, bike in enumerate(bikes, 1):
        render_bike_card(bike, i, console, currency=currency)
