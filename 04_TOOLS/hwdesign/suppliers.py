"""Supplier catalogue data for the component database: LCSC first.

The engineer chooses parts on LCSC, then Mouser and DigiKey, and prefers parts LCSC holds in
high stock at a low price. This module asks LCSC's own product service for one part by its LCSC
number: manufacturer part number, manufacturer, package, category, stock, price breaks, datasheet,
parameters and lifecycle. Searching by keyword goes through JLCPCB's parts search, which uses the
same part numbers, because LCSC's search routes do not answer a script.

These are the services behind the two shops' web pages, not published interfaces: they can change
or refuse without notice. Requests are spaced one second apart per host and retried, and every
answer is kept for a day in the private workspace, so a run can be stopped and continued.

Mouser and DigiKey offer catalogue access only with an account key; without one their part
numbers are entered by hand from their web pages.
"""

from __future__ import annotations

import datetime
import http.client
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple

LCSC_PRODUCT_URL = "https://wmsc.lcsc.com/ftps/wm/product/detail?productCode={code}"
LCSC_PAGE_URL = "https://www.lcsc.com/product-detail/{code}.html"
JLCPCB_SEARCH_URL = "https://jlcpcb.com/api/overseas-pcb-order/v1/shoppingCart/smtGood/selectSmtComponentList"

REQUEST_SPACING_S = 1.0
RETRY_WAITS_S = (3.0, 10.0, 30.0)
CACHE_HOURS = 24.0
PRICE_QUANTITY = 100

_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
}

Fetch = Callable[[str, Optional[dict]], dict]


class SupplierError(RuntimeError):
    """The supplier did not answer, or answered something that cannot be used."""


_last_request: Dict[str, float] = {}


def _wait_turn(host: str) -> None:
    earliest = _last_request.get(host, 0.0) + REQUEST_SPACING_S
    delay = earliest - time.monotonic()
    if delay > 0:
        time.sleep(delay)
    _last_request[host] = time.monotonic()


def http_json(url: str, payload: Optional[dict] = None, timeout: float = 15.0) -> dict:
    """GET ``url``, or POST ``payload`` to it as JSON; the answer parsed as JSON. Spaced and retried."""
    host = urllib.parse.urlsplit(url).netloc
    headers = dict(_HEADERS)
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json;charset=UTF-8"
    failure: Optional[Exception] = None
    for wait in (0.0,) + RETRY_WAITS_S:
        if wait:
            time.sleep(wait)
        _wait_turn(host)
        try:
            request = urllib.request.Request(url, data=data, headers=headers)
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as error:
            failure = error      # refused, cut off half way, timed out, or not JSON: all worth another try
    raise SupplierError(f"{host} did not answer: {failure}")


# ------------------------------------------------------------------ LCSC

def lcsc_code(text: str) -> str:
    """``C8963`` from ``c8963``, ``8963`` or an LCSC product address; '' when it is none of these."""
    cleaned = str(text or "").strip()
    if "lcsc.com" in cleaned.lower():
        cleaned = cleaned.rstrip("/").rsplit("/", 1)[-1].replace(".html", "").rsplit("_", 1)[-1]
    cleaned = cleaned.upper()
    if cleaned.isdigit():
        cleaned = "C" + cleaned
    return cleaned if cleaned.startswith("C") and cleaned[1:].isdigit() else ""


def normalise_lcsc(result: dict, checked: Optional[str] = None) -> dict:
    """The fields the database uses, out of LCSC's product answer."""
    prices = []
    for step in result.get("productPriceList") or []:
        try:
            prices.append([int(step["ladder"]), float(step["usdPrice"])])
        except (KeyError, TypeError, ValueError):
            continue
    parameters = {}
    for item in result.get("paramVOList") or []:
        name = (item.get("paramNameEn") or "").strip()
        value = (item.get("paramValueEn") or "").strip()
        if name and value and value != "-":
            parameters[name] = value
    code = result.get("productCode") or ""
    return {
        "lcsc": code,
        "mpn": (result.get("productModel") or "").strip(),
        "manufacturer": (result.get("brandNameEn") or "").strip(),
        "package": (result.get("encapStandard") or "").strip(),
        "category": (result.get("catalogName") or "").strip(),
        "parent_category": (result.get("parentCatalogName") or "").strip(),
        "description": (result.get("productIntroEn") or result.get("productNameEn") or "").strip(),
        "stock": int(result.get("stockNumber") or 0),
        "prices": sorted(prices),
        "moq": int(result.get("minBuyNumber") or 0),
        "lifecycle": (result.get("productCycle") or "").strip(),
        "datasheet": (result.get("pdfUrl") or "").strip(),
        "url": LCSC_PAGE_URL.format(code=code),
        "parameters": parameters,
        "rohs": bool(result.get("isRohsCert")),
        "checked": checked or datetime.date.today().isoformat(),
    }


def _cache_file(cache_dir: Path, code: str) -> Path:
    return Path(cache_dir) / f"{code}.json"


def cached_product(code: str, cache_dir, max_age_hours: Optional[float] = CACHE_HOURS) -> Optional[dict]:
    """The kept answer for a part, when there is one and it is young enough (any age for None)."""
    if not cache_dir:
        return None
    path = _cache_file(Path(cache_dir), code)
    if not path.exists():
        return None
    if max_age_hours is not None and time.time() - path.stat().st_mtime > max_age_hours * 3600:
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return None


def lcsc_product(code: str, cache_dir=None, max_age_hours: Optional[float] = CACHE_HOURS, fetch: Optional[Fetch] = None) -> Optional[dict]:
    """One LCSC part by its number; ``None`` when LCSC has no such part.

    A part LCSC no longer lists is remembered too (as ``{"lcsc": code, "missing": True}``), so it
    is not asked for again the same day.
    """
    code = lcsc_code(code)
    if not code:
        raise SupplierError("an LCSC part number looks like C8963")
    kept = cached_product(code, cache_dir, max_age_hours)
    if kept is not None:
        return None if kept.get("missing") else kept
    answer = (fetch or http_json)(LCSC_PRODUCT_URL.format(code=urllib.parse.quote(code)), None)
    result = answer.get("result") if isinstance(answer, dict) else None
    if answer.get("code") != 200 or not isinstance(result, dict) or not result.get("productCode"):
        product = {"lcsc": code, "missing": True, "checked": datetime.date.today().isoformat()}
    else:
        product = normalise_lcsc(result)
    if cache_dir:
        path = _cache_file(Path(cache_dir), code)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(product, ensure_ascii=False), encoding="utf-8")
    return None if product.get("missing") else product


def unit_price(prices: Sequence[Sequence[float]], quantity: int = PRICE_QUANTITY) -> Tuple[Optional[float], Optional[int]]:
    """Unit price in USD when buying ``quantity``, and the price break it belongs to.

    Below the smallest break the smallest break is given: that is the least one can order.
    """
    if not prices:
        return None, None
    ordered = sorted((int(step[0]), float(step[1])) for step in prices)
    chosen = ordered[0]
    for step in ordered:
        if step[0] <= quantity:
            chosen = step
    return chosen[1], chosen[0]


# ------------------------------------------------------------------ search

def search_parts(keyword: str, limit: int = 20, fetch: Optional[Fetch] = None) -> List[dict]:
    """Parts matching a keyword or part number, from JLCPCB's parts search.

    Each hit has the LCSC number, the manufacturer part number, manufacturer, package, category
    and JLCPCB's assembly class and stock. LCSC's own stock and price come from ``lcsc_product``.
    Parts a customer consigned to JLCPCB (numbers starting ``C9900``) are left out.
    """
    payload = {"keyword": keyword, "currentPage": 1, "pageSize": max(1, min(int(limit), 100))}
    answer = (fetch or http_json)(JLCPCB_SEARCH_URL, payload)
    page = ((answer.get("data") or {}).get("componentPageInfo") or {}) if isinstance(answer, dict) else {}
    hits = []
    for item in page.get("list") or []:
        code = (item.get("componentCode") or "").strip()
        if not lcsc_code(code) or code.startswith("C9900"):
            continue
        if item.get("componentLibraryType") == "base":
            assembly_class = "Basic"
        elif item.get("preferredComponentFlag"):
            assembly_class = "Preferred"
        else:
            assembly_class = "Extended"
        hits.append({
            "lcsc": code,
            "mpn": (item.get("componentModelEn") or "").strip(),
            "manufacturer": (item.get("componentBrandEn") or "").strip(),
            "package": (item.get("componentSpecificationEn") or "").strip(),
            "description": (item.get("describe") or "").strip(),
            "category": (item.get("firstSortName") or "").strip(),
            "parent_category": (item.get("secondSortName") or "").strip(),
            "jlcpcb_class": assembly_class,
            "jlcpcb_stock": int(item.get("stockCount") or 0),
        })
    return hits


def _same_part_number(first: str, second: str) -> bool:
    return "".join(str(first).lower().split()) == "".join(str(second).lower().split())


def listings_of(part_number: str, fetch: Optional[Fetch] = None) -> List[dict]:
    """The LCSC listings of exactly this manufacturer part number, as the parts search gives them.

    One listing is the usual answer and none a common one. Two or more happen: the same part in
    another packing, or kept for assembly only; which of them is meant is then a person's choice.
    """
    return [hit for hit in search_parts(part_number, limit=20, fetch=fetch) if _same_part_number(hit["mpn"], part_number)]


# Makers taken as of known quality when several list the same part. PROPOSED: the engineer has
# not named his makers yet; until he does, this list only breaks ties in favour of names that are
# long established or that LCSC and JLCPCB carry as high-volume standard parts.
ESTABLISHED_MAKERS = frozenset(name.lower() for name in (
    "TI", "ST", "onsemi", "NXP", "Nexperia", "Infineon", "VISHAY", "DIODES", "Littelfuse", "BOURNS", "MICROCHIP",
    "ADI", "Analog Devices", "MAXIM", "RENESAS", "ROHM", "TOSHIBA", "MaxLinear", "SEMTECH", "muRata", "TDK",
    "SAMSUNG", "YAGEO", "Sumida", "ESPRESSIF", "WIZnet", "WCH", "HOPERF", "JST", "HRS", "MOLEX", "TE Connectivity",
    "HANRUN", "EVERLIGHT", "LITEON", "Lite-On", "Kingbright", "SHARP", "AOS", "Alpha & Omega Semicon", "MCC",
    "MDD", "JSCJ", "CJ", "Jiangsu Changjing Electronics Technology Co., Ltd.", "YANGJIE", "LRC", "UMW", "Slkor",
    "BORN", "Hubei KENTO Elec", "XFCN", "BOOMELE", "HX", "SHOU HAN", "SOFNG", "DEGSON", "KEFA", "FH", "Sunlord",
    "TAI-TECH", "UNI-ROYAL", "Ai-Thinker", "AMS", "Advanced Monolithic Systems", "TOREX", "Winbond", "GigaDevice",
    "Geehy", "HOLTEK", "Panasonic", "KEMET", "AVX", "Walsin", "cjiang", "Abracon", "YXC", "TXC", "HYP", "C&K",
    "ALPS", "XKB Connection", "Omron", "HF", "SONGLE", "Wurth Elektronik", "CUI", "Amphenol", "Phoenix Contact",
    "KOA", "RALEC", "Viking", "TA-I Tech", "Brightking", "WeEn", "Bussmann", "Guangdong Hottech", "TWGMC",
    "Texas Instruments", "STMicroelectronics", "Microchip Tech", "Jiangsu Changjing", "Yangzhou Yangjie",
    "Hubei KENTO", "Shenzhen Sunlord", "Sumida", "Coilcraft", "Belden", "Aerosemi", "CONSONANCE", "XySemi",
))


# Names that only look like one of the above.
_NOT_THE_SAME_MAKER = frozenset({"st(semtech)"})


def established(manufacturer: str, makers: Optional[Iterable[str]] = None) -> bool:
    """Whether a maker's name, as LCSC writes it, is on the list.

    ``makers`` is the engineer's own list when he has given one (profile rule
    ``PARTS.ACCEPTED_MAKERS``); without it the proposed list above is used.
    """
    names = ESTABLISHED_MAKERS if makers is None else frozenset(str(name).strip().lower() for name in makers if str(name).strip())
    full = (manufacturer or "").strip().lower()
    if not full or full in _NOT_THE_SAME_MAKER:
        return False
    short = full.split("(")[0].strip()
    if full in names or short in names:
        return True
    return any(len(name) >= 4 and short.startswith(name) for name in names)


HIGH_STOCK = 100_000


def stock_level(stock) -> int:
    """How well a part is stocked, as a step: 0 for none, one step per order of magnitude, 6 for high stock.

    From ``HIGH_STOCK`` pieces on a part counts as held in high stock, and more than that is no
    longer better: among such parts the price decides.
    """
    stock = int(stock or 0)
    if stock <= 0:
        return 0
    return min(len(str(stock)), len(str(HIGH_STOCK)))


def rank_by_policy(products: Sequence[dict], prefer_established: bool = True, makers: Optional[Iterable[str]] = None) -> List[dict]:
    """Order LCSC parts the way the engineer chooses: in stock, high stock, then cheaper.

    Stock is compared by ``stock_level``, so that a part with ten times the stock comes first
    and, among parts stocked alike, the cheaper one does. A part in stock from a maker on the
    list goes before one from a maker that is not: that is how "of acceptable quality" is applied.
    """
    accepted = None if makers is None else list(makers)

    def key(product: dict):
        stock = int(product.get("stock") or 0)
        price, _break = unit_price(product.get("prices") or [])
        unknown_maker = 0 if not prefer_established or established(product.get("manufacturer", ""), accepted) else 1
        return (0 if stock > 0 else 1, unknown_maker, -stock_level(stock), price if price is not None else float("inf"), -stock)

    return sorted(products, key=key)
