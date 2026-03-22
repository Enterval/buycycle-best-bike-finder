"""Incremental two-phase Playwright scraper for buycycle.com bikes.

Phase 1 (Listing): Parallel workers scrape listing pages via direct URL navigation.
Phase 2 (Detail): Parallel workers visit new bike detail pages to extract specs.

Persistent catalog stored in data/bikes.json.
"""
import json
import os
import re
import math
from datetime import date
from concurrent.futures import ThreadPoolExecutor, as_completed
from playwright.sync_api import sync_playwright

# --- Configuration ---

BASE_URL = "https://buycycle.com/en-pl/shop/main-types/bikes/types/road-gravel/categories/gravel/frame-sizes/m,l/is_frameset/0/min-price/7000/max-price/13000/min-year/2022/conditions/1,2,3,4,5/sort-by/new"

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
CATALOG_FILE = os.path.join(DATA_DIR, "bikes.json")
SEEN_THRESHOLD = 60  # days before a bike is considered stale
DEFAULT_LOCALE = 'pl-PL'
DEFAULT_CURRENCY = 'zł'


# --- Locale detection ---

_LOCALE_MAP = {
    'pl': ('pl-PL', 'zł'),
    'de': ('de-DE', '€'),
    'at': ('de-AT', '€'),
    'fr': ('fr-FR', '€'),
    'it': ('it-IT', '€'),
    'es': ('es-ES', '€'),
    'nl': ('nl-NL', '€'),
    'be': ('nl-BE', '€'),
    'pt': ('pt-PT', '€'),
    'gb': ('en-GB', '£'),
    'us': ('en-US', '$'),
}


def detect_locale(url):
    """Extract browser locale and currency symbol from a buycycle.com URL.

    Parses the country code from URL path like '/en-pl/shop/...' → ('pl-PL', 'zł').
    Returns (locale_string, currency_symbol).
    """
    m = re.search(r'buycycle\.com/\w{2}-(\w{2})/', url)
    if m:
        country = m.group(1).lower()
        if country in _LOCALE_MAP:
            return _LOCALE_MAP[country]
    return DEFAULT_LOCALE, DEFAULT_CURRENCY


# --- Catalog persistence ---

def _load_catalog():
    """Load persistent bike catalog from JSON. Returns dict keyed by URL."""
    if os.path.exists(CATALOG_FILE):
        with open(CATALOG_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}


def _save_catalog(catalog):
    """Save bike catalog to JSON."""
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(CATALOG_FILE, "w", encoding="utf-8") as f:
        json.dump(catalog, f, indent=2, ensure_ascii=False)


# --- Resource blocking ---

_BLOCKED_RESOURCE_TYPES = {"image", "font", "stylesheet", "media"}
_BLOCKED_URL_PATTERNS = [
    "google-analytics", "googletagmanager", "facebook", "hotjar",
    "doubleclick", "analytics", "tracking", "sentry", "clarity",
]


def _block_resources(route):
    """Abort unnecessary resource requests for faster page loads."""
    if route.request.resource_type in _BLOCKED_RESOURCE_TYPES:
        route.abort()
        return
    url = route.request.url.lower()
    for pattern in _BLOCKED_URL_PATTERNS:
        if pattern in url:
            route.abort()
            return
    route.continue_()


# --- Price parsing ---

_PRICE_RE = re.compile(r'[\d\s.,]+')


def _parse_price(text):
    """Parse price from text like '8 279 zł' or '€3,299'. Returns int or None."""
    if not text:
        return None
    # Remove currency symbols and whitespace
    cleaned = text.replace('zł', '').replace('€', '').replace('$', '').replace('\xa0', ' ').strip()
    m = _PRICE_RE.search(cleaned)
    if not m:
        return None
    num_str = m.group(0).replace(' ', '').replace('.', '').replace(',', '')
    try:
        return int(num_str)
    except ValueError:
        return None


# --- Listing card parsing ---

def parse_card_text(card):
    """Parse a bike listing card element into a dict.

    FRAGILE: depends on the exact HTML structure of buycycle listing cards.
    The card contains nested divs with brand, model, size, year, groupset,
    price, and MSRP (labeled 'SCD' in Polish locale).
    """
    try:
        # Get all text content
        text = card.inner_text()
        lines = [l.strip() for l in text.split('\n') if l.strip()]

        if len(lines) < 3:
            return None

        # Extract URL from the card link
        link = card.query_selector('a[href*="/product/"]')
        url = link.get_attribute('href') if link else None
        if url and not url.startswith('http'):
            url = 'https://buycycle.com' + url

        # Brand is typically the first prominent text
        brand = None
        model = None
        size = None
        year = None
        groupset = None
        price = None
        msrp = None

        # Try to extract from structured data attributes or text patterns
        # Brand + Model are usually in the card title/heading area
        for line in lines:
            # Price line — contains currency
            if 'zł' in line or '€' in line or '$' in line:
                if price is None:
                    price = _parse_price(line)
                elif msrp is None:
                    msrp = _parse_price(line)
                continue

            # SCD (MSRP in Polish locale)
            if 'SCD' in line or 'MSRP' in line:
                msrp = _parse_price(line)
                continue

            # Size pattern — e.g. "56 CM", "L", "M", "54"
            size_match = re.match(r'^(\d{2}\s*CM|[XSML]{1,3}|LG|SM|MD)$', line, re.IGNORECASE)
            if size_match and not size:
                size = line.strip()
                continue

            # Year — 4-digit number 2020-2027
            year_match = re.match(r'^(20[2][0-9])$', line.strip())
            if year_match and not year:
                year = int(year_match.group(1))
                continue

        # Try extracting brand/model from the title link or heading
        title_el = card.query_selector('h2, h3, [class*="title"], [class*="name"], [class*="Title"], [class*="Name"]')
        if title_el:
            title_text = title_el.inner_text().strip()
            if title_text:
                # Often "Brand Model Year" format
                parts = title_text.split()
                if parts:
                    brand = parts[0]
                    # Model is everything except brand (and year if at end)
                    remaining = parts[1:]
                    if remaining and re.match(r'^20[2]\d$', remaining[-1]):
                        if not year:
                            year = int(remaining[-1])
                        remaining = remaining[:-1]
                    model = ' '.join(remaining) if remaining else title_text

        # Fallback: try to find brand from non-parsed lines
        if not brand and lines:
            brand = lines[0]
            if len(lines) > 1:
                model = lines[1]

        # Try to find groupset — usually contains known brand names
        _GS_BRANDS = ['shimano', 'sram', 'campagnolo', 'microshift', 'wheeltop']
        for line in lines:
            line_lower = line.lower()
            if any(gb in line_lower for gb in _GS_BRANDS):
                # Avoid matching just a price line that happens to contain text
                if 'zł' not in line and '€' not in line:
                    groupset = line.strip()
                    break

        if not url or not price:
            return None

        return {
            'brand': brand,
            'model': model,
            'size': size,
            'year': year,
            'groupset': groupset,
            'price': price,
            'msrp': msrp,
            'url': url,
        }
    except Exception as e:
        print(f"  [parse_card_text] Error: {e}")
        return None


# --- Electronic shifting detection ---

_ELECTRONIC_MARKERS = {'axs', 'di2', 'eps', 'etap', 'e-tap'}


def _apply_electronic_to_groupset(groupset, rear_derailleur, shifting_type):
    """Append electronic marker to groupset if detected in components.

    Catches bikes where header says "SRAM Apex" but components reveal "SRAM Apex AXS".
    """
    if not groupset:
        return groupset

    gs_lower = groupset.lower()

    # Already has electronic marker
    if any(m in gs_lower for m in _ELECTRONIC_MARKERS):
        return groupset

    # Check rear derailleur for electronic markers
    rd_lower = (rear_derailleur or '').lower()
    for marker in _ELECTRONIC_MARKERS:
        if marker in rd_lower:
            # Map marker to canonical form
            if marker in ('axs', 'etap', 'e-tap'):
                return groupset + ' AXS'
            elif marker == 'di2':
                return groupset + ' Di2'
            elif marker == 'eps':
                return groupset + ' EPS'

    # Check shifting type field (Polish: "Rodzaj zmiany biegów: Elektroniczne")
    st_lower = (shifting_type or '').lower()
    if 'elektroniczne' in st_lower or 'electronic' in st_lower:
        # Determine brand to pick right marker
        if 'sram' in gs_lower:
            return groupset + ' AXS'
        elif 'shimano' in gs_lower:
            return groupset + ' Di2'
        elif 'campagnolo' in gs_lower:
            return groupset + ' EPS'

    return groupset


# --- Detail page scraping ---

# Polish/English label patterns for detail page fields
_CONDITION_RE = re.compile(r'(?:Stan|Condition)\s*:\s*(.+)', re.IGNORECASE)
_FRAME_MATERIAL_RE = re.compile(r'(?:Materiał ramy|Frame material)\s*:\s*(.+)', re.IGNORECASE)
_WHEEL_TYPE_RE = re.compile(r'(?:Typ kół|Wheel type|Materiał obręczy|Rim material)\s*:\s*(.+)', re.IGNORECASE)
_BRAKE_TYPE_RE = re.compile(r'(?:Typ hamulc|Brake type)\s*:\s*(.+)', re.IGNORECASE)
_COLOR_RE = re.compile(r'(?:Kolor|Color)\s*:\s*(.+)', re.IGNORECASE)
_SHIFTING_TYPE_RE = re.compile(r'(?:Rodzaj zmiany biegów|Shifting type)\s*:\s*(.+)', re.IGNORECASE)
_RECEIPT_RE = re.compile(r'(?:Dowód zakupu|Receipt|Paragon)\s*:\s*(.+)', re.IGNORECASE)
_WHEEL_MODEL_RE = re.compile(r'(?:Model kół|Wheel model|Koła)\s*:\s*(.+)', re.IGNORECASE)
_WHEELS_INCLUDED_RE = re.compile(r'(?:Koła w zestawie|Wheels included)\s*:\s*(.+)', re.IGNORECASE)
_RECOMMENDED_HEIGHT_RE = re.compile(r'(?:Rekomendowany wzrost|Recommended height|Wzrost)\s*:\s*(.+)', re.IGNORECASE)
_LOCATION_RE = re.compile(r'(?:Lokalizacja|Location)\s*:\s*(.+)', re.IGNORECASE)

# Component field labels (Polish/English)
_COMPONENT_LABELS = {
    'fork': re.compile(r'(?:Widelec|Fork)\s*$', re.IGNORECASE),
    'fork_material': re.compile(r'(?:Materiał widelca|Fork material)\s*$', re.IGNORECASE),
    'front_derailleur': re.compile(r'(?:Przerzutka przednia|Front derailleur)\s*$', re.IGNORECASE),
    'rear_derailleur': re.compile(r'(?:Przerzutka tylna|Rear derailleur)\s*$', re.IGNORECASE),
    'crankset': re.compile(r'(?:Korba|Crankset)\s*$', re.IGNORECASE),
    'brakes': re.compile(r'(?:Hamulce|Brakes)\s*$', re.IGNORECASE),
    'wheels': re.compile(r'(?:Koła|Wheels)\s*$', re.IGNORECASE),
    'tires': re.compile(r'(?:Opony|Tires|Tyres)\s*$', re.IGNORECASE),
    'saddle': re.compile(r'(?:Siodełko|Saddle)\s*$', re.IGNORECASE),
    'pedals': re.compile(r'(?:Pedały|Pedals)\s*$', re.IGNORECASE),
    'handlebar': re.compile(r'(?:Kierownica|Handlebar)\s*$', re.IGNORECASE),
    'stem': re.compile(r'(?:Mostek|Stem)\s*$', re.IGNORECASE),
    'seatpost': re.compile(r'(?:Sztyca|Seatpost)\s*$', re.IGNORECASE),
}

# Polish condition label mapping to English
_CONDITION_MAP = {
    'fabrycznie nowy': 'Like new',
    'nowy': 'Like new',
    'bardzo dobry': 'Very good',
    'dobry': 'Good',
    'akceptowalny': 'Acceptable',
    'dostateczny': 'Fair',
}


def _extract_text_field(text, regex):
    """Extract a field value from page text using regex."""
    m = regex.search(text)
    if m:
        val = m.group(1).strip()
        if val and val != '-' and val.lower() != 'n/a':
            return val
    return None


def _parse_bool_field(val):
    """Parse Polish/English yes/no to boolean."""
    if not val:
        return None
    v = val.lower().strip()
    if v in ('tak', 'yes', 'true', 'oui', 'si', 'ja'):
        return True
    if v in ('nie', 'no', 'false', 'non', 'nein'):
        return False
    return None


def _map_condition(raw):
    """Map Polish condition label to English equivalent."""
    if not raw:
        return raw
    raw_lower = raw.lower().strip()
    # Remove trailing descriptions like "z gwarancją."
    for pl_label, en_label in _CONDITION_MAP.items():
        if raw_lower.startswith(pl_label):
            return en_label
    # Already English or unknown — return as-is
    return raw


def scrape_detail(url, browser, locale=DEFAULT_LOCALE):
    """Scrape a bike's detail page for all spec fields.

    Uses a fresh browser context per page to avoid Cloudflare blocking.
    Blocks unnecessary resources for faster page loads.

    Returns dict with extracted fields, or empty dict on failure.
    """
    result = {}
    context = None
    try:
        context = browser.new_context(
            locale=locale,
            user_agent='Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
        )
        context.route("**/*", _block_resources)
        page = context.new_page()

        page.goto(url, wait_until='domcontentloaded', timeout=30000)
        page.wait_for_timeout(2000)

        # Check for Cloudflare challenge
        title = page.title()
        if 'just a moment' in title.lower():
            page.wait_for_timeout(5000)
            title = page.title()
            if 'just a moment' in title.lower():
                print(f"  [detail] Cloudflare blocked: {url}")
                return result

        # Page title
        result['page_title'] = title.strip() if title else None

        # Get main page text for regex extraction
        body_text = page.inner_text('body')

        # --- Spec fields from page text ---
        raw_condition = _extract_text_field(body_text, _CONDITION_RE)
        result['condition'] = _map_condition(raw_condition)

        result['color'] = _extract_text_field(body_text, _COLOR_RE)
        result['shifting_type'] = _extract_text_field(body_text, _SHIFTING_TYPE_RE)
        result['frame_material'] = _extract_text_field(body_text, _FRAME_MATERIAL_RE)
        result['brake_type'] = _extract_text_field(body_text, _BRAKE_TYPE_RE)
        result['wheel_type'] = _extract_text_field(body_text, _WHEEL_TYPE_RE)
        result['wheel_model'] = _extract_text_field(body_text, _WHEEL_MODEL_RE)

        # Receipt — parse as boolean
        receipt_raw = _extract_text_field(body_text, _RECEIPT_RE)
        receipt_val = _parse_bool_field(receipt_raw)
        if receipt_val is not None:
            result['receipt_available'] = receipt_val

        # Wheels included — parse as boolean
        wi_raw = _extract_text_field(body_text, _WHEELS_INCLUDED_RE)
        wi_val = _parse_bool_field(wi_raw)
        if wi_val is not None:
            result['wheels_included'] = wi_val

        result['recommended_height'] = _extract_text_field(body_text, _RECOMMENDED_HEIGHT_RE)

        # Location
        location_raw = _extract_text_field(body_text, _LOCATION_RE)
        if location_raw:
            result['location'] = location_raw

        # --- EUR price ---
        eur_match = re.search(r'(\d[\d\s.,]*)\s*(?:€|EUR)', body_text)
        if eur_match:
            eur_str = eur_match.group(1).replace(' ', '').replace('.', '').replace(',', '')
            try:
                result['price_eur'] = int(eur_str)
            except ValueError:
                pass

        # --- Bike category from breadcrumb ---
        breadcrumb = page.query_selector('nav[aria-label*="breadcrumb"], [class*="breadcrumb"], [class*="Breadcrumb"]')
        if breadcrumb:
            bc_text = breadcrumb.inner_text()
            # Look for category like "Rower gravel", "Rower szosowy"
            cat_match = re.search(r'(Rower\s+\w+)', bc_text)
            if cat_match:
                result['bike_category'] = cat_match.group(1).strip()

        # --- Seller info ---
        # Seller name
        seller_el = page.query_selector('[class*="seller"] [class*="name"], [class*="Seller"] [class*="Name"]')
        if seller_el:
            result['seller_name'] = seller_el.inner_text().strip()
        else:
            # Fallback: look for seller section
            seller_match = re.search(r'(?:Sprzedający|Seller|Sprzedawca)\s*[:\n]\s*(.+)', body_text)
            if seller_match:
                name = seller_match.group(1).strip().split('\n')[0].strip()
                if name and len(name) < 60:
                    result['seller_name'] = name

        # Seller reviews count
        reviews_match = re.search(r'(\d+)\s*(?:recenzj|review|opinii|ocen)', body_text, re.IGNORECASE)
        if reviews_match:
            try:
                result['seller_reviews'] = int(reviews_match.group(1))
            except ValueError:
                pass

        # Demand info (e.g. "Świetna cena")
        demand_match = re.search(r'(Świetna cena|Great price|Dobra cena|Good price|Bardzo popularn|Very popular)', body_text, re.IGNORECASE)
        if demand_match:
            result['demand_info'] = demand_match.group(1).strip()

        # --- Seller description ---
        desc_el = page.query_selector('[class*="description"], [class*="Description"]')
        if desc_el:
            desc_text = desc_el.inner_text().strip()
            if desc_text and len(desc_text) > 10:
                result['seller_description'] = desc_text
        if 'seller_description' not in result:
            # Fallback: look for description section by header
            desc_section = re.search(
                r'(?:Opis sprzedawcy|Seller description|Opis)\s*\n(.+?)(?:\n(?:Komponenty|Components|Specyfikacja|Specification)|$)',
                body_text, re.DOTALL | re.IGNORECASE
            )
            if desc_section:
                desc = desc_section.group(1).strip()
                if desc and len(desc) > 10:
                    result['seller_description'] = desc

        # --- Photo count ---
        slide_imgs = page.query_selector_all('img[alt^="Slide"]')
        if slide_imgs:
            result['photo_count'] = len(slide_imgs)

        # --- Seller last active ---
        active_match = re.search(
            r'(?:Ostatnio aktywn|Last active|Aktywn)\w*\s*[:\s]*(.+?)(?:\n|$)',
            body_text, re.IGNORECASE
        )
        if active_match:
            active_text = active_match.group(1).strip()
            if active_text and len(active_text) < 50:
                result['seller_last_active'] = active_text

        # --- Seller fit height opinion (OPINIA SPRZEDAWCY section) ---
        fit_match = re.search(
            r'(?:OPINIA SPRZEDAWCY|SELLER.S? OPINION)\s*.*?(\d{3}\s*-\s*\d{3}\s*cm)',
            body_text, re.IGNORECASE | re.DOTALL
        )
        if fit_match:
            result['seller_fit_height'] = fit_match.group(1).strip()

        # --- Replaced components (badges with "Wymienione") ---
        replaced = []
        replaced_els = page.query_selector_all('[class*="replaced"], [class*="Replaced"]')
        if replaced_els:
            for el in replaced_els:
                comp_name = el.inner_text().strip()
                if comp_name:
                    replaced.append(comp_name)
        if not replaced:
            # Fallback: look for "Wymienione" badge pattern in text
            wymienione_matches = re.finditer(
                r'Wymienione\s*\n?\s*(.+?)(?:\n|$)', body_text
            )
            for m in wymienione_matches:
                comp_name = m.group(1).strip()
                if comp_name and len(comp_name) < 60:
                    replaced.append(comp_name)
        # Alternative: scan component rows that have "Wymienione" marker
        if not replaced:
            comp_rows = page.query_selector_all('[class*="component"], [class*="Component"]')
            for row in comp_rows:
                row_text = row.inner_text()
                if 'Wymienione' in row_text or 'Replaced' in row_text:
                    # The component name is typically the first line
                    parts = row_text.strip().split('\n')
                    if parts:
                        comp_name = parts[0].strip()
                        if comp_name and comp_name not in ('Wymienione', 'Replaced'):
                            replaced.append(comp_name)
        if replaced:
            result['replaced_components'] = replaced

        # --- Buyer protection price ---
        prot_match = re.search(
            r'(?:z Ochroną kupującego|with Buyer Protection)\s*.*?(\d[\d\s.,]*)\s*(?:€|EUR)',
            body_text, re.IGNORECASE
        )
        if prot_match:
            prot_str = prot_match.group(1).replace(' ', '').replace('.', '').replace(',', '')
            try:
                result['buyer_protection_price'] = int(prot_str)
            except ValueError:
                pass

        # --- Components dict ---
        components = {}

        # Try structured component extraction from the spec table
        # Look for component section in page
        spec_rows = page.query_selector_all(
            'table tr, [class*="spec"] [class*="row"], '
            '[class*="component"] [class*="row"], '
            '[class*="Spec"] [class*="Row"]'
        )

        for row in spec_rows:
            cells = row.query_selector_all('td, [class*="label"], [class*="value"]')
            if len(cells) >= 2:
                label = cells[0].inner_text().strip()
                value = cells[1].inner_text().strip()
                if label and value:
                    for comp_key, comp_re in _COMPONENT_LABELS.items():
                        if comp_re.search(label):
                            components[comp_key] = value
                            break

        # Fallback: extract components from body text using label patterns
        if not components:
            for comp_key, comp_re in _COMPONENT_LABELS.items():
                # Build a regex that matches "Label: Value" or "Label\nValue"
                label_pattern = comp_re.pattern.replace(r'\s*$', '')
                field_match = re.search(
                    label_pattern + r'\s*[:\n]\s*(.+?)(?:\n|$)',
                    body_text, re.IGNORECASE
                )
                if field_match:
                    val = field_match.group(1).strip()
                    if val and val != '-' and len(val) < 200:
                        components[comp_key] = val

        if components:
            result['components'] = components

        # --- Electronic shifting detection ---
        electronic = False
        rd = components.get('rear_derailleur', '')
        if rd:
            rd_lower = rd.lower()
            if any(m in rd_lower for m in _ELECTRONIC_MARKERS):
                electronic = True

        st = result.get('shifting_type', '')
        if st:
            st_lower = st.lower()
            if 'elektroniczne' in st_lower or 'electronic' in st_lower:
                electronic = True

        if electronic:
            result['electronic_shifting'] = True

    except Exception as e:
        print(f"  [detail] Error scraping {url}: {e}")
    finally:
        if context:
            try:
                context.close()
            except Exception:
                pass

    return result


# --- Parallel detail scraping ---

def _scrape_detail_batch(catalog, urls, label="detail", locale=DEFAULT_LOCALE):
    """Shared core for detail scraping — used by new bikes, rescrape-missing, rescrape-all.

    Uses 5 parallel workers, fresh browser context per page with resource blocking.
    Merges results with 'if val is not None' (preserving False values like wheels_included=False).
    Saves catalog every 10 bikes for crash safety.
    """
    if not urls:
        print(f"  [{label}] No bikes to scrape")
        return catalog

    total = len(urls)
    print(f"  [{label}] Scraping {total} detail pages with 5 workers...")
    completed = [0]  # mutable counter for closure

    def _worker(url):
        pw = sync_playwright().start()
        browser = pw.chromium.launch(headless=True)
        try:
            details = scrape_detail(url, browser, locale=locale)
            return url, details
        except Exception as e:
            print(f"  [{label}] Worker error for {url}: {e}")
            return url, {}
        finally:
            try:
                browser.close()
            except Exception:
                pass
            try:
                pw.stop()
            except Exception:
                pass

    with ThreadPoolExecutor(max_workers=5) as executor:
        futures = {executor.submit(_worker, url): url for url in urls}

        for future in as_completed(futures):
            url, details = future.result()
            completed[0] += 1

            if url in catalog and details:
                bike = catalog[url]
                for key, val in details.items():
                    if val is not None:
                        bike[key] = val

                # Apply electronic shifting to groupset
                if bike.get('electronic_shifting'):
                    bike['groupset'] = _apply_electronic_to_groupset(
                        bike.get('groupset'),
                        (bike.get('components') or {}).get('rear_derailleur'),
                        bike.get('shifting_type'),
                    )

            if completed[0] % 10 == 0:
                print(f"  [{label}] Progress: {completed[0]}/{total}")
                _save_catalog(catalog)

    _save_catalog(catalog)
    print(f"  [{label}] Done — scraped {total} detail pages")
    return catalog


# --- Listing page scraping ---

def _scrape_listing_page(page_num, base_url=None, locale=DEFAULT_LOCALE):
    """Scrape a single listing page by navigating directly to base_url/page/N.

    Uses its own Playwright instance with resource blocking.
    Returns list of bike dicts from parse_card_text().
    """
    if base_url is None:
        base_url = BASE_URL
    bikes = []
    pw = None
    browser = None
    try:
        pw = sync_playwright().start()
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(
            locale=locale,
            user_agent='Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
        )
        context.route("**/*", _block_resources)
        page = context.new_page()

        url = base_url if page_num <= 1 else f"{base_url}/page/{page_num}"
        page.goto(url, wait_until='domcontentloaded', timeout=30000)
        page.wait_for_timeout(3000)

        # Check for Cloudflare
        title = page.title()
        if 'just a moment' in title.lower():
            page.wait_for_timeout(5000)
            title = page.title()
            if 'just a moment' in title.lower():
                print(f"  [listing] Cloudflare blocked on page {page_num}")
                return bikes

        # Find bike cards
        cards = page.query_selector_all('[class*="bike-card"], [class*="BikeCard"], [class*="product-card"], [class*="ProductCard"], article[class*="card"]')

        # Fallback: try generic card selectors
        if not cards:
            cards = page.query_selector_all('[data-testid*="bike"], [data-testid*="product"]')
        if not cards:
            # Last resort: find all links to product pages
            links = page.query_selector_all('a[href*="/product/"]')
            # Deduplicate by going up to parent card-like element
            seen_urls = set()
            for link in links:
                href = link.get_attribute('href')
                if href and href not in seen_urls:
                    seen_urls.add(href)
                    # Try to use the link's parent as a card
                    parent = link.query_selector('xpath=..')
                    if parent:
                        cards.append(parent)

        for card in cards:
            bike = parse_card_text(card)
            if bike:
                bikes.append(bike)

        context.close()
    except Exception as e:
        print(f"  [listing] Error on page {page_num}: {e}")
    finally:
        if browser:
            try:
                browser.close()
            except Exception:
                pass
        if pw:
            try:
                pw.stop()
            except Exception:
                pass

    return bikes


def _get_total_results(base_url=None, locale=DEFAULT_LOCALE):
    """Load page 1 to get total result count and first page bikes."""
    if base_url is None:
        base_url = BASE_URL
    pw = sync_playwright().start()
    browser = pw.chromium.launch(headless=True)
    context = browser.new_context(
        locale=locale,
        user_agent='Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
    )
    context.route("**/*", _block_resources)
    page = context.new_page()

    try:
        page.goto(base_url, wait_until='domcontentloaded', timeout=30000)
        page.wait_for_timeout(3000)

        # Check for Cloudflare
        title = page.title()
        if 'just a moment' in title.lower():
            page.wait_for_timeout(5000)

        # Extract total count from page — look for text like "123 wyników" or "123 results"
        body_text = page.inner_text('body')
        count_match = re.search(r'(\d+)\s*(?:wynik|result|rower|bike)', body_text, re.IGNORECASE)
        total = int(count_match.group(1)) if count_match else 0

        # Also get bikes from page 1
        cards = page.query_selector_all('[class*="bike-card"], [class*="BikeCard"], [class*="product-card"], [class*="ProductCard"], article[class*="card"]')
        if not cards:
            cards = page.query_selector_all('[data-testid*="bike"], [data-testid*="product"]')
        if not cards:
            links = page.query_selector_all('a[href*="/product/"]')
            seen_urls = set()
            for link in links:
                href = link.get_attribute('href')
                if href and href not in seen_urls:
                    seen_urls.add(href)
                    parent = link.query_selector('xpath=..')
                    if parent:
                        cards.append(parent)

        page1_bikes = []
        for card in cards:
            bike = parse_card_text(card)
            if bike:
                page1_bikes.append(bike)

        context.close()
        browser.close()
        pw.stop()

        return total, page1_bikes
    except Exception as e:
        print(f"  [listing] Error getting total results: {e}")
        try:
            context.close()
        except Exception:
            pass
        try:
            browser.close()
        except Exception:
            pass
        try:
            pw.stop()
        except Exception:
            pass
        return 0, []


# --- Main scrape function ---

def scrape_bikes(base_url=None, locale=None, listing_workers=5, workers=5):
    """Main scraping function — parallel listing phase then detail phase.

    Phase 1: Load page 1 for total count, then parallel-scrape all listing pages.
    Phase 2: Visit detail pages for NEW bikes only (not in catalog).

    Returns catalog dict (all bikes, not just new ones).
    """
    if base_url is None:
        base_url = BASE_URL
    if locale is None:
        locale, _ = detect_locale(base_url)

    catalog = _load_catalog()
    today = str(date.today())
    print(f"Loaded catalog with {len(catalog)} existing bikes")

    # Phase 1: Listing pages (parallel)
    print("\n--- Phase 1: Scraping listing pages ---")
    total_results, page1_bikes = _get_total_results(base_url=base_url, locale=locale)
    bikes_per_page = max(len(page1_bikes), 20)  # estimate
    total_pages = max(1, math.ceil(total_results / bikes_per_page)) if total_results else 1
    print(f"  Found {total_results} results across ~{total_pages} pages ({bikes_per_page}/page)")

    all_listing_bikes = list(page1_bikes)

    # Scrape remaining pages in parallel
    if total_pages > 1:
        remaining_pages = list(range(2, total_pages + 1))
        print(f"  Scraping pages 2-{total_pages} with {listing_workers} parallel workers...")

        with ThreadPoolExecutor(max_workers=listing_workers) as executor:
            futures = {executor.submit(_scrape_listing_page, p, base_url, locale): p for p in remaining_pages}
            for future in as_completed(futures):
                page_bikes = future.result()
                all_listing_bikes.extend(page_bikes)

    print(f"  Total bikes from listings: {len(all_listing_bikes)}")

    # Update catalog with listing data
    new_urls = []
    for bike in all_listing_bikes:
        url = bike['url']
        if url in catalog:
            # Known bike — update last_seen and price
            catalog[url]['last_seen'] = today
            catalog[url]['price'] = bike['price']
            if bike.get('msrp'):
                catalog[url]['msrp'] = bike['msrp']
        else:
            # New bike — add to catalog
            bike['first_seen'] = today
            bike['last_seen'] = today
            catalog[url] = bike
            new_urls.append(url)

    print(f"  New bikes: {len(new_urls)}, Updated: {len(all_listing_bikes) - len(new_urls)}")
    _save_catalog(catalog)

    # Phase 2: Detail pages for new bikes (parallel)
    if new_urls:
        print(f"\n--- Phase 2: Scraping {len(new_urls)} new detail pages ---")
        catalog = _scrape_detail_batch(catalog, new_urls, label="new-detail", locale=locale)
    else:
        print("\n--- Phase 2: No new bikes to scrape ---")

    _save_catalog(catalog)
    print(f"\nCatalog now has {len(catalog)} bikes total")
    return catalog


# --- Rescrape functions ---

def rescrape_missing(locale=DEFAULT_LOCALE):
    """Re-scrape detail pages for bikes with missing key data (condition, frame_material, etc.)."""
    catalog = _load_catalog()
    key_fields = ['condition', 'frame_material', 'wheel_type', 'location']

    missing_urls = []
    for url, bike in catalog.items():
        if any(bike.get(f) is None for f in key_fields):
            missing_urls.append(url)

    print(f"Found {len(missing_urls)} bikes with missing data (out of {len(catalog)})")
    if missing_urls:
        catalog = _scrape_detail_batch(catalog, missing_urls, label="rescrape-missing", locale=locale)
    return catalog


def rescrape_all_details(locale=DEFAULT_LOCALE):
    """Re-scrape ALL detail pages to backfill new fields.

    Use this when new fields are added to scrape_detail() and you want
    to populate them for existing entries.
    """
    catalog = _load_catalog()
    all_urls = list(catalog.keys())
    print(f"Re-scraping ALL {len(all_urls)} detail pages")
    catalog = _scrape_detail_batch(catalog, all_urls, label="rescrape-all", locale=locale)
    return catalog
