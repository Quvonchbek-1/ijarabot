"""OLX.uz e'lonlarini olish, filtrlash va post matnini tayyorlash."""

import html
import logging
import os
import re

import aiohttp

log = logging.getLogger("olx")


def env(name, default=""):
    """Bo'sh qoldirilgan o'zgaruvchi ham default qiymatni oladi."""
    return os.environ.get(name, "").strip() or default


CATEGORY_ID = env("CATEGORY_ID", "1147")
REGION_ID = env("REGION_ID", "5")
CITY_ID = env("CITY_ID")
DISTRICT_ID = env("DISTRICT_ID")
LIMIT = int(env("LIMIT", "50"))
MIN_PRICE_USD = float(env("MIN_PRICE", "50"))
MAX_PRICE_USD = float(env("MAX_PRICE", "5000"))
ADMIN_NAME = env("ADMIN_NAME", "Quvonchbek")
TELEGRAM_CONTACT = env("TELEGRAM_CONTACT", "@Goring3")

BASE = "https://www.olx.uz/api/v1/offers/"
# Bot o'zini ochiq tanishtiradi, brauzer bo'lib ko'rinmaydi.
HEADERS = {
    "User-Agent": "ijarabot/2.0 (+https://github.com/Quvonchbek-1/ijarabot)",
    "Accept": "application/json",
}


class OlxBlocked(Exception):
    """OLX so'rovni rad etdi (403/429)."""


async def fetch_offers(session):
    """Har siklda bitta so'rov. 403/429 bo'lsa qayta urinmaydi, OlxBlocked beradi."""
    params = {"offset": 0, "limit": LIMIT, "sort_by": "created_at:desc"}
    for key, value in (("category_id", CATEGORY_ID), ("region_id", REGION_ID),
                       ("city_id", CITY_ID), ("district_id", DISTRICT_ID)):
        if value:
            params[key] = value
    async with session.get(BASE, params=params, headers=HEADERS,
                           timeout=aiohttp.ClientTimeout(total=30)) as res:
        if res.status in (403, 429):
            raise OlxBlocked(f"OLX status {res.status}")
        res.raise_for_status()
        data = await res.json(content_type=None)
    offers = data.get("data") or []
    log.info("OLX'dan olingan e'lonlar: %d", len(offers))
    return offers


# --------------------------------------------------------------- FILTRLAR ---

DAILY_PATTERNS = [
    r"sutka", r"сутк", r"посуточ", r"\bkunlik\b", r"kunbay",
    r"soatlik", r"soatiga", r"\bчас(?:ов|а)?\b", r"\bночь\b", r"\bkecha(?:ga|lik)\b",
]
SALE_PATTERNS = [r"sotiladi", r"sotuvga", r"продаю", r"продает", r"продажа", r"срочно продам"]
RENT_PATTERNS = [r"ijara", r"ijaraga", r"arenda", r"аренд", r"сда(?:ется|ю|м)", r"beriladi", r"снять"]
NON_HOUSING_PATTERNS = [
    r"\bofis\b", r"\bофис", r"\bombor\b", r"\bсклад", r"noturar", r"нежил",
    r"\bмагазин\b", r"\bdo'kon\b", r"\bуслуг", r"\bhovli\b.*sotil",
]

# (regex, e'londagi nomi)
AMENITIES = [
    (r"kir yuvish|стиральн|стирал|kir mashina", "Kir yuvish mashinasi"),
    (r"kotyol|kotel|котел|котёл", "Kotyol"),
    (r"muzlatkich|холодильник", "Muzlatkich"),
    (r"gaz plita|газов\w* плит|плита|gaz", "Gaz plita"),
    (r"kondits|кондиц", "Konditsioner"),
    (r"televizor|телевизор", "Televizor"),
    (r"wi-?fi|internet|интернет", "Internet"),
]


def matches(patterns, text):
    for p in patterns:
        if re.search(p, text, flags=re.IGNORECASE):
            return p
    return None



# ------------------------------------------------------------------ PARSE ---

def get_category_id(item):
    cat = item.get("category")
    if isinstance(cat, dict) and cat.get("id"):
        return str(cat.get("id"))
    if item.get("category_id"):
        return str(item.get("category_id"))
    return ""


def get_location(item):
    loc = item.get("location") or {}
    if not isinstance(loc, dict):
        return "", "", ""
    city = (loc.get("city") or {}).get("name", "")
    region = (loc.get("region") or {}).get("name", "")
    district = (loc.get("district") or {}).get("name", "")
    return city, region, district


def get_price(item):
    price = item.get("price")
    if isinstance(price, dict) and price.get("value"):
        return float(price["value"]), price.get("currency", "")
    for p in item.get("params", []) or []:
        if p.get("key") == "price":
            val = p.get("value") or {}
            if isinstance(val, dict) and val.get("value"):
                return float(val["value"]), val.get("currency", "")
            label = val.get("label") if isinstance(val, dict) else None
            if label:
                num = re.sub(r"[^\d]", "", label)
                if num:
                    return float(num), ""
    return 0.0, ""


def format_price(value, currency):
    if not value:
        return "Kelishiladi"
    if currency.upper() in ("USD", "$"):
        return f"{int(value)}$"
    return f"{int(value):,} so'm".replace(",", " ")


def build_text(item):
    title = item.get("title", "") or ""
    desc = item.get("description", "") or ""
    desc = re.sub(r"<[^>]+>", " ", desc)
    return f"{title}\n{desc}"


def param_value(item, *keys):
    """OLX params ichidan kerakli qiymatni (raqam yoki label) oladi."""
    for p in item.get("params", []) or []:
        if p.get("key") in keys:
            v = p.get("value")
            if isinstance(v, dict):
                return str(v.get("key") or v.get("label") or v.get("value") or "")
            if v is not None:
                return str(v)
    return ""


def first_number(s):
    m = re.search(r"\d+(?:[.,]\d+)?", s or "")
    return m.group(0).replace(",", ".") if m else ""


# ---------------------------------------------------------------- FILTRLASH -

def is_valid(item, item_id):
    text = build_text(item)

    cat_id = get_category_id(item)
    if CATEGORY_ID and cat_id and cat_id != str(CATEGORY_ID):
        log.info("RAD [%s]: boshqa kategoriya (%s)", item_id, cat_id)
        return False

    city, region, district = get_location(item)
    loc_full = f"{city} {region} {district}".lower()
    if loc_full.strip() and not re.search(r"toshkent|ташкент|tashkent", loc_full):
        log.info("RAD [%s]: Toshkent emas -> %s", item_id, loc_full.strip())
        return False

    hit = matches(DAILY_PATTERNS, text)
    if hit:
        log.info("RAD [%s]: sutkalik ijara -> %s", item_id, hit)
        return False

    hit = matches(NON_HOUSING_PATTERNS, text)
    if hit:
        log.info("RAD [%s]: noturar joy -> %s", item_id, hit)
        return False

    if matches(SALE_PATTERNS, text) and not matches(RENT_PATTERNS, text):
        log.info("RAD [%s]: sotuv e'loni", item_id)
        return False

    value, currency = get_price(item)
    if currency.upper() in ("USD", "$") and value:
        if value < MIN_PRICE_USD or value > MAX_PRICE_USD:
            log.info("RAD [%s]: narx oraliqdan tashqari -> %s %s", item_id, value, currency)
            return False

    return True


# ------------------------------------------------------------------ POST ----

def build_caption(post_no, item, district, price_str):
    text = build_text(item)
    low = text.lower()

    rooms = first_number(param_value(item, "number_of_rooms", "rooms"))
    if not rooms:
        m = re.search(r"(\d)\s*[- ]?\s*(?:xona|комн|ком\b)", low)
        rooms = m.group(1) if m else ""

    area = first_number(param_value(item, "total_area", "area", "square"))
    if not area:
        m = re.search(r"(\d{2,3})\s*(?:m2|m²|м2|м²|kv\.?\s*m|кв\.?\s*м)", low)
        area = m.group(1) if m else ""

    floor = first_number(param_value(item, "floor"))
    total_floors = first_number(param_value(item, "total_floors", "floors"))
    if not floor:
        m = re.search(r"(\d{1,2})\s*[-/]?\s*(?:qavat|этаж)", low)
        floor = m.group(1) if m else ""
    if not total_floors:
        m = re.search(r"(\d{1,2})\s*(?:qavatli|этажн)", low)
        total_floors = m.group(1) if m else ""

    head = "🔥 <b>TEZKOR IJARAGA"
    head += f" | {html.escape(rooms)} XONALI KVARTIRA" if rooms else " | KVARTIRA"
    head += "</b> 🔥"

    tags = ["#Kvartira_Ijara"]
    if district:
        tags.append("#" + re.sub(r"[^\w]", "", district))

    lines = [head, " ".join(tags), "", f"#{post_no}", ""]

    lines.append(f"📍 {html.escape(district)} tumani" if district else "📍 Toshkent")
    if rooms:
        lines.append(f"🛏 {html.escape(rooms)} xonali")
    if area:
        lines.append(f"📐 {html.escape(area)} m²")
    if floor:
        fl = f"🏢 {html.escape(floor)}-qavat"
        if total_floors:
            fl += f" | {html.escape(total_floors)} qavatli bino"
        lines.append(fl)
    if re.search(r"\blift\b|лифт", low):
        lines.append("🛗 Lift mavjud")
    if re.search(r"mebel|мебел", low) and not re.search(r"mebelsiz|без мебел", low):
        lines.append("🛋 Mebelli")

    found = [name for rx, name in AMENITIES if re.search(rx, low)]
    if found:
        lines += ["", "✅ Ichida mavjud:"] + [f"• {n}" for n in found]

    lines += [
        "",
        f"💵 Narx: {html.escape(price_str)}",
        "",
        "📞 Aloqa: pastdagi tugma orqali, OLX'dagi e'londa",
        "",
        f"🧑‍💻 Kanal admini: {html.escape(ADMIN_NAME)}",
        html.escape(TELEGRAM_CONTACT),
    ]
    return "\n".join(lines)


def extract_photos(item):
    urls = []
    for p in item.get("photos", []) or []:
        link = p.get("link") or ""
        if link:
            urls.append(link.replace("{width}", "1000").replace("{height}", "750"))
    return urls
