"""Sdílený Fundamentální AI Agent (Gemini 3.5 Flash-Lite + živé Google News & Yahoo Finance RSS).

Používá se jak v mobilní Streamlit aplikaci (app.py), tak v automatickém
denním Telegram radaru (daily_radar.py) bez závislosti na Streamlit a bez
nutnosti placeného API tarifu (100% zdarma na Gemini Free Tier + veřejné RSS).
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html import escape as html_escape
from html import unescape as html_unescape
import os
import re
import time
from typing import Any
from urllib.parse import quote_plus
import xml.etree.ElementTree as ET
import requests

# ==============================================================================
# SLEDOVANÝ WATCHLIST — PŘESNÝCH 19 FIREM (STRIKTNÍ PŘIŘAZENÍ + RSS DOTAZY)
# ==============================================================================
# (ticker, zobrazovaný název, upřesnění pro AI, Google News RSS dotaz, Yahoo Finance symbol nebo None)
WATCHLIST_SPECS: list[tuple[str, str, str, str, str | None]] = [
    (
        "TSM",
        "TSMC",
        "Taiwan Semiconductor Manufacturing Company",
        '"TSMC" OR "Taiwan Semiconductor" stock OR earnings OR revenue OR chips',
        "TSM",
    ),
    (
        "MU",
        "Micron Technology",
        "Micron Technology, Inc.",
        '"Micron Technology" OR "Micron" MU earnings OR HBM OR memory OR revenue',
        "MU",
    ),
    (
        "PLTR",
        "Palantir",
        "Palantir Technologies Inc.",
        '"Palantir" PLTR earnings OR contract OR revenue OR AI',
        "PLTR",
    ),
    (
        "UNH",
        "UnitedHealth Group",
        "UnitedHealth Group Incorporated",
        '"UnitedHealth" UNH earnings OR Optum OR Medicare OR guidance',
        "UNH",
    ),
    (
        "AVGO",
        "Broadcom",
        "Broadcom Inc.",
        '"Broadcom" AVGO earnings OR AI chips OR VMware OR revenue',
        "AVGO",
    ),
    (
        "GEV",
        "GE Vernova",
        "GE Vernova Inc.",
        '"GE Vernova" GEV earnings OR power OR grid OR turbine OR backlog',
        "GEV",
    ),
    (
        "VRT",
        "Vertiv",
        "Vertiv Holdings Co",
        '"Vertiv" VRT data center OR cooling OR earnings OR orders',
        "VRT",
    ),
    (
        "ASML",
        "ASML",
        "ASML Holding N.V.",
        '"ASML" EUV OR lithography OR bookings OR earnings OR export',
        "ASML",
    ),
    (
        "HOOD",
        "Robinhood",
        "Robinhood Markets, Inc.",
        '"Robinhood" HOOD earnings OR assets OR trading OR revenue',
        "HOOD",
    ),
    (
        "ORCL",
        "Oracle",
        "Oracle Corporation",
        '"Oracle" ORCL cloud OR OCI OR AI OR earnings OR backlog',
        "ORCL",
    ),
    (
        "SNDK",
        "SanDisk",
        "SanDisk Corporation (výrobce NAND flash pamětí, spin-off z Western Digital)",
        '"SanDisk" SNDK earnings OR NAND OR flash OR storage OR revenue',
        "SNDK",
    ),
    (
        "SPCX",
        "SpaceX (včetně xAI)",
        "SpaceX včetně xAI — NIKDY nezaměňovat se SPAC ETF (The SPAC and New Issue ETF)!",
        '("SpaceX" OR "xAI" OR "Starlink") (IPO OR valuation OR revenue OR Starship OR funding OR merger OR lockup)',
        None,  # Záměrně None: Yahoo symbol SPCX patří nesouvisejícímu SPAC ETF!
    ),
    (
        "TSLA",
        "Tesla",
        "Tesla, Inc.",
        '"Tesla" TSLA deliveries OR earnings OR FSD OR robotaxi OR energy',
        "TSLA",
    ),
    (
        "ANT",
        "Anthropic",
        "Anthropic PBC (AI společnost, tvůrce modelů Claude)",
        '"Anthropic" ("Claude" OR IPO OR valuation OR revenue OR funding OR lockup OR Amazon OR Google)',
        None,  # Záměrně None: zabrání kolizi s nesouvisejícími burzovními tickery
    ),
    (
        "AMZN",
        "Amazon",
        "Amazon.com, Inc.",
        '"Amazon" AMZN AWS OR earnings OR revenue OR AI OR capex',
        "AMZN",
    ),
    (
        "META",
        "Meta Platforms",
        "Meta Platforms, Inc.",
        '"Meta Platforms" OR "Meta" META earnings OR advertising OR AI OR capex',
        "META",
    ),
    (
        "GOOG",
        "Alphabet",
        "Alphabet Inc. (Google)",
        '"Alphabet" OR "Google" GOOG earnings OR cloud OR Search OR AI OR antitrust',
        "GOOG",
    ),
    (
        "AAPL",
        "Apple",
        "Apple Inc.",
        '"Apple" AAPL earnings OR iPhone OR Services OR China OR AI',
        "AAPL",
    ),
    (
        "NVDA",
        "Nvidia",
        "NVIDIA Corporation",
        '"Nvidia" NVDA earnings OR GPU OR data center OR Blackwell OR Rubin OR AI',
        "NVDA",
    ),
]

# Zpětně kompatibilní 3-prvkový seznam pro UI
WATCHLIST: list[tuple[str, str, str]] = [
    (t, name, note) for t, name, note, _, _ in WATCHLIST_SPECS
]

WATCHLIST_MAP: dict[str, tuple[str, str, str, str | None]] = {
    t: (name, note, gq, ysym) for t, name, note, gq, ysym in WATCHLIST_SPECS
}

# Nová IPO / firmy se zvýšeným dohledem na lockup expirace a ředění
IPO_LOCKUP_TICKERS: set[str] = {"SPCX", "ANT"}

# Makro dotazy pro živé RSS (Yahoo Finance indexy + Google News)
YAHOO_MACRO_SYMBOLS: tuple[str, ...] = ("^GSPC", "^IXIC", "^TNX")
MACRO_NEWS_QUERIES: tuple[tuple[str, str], ...] = (
    (
        "Makro / Fed / AI",
        '("Federal Reserve" OR "US inflation" OR "Treasury yields" OR "semiconductor" OR "AI chips") economy OR market',
    ),
)

# Bezplatné modely Gemini Flash na generativelanguage.googleapis.com (primárně ověřený gemini-3.5-flash-lite)
DEFAULT_FLASH_MODELS: tuple[str, ...] = (
    "gemini-3.5-flash-lite",
    "gemini-flash-lite-latest",
    "gemini-3.1-flash-lite",
    "gemini-3.5-flash",
    "gemini-3.8-flash",
    "gemini-flash-latest",
)

RSS_HEADERS: dict[str, str] = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/rss+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
}

SYSTEM_INSTRUCTION = """Jsi zkušený fundamentální akciový analytik a informační radar.
Dodržuj BEZ VÝJIMKY tato pravidla:
1. Piš VÝHRADNĚ česky, věcně, konkrétně a bez omáčky (žádné zdvořilostní úvody ani závěry).
2. ZÁKAZ technické analýzy: nikdy nezmiňuj grafy, supporty, rezistence, RSI, MACD, klouzavé průměry, trendové čáry, cenové formace ani technické indikátory.
3. ZÁKAZ investičních doporučení: nikdy nepoužívej rady typu „kup“, „prodej“, „drž“, „přikup“, „redukuj“, „atraktivní nákupní příležitost“ apod. Obchodní rozhodnutí jsou čistě na uživateli.
4. Vycházej především z přiložených ŽIVÝCH RSS zpráv (Google News + Yahoo Finance) s jejich přesnými daty. Nikdy si nevymýšlej zprávy, události ani data earnings. Pokud pro danou firmu v přiložených zprávách za posledních 7–14 dní není žádná zásadní fundamentální zpráva, napiš to jasně a věcně (např. „Bez zásadních fundamentálních zpráv v posledních 14 dnech“).
5. Striktně dodržuj přiřazení firem k tickerům:
   - SPCX = výhradně SpaceX (včetně xAI), NIKDY nezaměňovat se SPAC ETF!
   - ANT = výhradně Anthropic (AI společnost, tvůrce Claude).
   - SNDK = výhradně SanDisk Corporation.
"""


def normalize_stock_ticker(raw_ticker: str) -> str:
    """Normalizuje ticker z obchodního účtu (např. tokenizovaný prefix 'xASML' -> 'ASML')."""
    t = str(raw_ticker or "").strip()
    if not t:
        return ""
    if len(t) > 1 and t[0] == "x" and t[1:].upper() == t[1:]:
        return t[1:].upper()
    return t.upper()


def build_selectable_tickers(held_tickers: list[str] | None = None) -> list[tuple[str, str]]:
    """Vrátí seznam (ticker, popisek) pro všech 19 firem + případně další akcie držené na účtu."""
    options: list[tuple[str, str]] = [
        (ticker, f"{ticker} — {name}") for ticker, name, _ in WATCHLIST
    ]
    existing = {ticker for ticker, _, _ in WATCHLIST}

    for raw in held_tickers or []:
        norm = normalize_stock_ticker(raw)
        if norm and norm not in existing:
            existing.add(norm)
            options.append((norm, f"{norm} — držená pozice na účtu"))
    return options


def _today_iso_cs() -> str:
    return datetime.now(timezone.utc).strftime("%d. %m. %Y")


# ==============================================================================
# ŽIVÉ RSS ZPRÁVY (GOOGLE NEWS RSS + YAHOO FINANCE RSS)
# ==============================================================================
def _clean_html_text(raw: str, max_len: int = 240) -> str:
    txt = html_unescape(str(raw or ""))
    txt = re.sub(r"<[^>]+>", " ", txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    if len(txt) > max_len:
        txt = txt[: max_len - 1].rstrip() + "…"
    return txt


def _parse_pub_date(raw_date: str) -> datetime | None:
    if not raw_date:
        return None
    try:
        dt = parsedate_to_datetime(raw_date.strip())
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _parse_rss_xml(
    xml_bytes: bytes,
    source_fallback: str,
    max_age_days: int = 14,
    limit: int = 6,
) -> list[dict[str, Any]]:
    """Parsuje RSS XML a vyfiltruje aktuální články za posledních max_age_days dní."""
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        return []

    cutoff = datetime.now(timezone.utc) - timedelta(days=max_age_days)
    items: list[dict[str, Any]] = []

    for elem in root.findall(".//item"):
        title = _clean_html_text(elem.findtext("title") or "", max_len=220)
        link = (elem.findtext("link") or "").strip()
        if not title or not link:
            continue

        pub_dt = _parse_pub_date(elem.findtext("pubDate") or "")
        if pub_dt is not None and pub_dt < cutoff:
            continue

        src_el = elem.find("source")
        source_name = (
            (src_el.text or "").strip() if src_el is not None and src_el.text else source_fallback
        )
        desc = _clean_html_text(elem.findtext("description") or "", max_len=220)
        # Google News často opakuje titulek v description — odstraň zbytečnou duplicitu
        if desc and title.lower()[:40] in desc.lower():
            desc = ""

        items.append(
            {
                "title": title,
                "uri": link,
                "source": source_name,
                "published_at": pub_dt,
                "date_str": pub_dt.strftime("%Y-%m-%d") if pub_dt else "aktuální",
                "summary": desc,
            }
        )

    items.sort(
        key=lambda x: x["published_at"] or datetime(1970, 1, 1, tzinfo=timezone.utc),
        reverse=True,
    )
    return items[:limit]


def fetch_google_news_rss(
    query: str,
    *,
    days: int = 14,
    limit: int = 5,
    timeout: int = 10,
) -> list[dict[str, Any]]:
    """Stáhne živé zprávy z Google News RSS za posledních `days` dní (s 1 opak. pokusem při 429)."""
    full_query = f"{query} when:{days}d"
    url = (
        f"https://news.google.com/rss/search?q={quote_plus(full_query)}"
        "&hl=en-US&gl=US&ceid=US:en"
    )
    for attempt in range(2):
        try:
            resp = requests.get(url, headers=RSS_HEADERS, timeout=timeout)
            if resp.status_code == 200:
                return _parse_rss_xml(resp.content, "Google News", max_age_days=days, limit=limit)
            if resp.status_code == 429 and attempt == 0:
                time.sleep(2.5)
                continue
            return []
        except Exception:
            return []
    return []


def fetch_yahoo_finance_rss(
    symbol: str,
    *,
    days: int = 14,
    limit: int = 5,
    timeout: int = 10,
) -> list[dict[str, Any]]:
    """Stáhne živé zprávy z Yahoo Finance RSS pro daný burzovní ticker (nebo čárkou oddělené tickery)."""
    sym = ",".join(quote_plus(s.strip().upper()) for s in symbol.split(",") if s.strip())
    url = f"https://feeds.finance.yahoo.com/rss/2.0/headline?s={sym}&region=US&lang=en-US"
    try:
        resp = requests.get(url, headers=RSS_HEADERS, timeout=timeout)
        if resp.status_code != 200:
            return []
        return _parse_rss_xml(resp.content, "Yahoo Finance", max_age_days=days, limit=limit)
    except Exception:
        return []


def _dedupe_articles(articles: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    seen_keys: set[str] = set()
    out: list[dict[str, Any]] = []
    sorted_items = sorted(
        articles,
        key=lambda x: x.get("published_at") or datetime(1970, 1, 1, tzinfo=timezone.utc),
        reverse=True,
    )
    for item in sorted_items:
        norm_title = re.sub(r"[^a-z0-9]+", "", item.get("title", "").lower())[:72]
        if not norm_title or norm_title in seen_keys:
            continue
        seen_keys.add(norm_title)
        out.append(item)
        if len(out) >= limit:
            break
    return out


def fetch_quick_radar_rss(days: int = 14) -> dict[str, Any]:
    """Stáhne živé makro RSS + RSS zprávy pro všech 19 firem bez zahlcení Google News (429).

    - Yahoo Finance RSS běží paralelně pro makro indexy + všech 17 burzovních tickerů.
    - Google News RSS běží šetrně sériově (s krátkou pauzou) pro makro, SPCX (SpaceX/xAI),
      ANT (Anthropic) a případné tickery, kde Yahoo vrátilo méně než 2 články.
    """
    macro_articles: list[dict[str, Any]] = []
    ticker_articles: dict[str, list[dict[str, Any]]] = {t: [] for t, _, _ in WATCHLIST}

    # 1) Paralelní stažení Yahoo Finance RSS (makro + 17 burzovních firem)
    with ThreadPoolExecutor(max_workers=8) as pool:
        yahoo_macro_fut = pool.submit(
            fetch_yahoo_finance_rss,
            ",".join(YAHOO_MACRO_SYMBOLS),
            days=7,
            limit=6,
        )
        yahoo_ticker_futs = {
            pool.submit(fetch_yahoo_finance_rss, y_sym, days=days, limit=5): ticker
            for ticker, _, _, _, y_sym in WATCHLIST_SPECS
            if y_sym
        }

        try:
            macro_articles.extend(yahoo_macro_fut.result())
        except Exception:
            pass

        for fut in as_completed(yahoo_ticker_futs):
            ticker = yahoo_ticker_futs[fut]
            try:
                ticker_articles[ticker] = _dedupe_articles(fut.result(), limit=4)
            except Exception:
                ticker_articles[ticker] = []

    # 2) Šetrné sériové stažení Google News RSS (makro + SPCX + ANT + případné mezery)
    gnews_jobs: list[tuple[str, str, int, int]] = [
        ("MACRO", query, 7, 5) for _, query in MACRO_NEWS_QUERIES
    ]
    for ticker, _, _, g_query, y_sym in WATCHLIST_SPECS:
        if y_sym is None or len(ticker_articles.get(ticker, [])) < 2:
            gnews_jobs.append((ticker, g_query, days, 4))

    for idx, (target, query, q_days, q_limit) in enumerate(gnews_jobs):
        if idx > 0:
            time.sleep(1.1)
        items = fetch_google_news_rss(query, days=q_days, limit=q_limit)
        if target == "MACRO":
            macro_articles.extend(items)
        else:
            combined = ticker_articles.get(target, []) + items
            ticker_articles[target] = _dedupe_articles(combined, limit=4)

    macro_deduped = _dedupe_articles(macro_articles, limit=9)

    sources: list[dict[str, str]] = []
    seen_uris: set[str] = set()
    for item in macro_deduped:
        uri = item["uri"]
        if uri not in seen_uris:
            seen_uris.add(uri)
            sources.append(
                {
                    "title": f"[MAKRO | {item['date_str']}] {item['title']}",
                    "uri": uri,
                }
            )
    for ticker, _, _ in WATCHLIST:
        for item in ticker_articles.get(ticker, [])[:2]:
            uri = item["uri"]
            if uri not in seen_uris:
                seen_uris.add(uri)
                sources.append(
                    {
                        "title": f"[{ticker} | {item['date_str']}] {item['title']}",
                        "uri": uri,
                    }
                )

    total_items = len(macro_deduped) + sum(len(v) for v in ticker_articles.values())
    return {
        "macro": macro_deduped,
        "tickers": ticker_articles,
        "sources": sources,
        "total_articles": total_items,
    }


def fetch_detailed_ticker_rss(ticker: str) -> dict[str, Any]:
    """Stáhne hloubkové živé RSS zprávy (katalyzátory, earnings, metriky, rizika) pro 1 akcii."""
    norm = normalize_stock_ticker(ticker)
    if norm in WATCHLIST_MAP:
        company_name, _, base_query, yahoo_sym = WATCHLIST_MAP[norm]
        search_entity = (
            '("SpaceX" OR "xAI" OR "Starlink")'
            if norm == "SPCX"
            else ('"Anthropic" OR "Claude AI"' if norm == "ANT" else f'("{company_name}" OR "{norm}")')
        )
    else:
        company_name = norm
        base_query = f'"{norm}" stock OR earnings OR revenue OR news'
        yahoo_sym = norm
        search_entity = f'"{norm}"'

    risk_terms = (
        "(lockup OR IPO OR dilution OR insider OR valuation OR risk OR regulation)"
        if norm in IPO_LOCKUP_TICKERS
        else "(risk OR lawsuit OR regulation OR antitrust OR competition OR margin OR debt)"
    )

    queries: list[tuple[str, str, int]] = [
        ("Nejnovější zprávy", base_query, 14),
        ("Earnings a výhled", f"{search_entity} (earnings OR quarterly results OR EPS OR guidance)", 30),
        ("Metriky, valuace a rizika", f"{search_entity} (revenue OR margin OR valuation OR {risk_terms})", 30),
    ]

    grouped: dict[str, list[dict[str, Any]]] = {label: [] for label, _, _ in queries}
    yahoo_items: list[dict[str, Any]] = (
        fetch_yahoo_finance_rss(yahoo_sym, days=30, limit=10) if yahoo_sym else []
    )

    # Šetrné sériové dotazy na Google News RSS bez 429
    for idx, (label, q, days) in enumerate(queries):
        if idx > 0:
            time.sleep(1.1)
        grouped[label] = fetch_google_news_rss(q, days=days, limit=6)

    if yahoo_items:
        grouped["Nejnovější zprávy"] = _dedupe_articles(
            yahoo_items + grouped["Nejnovější zprávy"], limit=10
        )

    all_items: list[dict[str, Any]] = []
    for label, _, _ in queries:
        all_items.extend(grouped.get(label, []))
    deduped_all = _dedupe_articles(all_items, limit=22)

    sources = [
        {"title": f"[{item['date_str']}] {item['title']}", "uri": item["uri"]}
        for item in deduped_all
    ]
    return {
        "grouped": grouped,
        "sources": sources,
        "total_articles": len(deduped_all),
    }


# ==============================================================================
# PROMPTY (ČESKY, VĚCNĚ, BEZ TA A BEZ RAD KUP/PRODEJ)
# ==============================================================================
def _format_rss_context_for_radar(rss_bundle: dict[str, Any]) -> str:
    lines: list[str] = ["=== ŽIVÉ MAKRO ZPRÁVY (GOOGLE NEWS RSS, POSLEDNÍCH 7 DNÍ) ==="]
    macro_items = rss_bundle.get("macro") or []
    if macro_items:
        for it in macro_items:
            lines.append(f"- [{it['date_str']} | {it['source']}] {it['title']}")
    else:
        lines.append("- (Nepodařilo se načíst makro RSS zprávy.)")

    lines.append("\n=== ŽIVÉ ZPRÁVY PODLE FIREM (GOOGLE NEWS + YAHOO FINANCE RSS, POSLEDNÍCH 14 DNÍ) ===")
    ticker_map = rss_bundle.get("tickers") or {}
    for idx, (ticker, name, note, _, _) in enumerate(WATCHLIST_SPECS, start=1):
        lines.append(f"\n{idx}. {ticker} — {name} ({note}):")
        items = ticker_map.get(ticker) or []
        if items:
            for it in items:
                extra = f" | {it['summary']}" if it.get("summary") else ""
                lines.append(f"  - [{it['date_str']} | {it['source']}] {it['title']}{extra}")
        else:
            lines.append("  - Žádné nové RSS zprávy za posledních 14 dní.")
    return "\n".join(lines)


def build_quick_radar_prompt(rss_bundle: dict[str, Any]) -> str:
    """Vytvoří prompt pro Rychlý radar všech 19 firem s vloženými živými RSS zprávami."""
    today = _today_iso_cs()
    rss_context = _format_rss_context_for_radar(rss_bundle)
    return (
        f"Dnešní datum: {today}.\n"
        "Níže máš čerstvě stažené živé RSS zprávy z posledních 7–14 dní (Google News RSS + Yahoo Finance RSS) "
        "pro makro situaci a všech 19 firem mého watchlistu.\n\n"
        f"{rss_context}\n\n"
        "ÚKOL — ZPRACUJ PŘEHLEDNÝ FUNDAMENTÁLNÍ RADAR V PŘESNĚ TOMTO FORMÁTU (ČESKY, BEZ OMÁČKY):\n\n"
        "### Makro shrnutí\n"
        "- [Odrážka 1: nejdůležitější makro téma posledních dní pro US trh / AI / čipy / energie]\n"
        "- [Odrážka 2: měnová politika, sazby, inflace, cla nebo geopolitika s dopadem na watchlist]\n"
        "- [Odrážka 3: klíčový sektorový vývoj / tok kapitálu v klíčových sektorech watchlistu]\n\n"
        "### Watchlist radar (19 firem)\n"
        "Pro KAŽDOU z 19 firem v přesném pořadí (1 až 19 výše) vypiš právě jeden řádek ve formátu:\n"
        "[SEMAFOR] **TICKER (Název)** — 1–2 věcné věty o nejzásadnější fundamentální zprávě "
        "z přiložených RSS zpráv za posledních 7–14 dní (pokud zprávy chybí nebo nic zásadního není, "
        "uveď stručně klidový stav).\n\n"
        "PRAVIDLA PRO SEMAFOR:\n"
        "- 🟢 = klid / standardní nebo pozitivní fundamentální vývoj bez akutního rizika\n"
        "- 🟡 = sledovat (důležitý katalyzátor, zakázka, produktový milník, regulační nebo makro citlivost)\n"
        "- 🔴 = red flag (závažné riziko, zhoršení fundamentu, vyšetřování, ředění/lockup) "
        "NEBO blížící se earnings (pokud z dat vyplývá termín v nejbližších ~14 dnech — uveď datum)\n\n"
        "PŘIPOMÍNKA: Žádná technická analýza. Žádné rady kup/prodej. "
        "U SPCX informuj výhradně o SpaceX včetně xAI (nikdy SPAC ETF). "
        "Vypiš všech 19 tickerů bez jediné výjimky."
    )


def build_detailed_fundamental_prompt(ticker: str, rss_bundle: dict[str, Any]) -> str:
    """Vytvoří prompt pro Detailní fundamentální rozbor 1 akcie s vloženými živými RSS zprávami."""
    today = _today_iso_cs()
    norm = normalize_stock_ticker(ticker)
    if norm in WATCHLIST_MAP:
        company_name, note, _, _ = WATCHLIST_MAP[norm]
        identity = f"{norm} — {company_name} ({note})"
    else:
        company_name = norm
        identity = f"{norm} (veřejně obchodovaná společnost)"

    extra_risk_rule = ""
    if norm in IPO_LOCKUP_TICKERS:
        extra_risk_rule = (
            " ZVLÁŠTNÍ POŽADAVEK PRO TUTO FIRMU (nové IPO / nedávný vstup na burzu / privátní kola): "
            "explicitně vyhodnoť stav lockup expirací, riziko ředění akcií (dilution), "
            "insider prodeje a kapitálovou/valuační strukturu."
        )

    rss_lines: list[str] = [f"=== ŽIVÉ RSS ZPRÁVY PRO {norm} ({company_name}) ==="]
    grouped = rss_bundle.get("grouped") or {}
    for section_label, items in grouped.items():
        rss_lines.append(f"\n[{section_label}]")
        if items:
            for it in items:
                extra = f" — {it['summary']}" if it.get("summary") else ""
                rss_lines.append(f"- [{it['date_str']} | {it['source']}] {it['title']}{extra}")
        else:
            rss_lines.append("- Žádné nové RSS zprávy v této kategorii.")
    rss_context = "\n".join(rss_lines)

    return (
        f"Dnešní datum: {today}.\n"
        f"Vypracuj věcný, hloubkový fundamentální rozbor společnosti: {identity}.\n"
        "Primárně zapracuj níže uvedené živé RSS zprávy a doplň je o známá fundamentální fakta "
        "(pokud konkrétní aktuální číslo v RSS chybí a nejsi si jistý aktuálností, jasně to označ).\n\n"
        f"{rss_context}\n\n"
        "POŽADOVANÁ STRUKTURA VÝSTUPU (ČESKY, STRUČNĚ, KONKRÉTNĚ, BEZ OMÁČKY):\n\n"
        f"## {norm} — {company_name}\n\n"
        "### a) Nejnovější zprávy a katalyzátory\n"
        "- 3–5 konkrétních bodů z přiložených aktuálních zpráv (produkty, zakázky, partnerství, regulace, kapacity).\n\n"
        "### b) Nejbližší termín výsledků (earnings) a očekávání\n"
        "- Nejbližší známý / očekávaný termín čtvrtletních výsledků (pokud není v RSS potvrzen, uveď to).\n"
        "- Očekávání trhu pro tržby/EPS, hlavní sledovaný ukazatel a shrnutí posledního reportu či guidance.\n\n"
        "### c) Klíčové fundamentální metriky\n"
        "- Růst tržeb (poslední známý YoY trend a výhled).\n"
        "- Marže (hrubá, provozní, čistá / EBITDA — trend).\n"
        "- Cash flow (provozní CF, Free Cash Flow, hotovost vs. dluh, CapEx).\n"
        "- Valuace (Forward P/E, P/E, EV/EBITDA, P/S nebo poslední známá valuace u nových IPO/privátních kol).\n\n"
        "### d) Hlavní fundamentální rizika / red flags\n"
        "- 3–5 konkrétních fundamentálních rizik (konkurence, koncentrace zákazníků, regulace, "
        f"maržový tlak, zadlužení, exekuce).{extra_risk_rule}\n\n"
        "PŘIPOMÍNKA: ZÁKAZ technické analýzy a ZÁKAZ rad kup/prodej."
    )


# ==============================================================================
# VOLÁNÍ GEMINI REST API (BEZPLATNÝ GEMINI 3.5 FLASH-LITE)
# ==============================================================================
def _extract_error_detail(resp: requests.Response) -> tuple[str, str]:
    """Bezpečně vytáhne (reason, message) z chybové odpovědi API bez úniku klíče."""
    try:
        data = resp.json()
        if isinstance(data, list) and data:
            data = data[0]
        err = data.get("error", {}) if isinstance(data, dict) else {}
        msg = str(err.get("message", "") or "").strip()
        reason = ""
        for d in err.get("details", []) or []:
            if isinstance(d, dict) and d.get("reason"):
                reason = str(d["reason"])
                break
        return reason, msg
    except Exception:
        return "", (resp.text or "")[:200].strip()


def _parse_gemini_text(payload: dict[str, Any]) -> str:
    candidates = payload.get("candidates") or []
    if not candidates:
        block_reason = (payload.get("promptFeedback") or {}).get("blockReason", "")
        raise RuntimeError(
            f"Gemini nevrátil žádnou odpověď ({block_reason or 'prázdný výstup'})."
        )

    cand = candidates[0]
    parts = ((cand.get("content") or {}).get("parts")) or []
    text_chunks = [
        str(p.get("text", ""))
        for p in parts
        if isinstance(p, dict) and p.get("text") and not p.get("thought")
    ]
    text = "\n".join(chunk.strip() for chunk in text_chunks if chunk.strip()).strip()
    if not text:
        finish = cand.get("finishReason", "UNKNOWN")
        raise RuntimeError(f"Gemini vrátil prázdný text (finishReason: {finish}).")
    return text


def call_gemini_flash(
    api_key: str,
    user_prompt: str,
    *,
    models: tuple[str, ...] | None = None,
    timeout: int = 90,
    temperature: float = 0.2,
    max_output_tokens: int = 8192,
) -> dict[str, Any]:
    """Zavolá bezplatný Gemini Flash REST endpoint (generativelanguage.googleapis.com/v1beta)."""
    key = str(api_key or "").strip()
    if not key:
        raise RuntimeError("Chybí GEMINI_API_KEY.")

    env_model = str(os.environ.get("GEMINI_MODEL", "") or "").strip()
    model_list: list[str] = []
    if env_model:
        model_list.append(env_model)
    for m in models or DEFAULT_FLASH_MODELS:
        if m not in model_list:
            model_list.append(m)

    payload = {
        "systemInstruction": {
            "parts": [{"text": SYSTEM_INSTRUCTION}],
        },
        "contents": [
            {
                "role": "user",
                "parts": [{"text": user_prompt}],
            }
        ],
        "generationConfig": {
            "temperature": temperature,
            "maxOutputTokens": max_output_tokens,
        },
    }

    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": key,
    }

    last_error = "Neznámá chyba Gemini API."
    for model in model_list:
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        )
        try:
            resp = requests.post(url, headers=headers, json=payload, timeout=timeout)
        except requests.RequestException as exc:
            last_error = f"Chyba síťového připojení ke Gemini API ({type(exc).__name__})."
            continue

        if resp.status_code == 200:
            text = _parse_gemini_text(resp.json())
            return {
                "text": text,
                "model": model,
                "endpoint": "generativelanguage-v1beta",
                "generated_at": datetime.now(timezone.utc),
            }

        reason, msg = _extract_error_detail(resp)
        detail = f"HTTP {resp.status_code}"
        if reason:
            detail += f" ({reason})"
        if msg:
            detail += f": {msg}"
        last_error = f"[{model}] {detail}"

        if resp.status_code in (401, 403) or (
            resp.status_code == 400 and reason == "API_KEY_INVALID"
        ):
            raise RuntimeError(
                "Gemini API odmítlo klíč (HTTP 401/403). "
                f"Ověř GEMINI_API_KEY v Google AI Studio. Detail: {last_error}"
            )

        if resp.status_code in (429, 503):
            time.sleep(1.5)
            continue

    raise RuntimeError(f"Volání Gemini API selhalo: {last_error}")


def run_quick_radar(api_key: str, timeout: int = 110) -> dict[str, Any]:
    """Stáhne živé RSS zprávy pro makro + 19 firem a spustí Rychlý radar přes Gemini 3.5 Flash-Lite."""
    rss_bundle = fetch_quick_radar_rss(days=14)
    prompt = build_quick_radar_prompt(rss_bundle)
    res = call_gemini_flash(
        api_key=api_key,
        user_prompt=prompt,
        timeout=timeout,
        temperature=0.2,
        max_output_tokens=8192,
    )
    res["sources"] = rss_bundle["sources"]
    res["rss_count"] = rss_bundle["total_articles"]
    res["grounded"] = rss_bundle["total_articles"] > 0
    return res


def run_detailed_fundamental(api_key: str, ticker: str, timeout: int = 100) -> dict[str, Any]:
    """Stáhne živé RSS zprávy pro 1 akcii a spustí Detailní fundamentální rozbor."""
    rss_bundle = fetch_detailed_ticker_rss(ticker)
    prompt = build_detailed_fundamental_prompt(ticker, rss_bundle)
    res = call_gemini_flash(
        api_key=api_key,
        user_prompt=prompt,
        timeout=timeout,
        temperature=0.2,
        max_output_tokens=8192,
    )
    res["sources"] = rss_bundle["sources"]
    res["rss_count"] = rss_bundle["total_articles"]
    res["grounded"] = rss_bundle["total_articles"] > 0
    return res


# ==============================================================================
# BEZPEČNÉ FORMÁTOVÁNÍ PRO TELEGRAM (HTML + DĚLENÍ POD 3900 ZNAKŮ)
# ==============================================================================
def _format_inline_md_to_html(escaped_line: str) -> str:
    """Převede bezpečné jednořádkové Markdown značky v již escapovaném textu na Telegram HTML."""
    # Inline code `...`
    line = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", escaped_line)
    # Tučné **...** (bez křížení s <code>)
    line = re.sub(r"\*\*([^*\n`<>]+?)\*\*", r"<b>\1</b>", line)
    return line


def markdown_to_telegram_html(md_text: str) -> str:
    """Převede Markdown výstup z AI do bezpečného Telegram HTML (všechny tagy párové na řádku)."""
    out_lines: list[str] = []
    for raw_line in (md_text or "").splitlines():
        stripped = raw_line.strip()
        if not stripped:
            out_lines.append("")
            continue

        # Odstranění vodorovných čar ---
        if re.fullmatch(r"[-_*]{3,}", stripped):
            continue

        # Nadpisy #, ##, ###
        m_head = re.match(r"^#{1,6}\s+(.*)$", stripped)
        if m_head:
            heading = html_escape(m_head.group(1).strip(), quote=False)
            heading = re.sub(r"\*\*([^*\n`<>]+?)\*\*", r"\1", heading)
            out_lines.append(f"<b>{heading}</b>")
            continue

        # Odrážky - nebo * na začátku řádku
        m_bullet = re.match(r"^[-*]\s+(.*)$", stripped)
        if m_bullet:
            body = html_escape(m_bullet.group(1).strip(), quote=False)
            out_lines.append(f"• {_format_inline_md_to_html(body)}")
            continue

        escaped = html_escape(stripped, quote=False)
        out_lines.append(_format_inline_md_to_html(escaped))

    # Sloučit vícenásobné prázdné řádky max na jeden
    compact = re.sub(r"\n{3,}", "\n\n", "\n".join(out_lines)).strip()
    return compact


def split_telegram_messages(html_text: str, max_len: int = 3900) -> list[str]:
    """Rozdělí Telegram HTML zprávu bezpečně po řádcích tak, aby žádná část nepřesáhla max_len."""
    text = (html_text or "").strip()
    if not text:
        return []
    if len(text) <= max_len:
        return [text]

    chunks: list[str] = []
    current_lines: list[str] = []
    current_len = 0

    for line in text.splitlines():
        # Pojistka pro extrémně dlouhý jediný řádek bez zlomu
        if len(line) > max_len:
            if current_lines:
                chunks.append("\n".join(current_lines).strip())
                current_lines = []
                current_len = 0
            plain_line = re.sub(r"</?(?:b|i|u|s|code|pre)>", "", line)
            words = plain_line.split(" ")
            buf = ""
            for w in words:
                candidate = f"{buf} {w}".strip() if buf else w
                if len(candidate) <= max_len:
                    buf = candidate
                else:
                    if buf:
                        chunks.append(buf)
                    while len(w) > max_len:
                        chunks.append(w[:max_len])
                        w = w[max_len:]
                    buf = w
            if buf:
                chunks.append(buf)
            continue

        add_len = len(line) + (1 if current_lines else 0)
        if current_len + add_len > max_len and current_lines:
            chunks.append("\n".join(current_lines).strip())
            current_lines = [line]
            current_len = len(line)
        else:
            current_lines.append(line)
            current_len += add_len

    if current_lines:
        chunks.append("\n".join(current_lines).strip())

    return [c for c in chunks if c]
