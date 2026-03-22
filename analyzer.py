"""Value scoring and ranking logic for used bikes.

Scores bikes using a weighted geometric mean of three independent axes:
  Quality (40%) × Deal (35%) × Freshness (25%)

Post-score multipliers: location proximity, seller trust.
Additive bonuses: extras (power meter, carbon wheel tier, multiple wheelsets).
Red flags auto-detected and used for exclusion.
"""
import json
import os
import re

# --- Red flag detection ---

RED_FLAG_PATTERNS = [
    (r'no wheels|bez k[oó][łl]|koła nie|no incluidas|senza ruote|sin ruedas|ohne r[äa]der|wheels not included|sans (?:les )?roues', 'INCOMPLETE_NO_WHEELS'),
    (r'no funciona|doesn.t work|nie działa|kaputt|defekt|broken|roto', 'BROKEN_PART'),
    (r'zestaw ramowy|nur rahmen|frame only|solo telaio|cadre seul|kit cadre|kit telaio', 'FRAMESET_IN_DESC'),
    (r'nie jest marki|not actually|isn.t really|no es (?:un |de )', 'FAKE_BRAND'),
    (r'no manubrio|no headset|sin manillar|ohne lenker', 'MISSING_PARTS'),
    (r'non fornisco.*ruote|frame only|tylko rama', 'INCOMPLETE_FRAME_ONLY'),
]
_RED_FLAG_RES = [(re.compile(pat, re.IGNORECASE), label) for pat, label in RED_FLAG_PATTERNS]


def detect_red_flags(bike):
    """Scan description, title, and model for red flags. Returns list of (label, matched_text)."""
    desc = bike.get('seller_description', '')
    title = bike.get('page_title', '')
    model = bike.get('model', '')
    text = f"{desc} {title} {model}"

    flags = []
    for regex, label in _RED_FLAG_RES:
        m = regex.search(text)
        if m:
            flags.append((label, m.group(0)))

    # Groupset "Other" with no description — likely frameset/module
    gs = bike.get('groupset', '')
    if gs and gs.lower().strip() == 'other' and not desc.strip():
        flags.append(('LIKELY_FRAMESET', 'Groupset: Other, no description'))

    return flags


# --- Mixed groupset detection ---

_BRAND_RE = re.compile(r'\b(shimano|sram|campagnolo)\b', re.IGNORECASE)
_TIER_MAP = {
    'shimano': ['claris', 'sora', 'tiagra', '105', 'grx', 'ultegra', 'dura-ace', 'dura ace'],
    'sram': ['apex', 'rival', 'force', 'red'],
    'campagnolo': ['centaur', 'chorus', 'super record', 'record', 'ekar'],
}


def detect_mixed_groupset(bike):
    """Detect if a bike has mixed groupset brands or tiers.

    Checks rear_derailleur, front_derailleur, crankset, brakes from components.
    Returns (is_mixed: bool, description: str|None).
    """
    comps = bike.get('components', {})
    if not comps:
        return False, None

    check_keys = ['rear_derailleur', 'front_derailleur', 'crankset', 'brakes']
    brands_found = {}
    tiers_found = {}

    for key in check_keys:
        val = comps.get(key, '')
        if not val or val.lower() == 'no':
            continue
        val_lower = val.lower()
        m = _BRAND_RE.search(val_lower)
        if m:
            brand = m.group(1).lower()
            brands_found[key] = brand
            # Find tier within brand
            for tier in _TIER_MAP.get(brand, []):
                if tier in val_lower:
                    tiers_found[key] = (brand, tier)
                    break

    if len(brands_found) < 2:
        return False, None

    # Check mixed brands
    unique_brands = set(brands_found.values())
    if len(unique_brands) > 1:
        parts = [f"{k.replace('_', ' ')}: {brands_found[k]}" for k in sorted(brands_found)]
        return True, f"Mixed brands — {', '.join(parts)}"

    # Check mixed tiers (same brand, different tier levels)
    if len(tiers_found) >= 2:
        unique_tiers = set(t[1] for t in tiers_found.values())
        if len(unique_tiers) > 1:
            parts = [f"{k.replace('_', ' ')}: {tiers_found[k][1]}" for k in sorted(tiers_found)]
            return True, f"Mixed tiers — {', '.join(parts)}"

    return False, None


# --- Bike type classification ---

BIKE_TYPE_PATTERNS = {
    'gravel': [
        'terra', 'palta', 'topstone', 'checkpoint', 'grizl', 'grail',
        'diverge', 'silex', 'kanzo', 'jena', 'exploro', 'breed', 'ruut',
        'revolt', 'crosshill', 'mylc', 'west ', 'rave sl', 'silk', 'adlar',
        'aspero', 'warbird', 'dusty', 'solo carbon', 'atlas', 'x-road',
    ],
    'cx': [
        'inflite', 'rcx ', 'tcx ', 'cross race', 'cyclocross', 'crux',
    ],
    'endurance': [
        'defy', 'endurace', 'synapse', 'domane', 'fenix', 'roubaix',
        'paralane', 'infinito', 'roadmachine', 'scultura endurance',
    ],
    'aero': [
        'aeroad', 'propel', 'madone', 'venge', 'foil', 'noah', 'reacto',
        'systemsix', 'strada',
    ],
    'race': [
        'tcr', 'orca', 'emonda', 'tarmac', 'aethos', 'izalco', 'helium',
        'addict', 'teammachine', 'oltre', 'dogma', 'colnago',
        'scultura', 'supersix',
    ],
}


def classify_bike_type(bike):
    """Classify bike as gravel/cx/endurance/aero/race/unknown."""
    cat = (bike.get('bike_category') or '').lower()
    model = (bike.get('model') or '').lower()
    url = (bike.get('url') or '').lower()
    text = f"{cat} {model} {url}"

    # Category-based override
    if 'rower gravel' in cat:
        return 'gravel'

    # Pattern matching — first match wins (order matters: gravel > cx > endurance > aero > race)
    for bike_type, keywords in BIKE_TYPE_PATTERNS.items():
        if any(kw in text for kw in keywords):
            return bike_type

    if 'rower szosowy' in cat or 'road' in cat:
        return 'road'

    return 'unknown'


# --- Extras detection ---

POWER_METER_PATTERNS = re.compile(
    r'power\s*met|pomiar\s*mocy|misuratore\s*di\s*potenza|potenci[oó]metro|'
    r'puissance|leistungsmess|quarq|stages|4iiii|favero|assioma|'
    r'power2max|srm|rotor\s*inpower|shimano.*power|giant.*power',
    re.IGNORECASE
)

CARBON_WHEEL_TIERS = {
    'premium': (4, re.compile(r'zipp\s*3|zipp\s*4|zipp\s*firecrest|roval\s*(?:rapide|alpinist|clx)|'
                              r'enve|lightweight|campagnolo\s*bora|dura.ace\s*c|bontrager\s*aeolus\s*(?:rsl|pro)', re.IGNORECASE)),
    'mid': (2, re.compile(r'vision\s*(?:metron|c3|c4|wind)|fulcrum\s*(?:wind|speed|racing\s*zero)|'
                          r'campagnolo\s*levante|giant\s*(?:slr|cxr)|oquo|dt\s*swiss\s*(?:arc|erc|grc)\s*1[42]|'
                          r'mavic\s*cosmic\s*(?:slr|pro|ultimate)', re.IGNORECASE)),
    'basic': (1, re.compile(r'carbon|carbonio|carbone|karbonowe', re.IGNORECASE)),
}

MULTI_WHEELSET_RE = re.compile(
    r'(?:2|two|dos|due|zwei|dwa)\s*(?:set|juego|paia|paar|komplet|wheelset|ruote|roues|koła)|'
    r'(?:wheelset|ruote|roues|koła).*(?:wheelset|ruote|roues|koła)',
    re.IGNORECASE
)


def detect_extras(bike):
    """Detect valuable extras: power meter, carbon wheel tier, multiple wheelsets."""
    desc = bike.get('seller_description', '')
    groupset = bike.get('groupset', '')
    wheel_model = bike.get('wheel_model', '')
    wheel_type = bike.get('wheel_type', '')
    comps = bike.get('components', {})
    text = f"{desc} {groupset} {wheel_model} {comps.get('crankset', '')} {comps.get('wheels', '')}"

    extras = {}

    # Power meter
    if POWER_METER_PATTERNS.search(text):
        extras['power_meter'] = True

    # Carbon wheel tier
    if wheel_type and 'carbon' in wheel_type.lower():
        wheel_text = f"{wheel_model} {desc}"
        for tier_name, (bonus, regex) in CARBON_WHEEL_TIERS.items():
            if tier_name == 'basic':
                continue  # only match if premium/mid didn't match
            if regex.search(wheel_text):
                extras['carbon_wheel_tier'] = tier_name
                extras['carbon_wheel_bonus'] = bonus
                break
        if 'carbon_wheel_tier' not in extras:
            extras['carbon_wheel_tier'] = 'basic'
            extras['carbon_wheel_bonus'] = 1

    # Multiple wheelsets
    if MULTI_WHEELSET_RE.search(desc) or ('+' in wheel_model if wheel_model else False):
        extras['multi_wheelset'] = True

    return extras


# --- Description condition signals ---

_POSITIVE_CONDITION_RE = re.compile(
    r'keinerlei\s*kratzer|zero\s*scratch|no\s*scratch|sin\s*ara[ñn]az|'
    r'nessun\s*(?:segno|graffio)|aucune?\s*rayure|bez\s*rys|'
    r'(?:perfect|pristine|immaculate|impeccable|idealn|perfett)',
    re.IGNORECASE
)
_SERVICED_RE = re.compile(
    r'serviced|serwis|przegląd|wartung|revisione|révisé|overhauled|revisionat',
    re.IGNORECASE
)
_BROKEN_RE = re.compile(
    r'no funciona|doesn.t work|nie działa|kaputt|broken|roto|defekt',
    re.IGNORECASE
)
_CRASH_RE = re.compile(
    r'wypadek|crash|upadek|sturz|incidente|accident|kolizj',
    re.IGNORECASE
)
_LOW_MILEAGE_RE = re.compile(
    r'(?:under|unter|menos|mniej|meno)\s*(?:di\s*)?(\d+)\s*km|'
    r'(\d+)\s*km.*(?:only|solo|tylko|seulement|nur)',
    re.IGNORECASE
)


def description_condition_modifier(bike):
    """Analyze description for condition signals. Returns adjustment to condition score."""
    desc = bike.get('seller_description', '')
    if not desc:
        return 0.0

    modifier = 0.0

    if _POSITIVE_CONDITION_RE.search(desc):
        modifier += 0.10
    if _SERVICED_RE.search(desc):
        modifier += 0.05
    if _BROKEN_RE.search(desc):
        modifier -= 0.40  # severe penalty
    if _CRASH_RE.search(desc):
        modifier -= 0.15

    # Low mileage bonus
    m = _LOW_MILEAGE_RE.search(desc)
    if m:
        km = int(m.group(1) or m.group(2))
        if km <= 500:
            modifier += 0.10
        elif km <= 1000:
            modifier += 0.05

    return modifier


# --- Incomplete bike detection ---

INCOMPLETE_PATTERNS = [
    r'bez k[oó][łl]', r'without wheels', r'sans (?:les )?roues',
    r'senza ruote', r'sin ruedas', r'ohne r[äa]der',
    r'no wheels', r'wheels not included',
    r'non fornisco.*ruote', r'frame only', r'tylko rama',
    r'solo telaio', r'cadre seul',
]
_INCOMPLETE_RE = re.compile('|'.join(INCOMPLETE_PATTERNS), re.IGNORECASE)


def is_incomplete_bike(bike):
    """Detect if a bike listing is missing wheels or is a partial bike."""
    if bike.get('wheels_included') is False:
        return True
    desc = bike.get('seller_description', '')
    title = bike.get('page_title', '')
    text = f"{desc} {title}"
    if _INCOMPLETE_RE.search(text):
        return True
    comps = bike.get('components', {})
    no_count = sum(1 for v in comps.values() if v.lower() == 'no')
    if no_count >= 2:
        return True
    return False


# --- Frameset detection ---

FRAMESET_KEYWORDS = [
    'frameset', 'frame set', 'frame only', 'frame kit',
    'kit telaio', 'kit cadre', 'telaio', 'cadre',
    'rama ', 'zestaw ram',
]


def is_frameset(bike):
    """Detect if a listing is a frameset rather than a complete bike."""
    text = ' '.join([
        bike.get('model', ''),
        bike.get('brand', ''),
        bike.get('url', ''),
    ]).lower()
    if any(kw in text for kw in FRAMESET_KEYWORDS):
        return True
    model = (bike.get('model') or '').strip().lower()
    if model == 'frame':
        return True
    return False


# --- MSRP anomaly detection ---

def _is_msrp_anomaly(msrp, price, groupset_str):
    """Detect if MSRP is unrealistically high for the groupset tier.

    Uses expected MSRP ranges per groupset tier. If MSRP exceeds
    the max expected by 2x+, it's flagged as anomalous.
    """
    if not msrp or msrp <= 0:
        return False

    # Expected max new retail price for each tier (in local currency)
    MAX_MSRP_BY_TIER = {
        'shimano 105': 20000,
        'shimano grx': 22000,
        'shimano ultegra': 35000,
        'shimano dura-ace': 55000,
        'sram apex': 16000,
        'sram rival': 25000,
        'sram force': 38000,
        'sram red': 55000,
        'campagnolo ekar': 30000,
        'campagnolo super record': 55000,
    }

    if not groupset_str:
        return msrp > 50000  # fallback

    gs_lower = groupset_str.lower()
    for tier, max_expected in MAX_MSRP_BY_TIER.items():
        if tier in gs_lower:
            return msrp > max_expected * 1.5
    return False


# --- Seller trust ---

def _parse_last_active_days(raw):
    """Convert seller last active text to float days.

    Handles Polish/English: "4h temu", "2 dni temu", "13 days ago", "1 min ago".
    Returns None if unparseable.
    """
    if not raw:
        return None
    raw = raw.lower().strip()
    # Minutes
    m = re.search(r'(\d+)\s*(?:min|minut)', raw)
    if m:
        return int(m.group(1)) / 1440.0
    # Hours
    m = re.search(r'(\d+)\s*(?:h|godz|hour)', raw)
    if m:
        return int(m.group(1)) / 24.0
    # Days
    m = re.search(r'(\d+)\s*(?:d|dni|day|tag)', raw)
    if m:
        return float(m.group(1))
    # Weeks
    m = re.search(r'(\d+)\s*(?:w|tyg|week|woch)', raw)
    if m:
        return float(m.group(1)) * 7
    # Months
    m = re.search(r'(\d+)\s*(?:mies|month|monat)', raw)
    if m:
        return float(m.group(1)) * 30
    return None


def _threshold_score(value, thresholds):
    """Map a numeric value through threshold tiers. Returns score or None."""
    for cutoff, score in thresholds:
        if value <= cutoff:
            return score
    return thresholds[-1][1]


# (field, weight, thresholds as [(max_value, score), ...])
_TRUST_SIGNALS = [
    ('photo_count',       0.25, [(3, 0.2), (6, 0.5), (10, 0.8), (float('inf'), 1.0)]),
    ('seller_reviews',    0.25, [(0, 0.3), (5, 0.6), (15, 0.8), (float('inf'), 1.0)]),
    ('_desc_len',         0.15, [(49, 0.2), (199, 0.5), (float('inf'), 0.8)]),
    ('_active_days',      0.20, [(0.99, 1.0), (7, 0.7), (float('inf'), 0.3)]),
]


def listing_trust_score(bike):
    """Calculate listing trust multiplier (0.90-1.08) from multiple signals.

    Uses photo count, seller reviews, receipt, description length, and
    seller last-active recency. Missing fields are skipped.
    Falls back to 0.97 if no signals available.
    """
    # Pre-compute derived values
    values = {}
    if bike.get('photo_count') is not None:
        values['photo_count'] = bike['photo_count']
    reviews = bike.get('seller_reviews')
    if reviews is not None:
        try:
            values['seller_reviews'] = int(reviews)
        except (ValueError, TypeError):
            values['seller_reviews'] = 0
    desc = bike.get('seller_description', '')
    if desc:
        values['_desc_len'] = len(desc)
    active_raw = bike.get('seller_last_active')
    if active_raw:
        days = _parse_last_active_days(active_raw)
        if days is not None:
            values['_active_days'] = days

    signals = []
    for field, weight, thresholds in _TRUST_SIGNALS:
        if field in values:
            signals.append((_threshold_score(values[field], thresholds), weight))

    # Receipt — binary, not threshold-based
    receipt = bike.get('receipt_available')
    if receipt is not None:
        signals.append((1.0 if receipt else 0.5, 0.15))

    if not signals:
        return 0.97

    total_weight = sum(w for _, w in signals)
    weighted_avg = sum(s * w for s, w in signals) / total_weight

    # Map 0-1 average to 0.90-1.08 multiplier range
    return 0.90 + weighted_avg * 0.18


# --- Market price check ---

_MARKET_PRICES = None
_MARKET_PRICES_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "market_prices.json")


def _load_market_prices():
    """Load and cache market price reference data."""
    global _MARKET_PRICES
    if _MARKET_PRICES is not None:
        return _MARKET_PRICES
    if os.path.exists(_MARKET_PRICES_FILE):
        with open(_MARKET_PRICES_FILE, 'r') as f:
            _MARKET_PRICES = json.load(f)
    else:
        _MARKET_PRICES = {}
    return _MARKET_PRICES


def check_market_price(bike):
    """Match bike against known new prices. Returns (new_price_eur, is_bad_deal) or (None, False)."""
    prices = _load_market_prices()
    if not prices:
        return None, False

    brand = (bike.get('brand') or '').lower()
    model = (bike.get('model') or '').lower()
    bike_text = f"{brand} {model}"

    for pattern, new_price_eur in prices.items():
        if pattern.lower() in bike_text:
            price_eur = bike.get('price_eur')
            if price_eur and price_eur > new_price_eur * 0.85:
                return new_price_eur, True
            return new_price_eur, False

    return None, False


# --- Scoring tables ---

# Groupset base tiers: (mechanical_score, electronic_score)
# Groupset base tiers: (mechanical_score, electronic_score)
# Electronic scores boosted significantly — wireless/electronic shifting
# is a major value driver in the used gravel market. A Rival AXS wireless
# should outscore mechanical Ultegra because the shifting experience and
# resale value are fundamentally better.
GROUPSET_BASE_MAP = {
    "shimano claris":           (0.10, 0.20),
    "shimano sora":             (0.15, 0.25),
    "shimano tiagra":           (0.25, 0.35),
    "shimano 105":              (0.40, 0.70),
    "shimano grx":              (0.45, 0.75),
    "shimano ultegra":          (0.55, 0.85),
    "shimano dura-ace":         (0.70, 0.95),
    "sram apex":                (0.20, 0.55),
    "sram rival":               (0.40, 0.70),
    "sram force":               (0.55, 0.85),
    "sram red":                 (0.70, 0.95),
    "sram xplr":                (0.45, 0.70),
    "campagnolo centaur":       (0.35, 0.45),
    "campagnolo chorus":        (0.55, 0.65),
    "campagnolo record":        (0.70, 0.85),
    "campagnolo super record":  (0.85, 0.98),
    "campagnolo ekar":          (0.65, 0.75),
    "wheeltop eds":             (0.30, 0.30),
    "microshift":               (0.10, 0.10),
    "sram gx eagle":            (0.40, 0.65),
    "sram x0 eagle":            (0.50, 0.75),
    "sram xx1 eagle":           (0.60, 0.85),
    "l-twoo":                   (0.10, 0.10),
}

ELECTRONIC_MARKERS = {'di2', 'etap', 'axs', 'electronic', 'wireless', 'eps'}

FRAME_MATERIAL_SCORES = {
    "carbon": 1.0,
    "titanium": 0.85,
    "steel": 0.55,
    "aluminum": 0.45,
    "aluminium": 0.45,
    "alloy": 0.45,
}

WHEEL_TYPE_SCORES = {
    "carbon": 1.0,
    "alloy": 0.35,
}

# Named wheel model scores — overrides generic type score when matched.
# Scored by retail value, weight, and gravel-specific design.
WHEEL_MODEL_SCORES = {
    # Premium carbon (€1,500+)
    'zipp 303': 0.95, 'zipp 353': 0.95, 'zipp firecrest': 0.95,
    'roval rapide': 0.95, 'roval alpinist': 0.90, 'roval clx': 0.90,
    'enve': 0.95, 'lightweight': 0.95,
    'dt swiss grc 1400': 0.95, 'dt swiss erc 1400': 0.90,
    'dt swiss crc 1400': 0.90,
    'campagnolo bora': 0.95, 'campagnolo shamal': 0.85,
    'bontrager aeolus rsl': 0.95,
    'mavic cosmic slr': 0.90, 'mavic cosmic ultimate': 0.95,
    # Mid carbon (€800-1,500)
    'bontrager aeolus pro': 0.80, 'bontrager aeolus elite': 0.75,
    'giant slr': 0.80, 'giant cxr': 0.80,
    'fulcrum rapid red carbon': 0.75, 'fulcrum wind': 0.80,
    'dt swiss grc 1600': 0.75, 'dt swiss erc 1600': 0.75,
    'dt swiss crc 1600': 0.75,
    'mavic cosmic sl': 0.80, 'mavic cosmic pro': 0.75,
    'vision metron': 0.80, 'oquo': 0.75,
    'newmen advanced': 0.75, 'scope': 0.70,
    'csc carbon': 0.70, 'elitewheels': 0.70,
    # Good alloy (€400-800)
    'dt swiss er 1600': 0.60, 'dt swiss gr 1600': 0.60,
    'dt swiss g 1800': 0.50, 'dt swiss er 1800': 0.50,
    'dt swiss p 1800': 0.45, 'dt swiss e 1800': 0.50,
    'fulcrum rapid red 500': 0.50, 'fulcrum rapid red 900': 0.45,
    'fulcrum racing 800': 0.40, 'fulcrum racing 600': 0.35,
    'mavic allroad': 0.50, 'mavic ksyrium': 0.55,
    'bontrager paradigm': 0.45, 'syncros capital': 0.45,
    'giant p-r2': 0.40, 'giant p-x2': 0.40,
    'vision team': 0.35,
}

CONDITION_SCORES = {
    "new": 1.0,
    "like new": 1.0,
    "fabrycznie nowy": 1.0,
    "nowy": 1.0,
    "very good": 0.75,
    "good": 0.5,
    "fair": 0.25,
    "acceptable": 0.15,
}



def get_groupset_score(groupset_str):
    """Match groupset string to a tier score."""
    if not groupset_str:
        return 0.4

    gs_lower = groupset_str.lower().strip()
    is_electronic = any(marker in gs_lower for marker in ELECTRONIC_MARKERS)

    best_key = None
    best_len = 0
    for key in GROUPSET_BASE_MAP:
        if key in gs_lower or gs_lower in key:
            if len(key) > best_len:
                best_key = key
                best_len = len(key)

    if best_key:
        mech, elec = GROUPSET_BASE_MAP[best_key]
        return elec if is_electronic else mech

    return 0.4


def get_condition_score(condition_str):
    """Map condition label to score."""
    if not condition_str:
        return 0.5

    cond_lower = condition_str.lower().strip()
    for key, score in CONDITION_SCORES.items():
        if key in cond_lower:
            return score
    return 0.5


def get_frame_score(frame_str):
    """Map frame material to score."""
    if not frame_str:
        return 0.5

    f_lower = frame_str.lower().strip()
    for key, score in FRAME_MATERIAL_SCORES.items():
        if key in f_lower:
            return score
    return 0.5


def get_wheel_score(bike):
    """Score wheels using model name matching first, then type fallback.

    Checks wheel_model, components.wheels, and wheel_type in that order.
    Model-based scoring captures the massive value difference between
    DT Swiss GRC 1400 carbon (€2,000) and generic alloy (€200).
    """
    # Build combined wheel text from all sources
    wheel_model = (bike.get('wheel_model') or '').lower().strip()
    wheel_type = (bike.get('wheel_type') or '').lower().strip()
    comps = bike.get('components', {})
    comp_wheels = (comps.get('wheels') or '').lower().strip()
    wheel_text = f"{wheel_model} {comp_wheels}"

    # Try model-based scoring first (most accurate)
    best_score = None
    best_len = 0
    for model_key, score in WHEEL_MODEL_SCORES.items():
        if model_key in wheel_text:
            if len(model_key) > best_len:
                best_score = score
                best_len = len(model_key)

    if best_score is not None:
        return best_score

    # Fallback to type-based scoring
    for type_text in [wheel_type, wheel_model, comp_wheels]:
        for key, score in WHEEL_TYPE_SCORES.items():
            if key in type_text:
                return score

    return 0.35


def _msrp_confidence(msrp, price):
    """Compute trust in MSRP value based on msrp/price ratio."""
    if not msrp or msrp <= 0:
        return 0.0

    ratio = msrp / price
    if ratio <= 2.5:
        return 1.0
    elif ratio <= 4.0:
        return 1.0 - (ratio - 2.5) / 1.5
    return 0.0


def score_bike(bike):
    """Calculate value score (0-100) using weighted geometric mean.

    Three independent axes + post-score multipliers + additive bonuses:
      - Quality  (exponent 0.40): groupset 50% + frame 30% + wheels 20%
      - Deal     (exponent 0.35): MSRP discount normalized 15%-60%
      - Freshness(exponent 0.25): condition 75% + year 25%
      - Location multiplier (post-score)
      - Seller trust multiplier (post-score)
      - Description condition modifier (adjusts condition before scoring)
      - Extras bonus (additive: power meter, carbon wheel tier, multi-wheelset)
    """
    bike['is_frameset'] = is_frameset(bike)
    bike['bike_type'] = classify_bike_type(bike)
    bike['red_flags'] = detect_red_flags(bike)
    bike['extras'] = detect_extras(bike)
    mixed, mixed_desc = detect_mixed_groupset(bike)
    bike['mixed_groupset'] = mixed
    bike['mixed_groupset_desc'] = mixed_desc

    # --- Quality axis ---
    groupset_score = get_groupset_score(bike.get('groupset'))
    frame_score = get_frame_score(bike.get('frame_material'))
    wheel_score = get_wheel_score(bike)

    # GRX bonus for gravel/CX bikes — GRX is the purpose-built gravel groupset
    # (wider range, clutch RD, off-road optimized). On gravel bikes it should
    # score closer to Ultegra, not below it.
    gs_lower = (bike.get('groupset') or '').lower()
    if 'grx' in gs_lower and bike.get('bike_type') in ('gravel', 'cx'):
        groupset_score = min(1.0, groupset_score + 0.10)

    quality = groupset_score * 0.45 + frame_score * 0.25 + wheel_score * 0.30

    # --- Deal axis ---
    # MSRP-based deal scoring removed — buycycle MSRPs are frequently inflated
    # and unreliable. Deal score is now neutral (0.5) for all bikes.
    # Real value assessment happens manually via market price research.
    msrp = bike.get('msrp')
    price = bike['price']
    discount_pct = (msrp - price) / msrp if msrp and msrp > 0 else None
    deal = 0.5
    bike['msrp_anomaly'] = False

    # --- Freshness axis ---
    condition_score = get_condition_score(bike.get('condition'))
    # Apply description condition modifier
    desc_modifier = description_condition_modifier(bike)
    condition_score = max(0.1, min(1.0, condition_score + desc_modifier))

    year = bike.get('year') or 2024
    # Flattened year scoring — 2022-2023 bikes with same components are
    # mechanically identical to 2024. Small penalty for age, not a death sentence.
    YEAR_SCORES = {2026: 1.0, 2025: 0.90, 2024: 0.80, 2023: 0.70, 2022: 0.60}
    year_score = YEAR_SCORES.get(year, 0.50 if year < 2022 else 1.0)
    freshness = condition_score * 0.85 + year_score * 0.15

    # --- Weighted geometric mean with floors ---
    # Rebalanced: Quality dominates (60%) since deal score is now neutral.
    # Freshness (condition + year) still matters (40%).
    q = max(quality, 0.10)
    f = max(freshness, 0.15)
    value_score = (q ** 0.60) * (f ** 0.40) * 100

    # Listing trust — compute for display but don't multiply into score
    trust_factor = listing_trust_score(bike)

    # Extras bonus (additive)
    extras = bike['extras']
    extras_bonus = 0
    if extras.get('power_meter'):
        extras_bonus += 3
    extras_bonus += extras.get('carbon_wheel_bonus', 0)
    if extras.get('multi_wheelset'):
        extras_bonus += 5
    value_score += extras_bonus

    # Market price check
    market_price_eur, market_bad_deal = check_market_price(bike)
    bike['market_price_eur'] = market_price_eur
    bike['market_bad_deal'] = market_bad_deal

    bike['value_score'] = round(value_score, 1)
    bike['trust_factor'] = round(trust_factor, 3)
    bike['extras_bonus'] = extras_bonus
    bike['quality_score'] = round(quality, 3)
    bike['deal_score'] = round(deal, 3)
    bike['freshness_score'] = round(freshness, 3)
    bike['desc_condition_mod'] = round(desc_modifier, 2)
    bike['discount_pct'] = round(discount_pct * 100, 1) if discount_pct is not None else None
    return bike


def analyze(bikes, top_n=5, bike_type=None):
    """Score and return top N bikes by value.

    Excludes framesets, incomplete bikes, and red-flagged listings.
    Optionally filters by bike_type (gravel, road, endurance, aero, race, cx).
    """
    print(f"Scoring {len(bikes)} bikes")
    scored = [score_bike(b) for b in bikes]

    for b in scored:
        b['is_incomplete'] = is_incomplete_bike(b)

    framesets = sum(1 for b in scored if b.get('is_frameset'))
    incomplete = sum(1 for b in scored if b.get('is_incomplete') and not b.get('is_frameset'))
    red_flagged = sum(1 for b in scored if b.get('red_flags') and not b.get('is_frameset') and not b.get('is_incomplete'))
    msrp_anomalies = sum(1 for b in scored if b.get('msrp_anomaly'))

    if framesets:
        print(f"  Excluded {framesets} framesets")
    if incomplete:
        print(f"  Excluded {incomplete} incomplete bikes (missing wheels etc.)")
    if red_flagged:
        print(f"  Flagged {red_flagged} bikes with red flags")
    if msrp_anomalies:
        print(f"  Flagged {msrp_anomalies} bikes with suspicious MSRP")

    complete = [b for b in scored if not b.get('is_frameset') and not b.get('is_incomplete')]

    # Exclude bikes with severe red flags (broken parts, fake brand)
    severe_flags = {'BROKEN_PART', 'FAKE_BRAND'}
    before = len(complete)
    complete = [b for b in complete if not any(f[0] in severe_flags for f in b.get('red_flags', []))]
    excluded_severe = before - len(complete)
    if excluded_severe:
        print(f"  Excluded {excluded_severe} bikes with severe red flags (broken/fake)")

    # Filter by bike type
    if bike_type:
        types = [t.strip() for t in bike_type.split(',')]
        before = len(complete)
        complete = [b for b in complete if b.get('bike_type') in types]
        print(f"  Filtered to {len(complete)} {bike_type} bikes (from {before})")

    complete.sort(key=lambda b: b['value_score'], reverse=True)
    return complete[:top_n]
