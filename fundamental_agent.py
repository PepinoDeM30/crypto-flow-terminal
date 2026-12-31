"""Sdílený Fundamentální AI Agent (yfinance tvrdá data + PEAD + živé RSS + Google Search + Gemini Flash).

Používá se jak v mobilní Streamlit aplikaci (app.py), tak v automatickém
burzovním Telegram botovi (daily_radar.py) bez závislosti na Streamlit a bez
nutnosti placeného API tarifu (100% zdarma).
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
import base64
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html import escape as html_escape
from html import unescape as html_unescape
import json
import math
import os
import re
import threading
import time
from typing import Any
from urllib.parse import quote_plus
import xml.etree.ElementTree as ET
import pandas as pd
import requests

try:
    import yfinance as yf
except Exception:  # pragma: no cover
    yf = None  # type: ignore[assignment]

try:
    from google import genai as google_genai
    from google.genai import types as genai_types
except Exception:  # pragma: no cover
    google_genai = None  # type: ignore[assignment]
    genai_types = None  # type: ignore[assignment]

try:
    from zoneinfo import ZoneInfo

    US_EASTERN_TZ = ZoneInfo("America/New_York")
except Exception:
    US_EASTERN_TZ = timezone(timedelta(hours=-5))

# ==============================================================================
# SLEDOVANÝ WATCHLIST — PŘESNÝCH 19 FIREM (STRIKTNÍ PŘIŘAZENÍ + RSS/YF DOTAZY)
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
        "SpaceX (NASDAQ: SPCX, včetně Starlink a xAI — od 2026 veřejně obchodovaná)",
        '"SpaceX" OR "SPCX" OR "Starlink" OR "xAI" earnings OR revenue OR valuation OR Starship',
        "SPCX",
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
        "Anthropic PBC (NASDAQ: ANT, tvůrce modelů Claude — od 2026 veřejně obchodovaná)",
        '"Anthropic" OR "ANT" ("Claude" OR earnings OR revenue OR valuation OR AWS OR Google)',
        "ANT",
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

WATCHLIST: list[tuple[str, str, str]] = [
    (t, name, note) for t, name, note, _, _ in WATCHLIST_SPECS
]

WATCHLIST_MAP: dict[str, tuple[str, str, str, str | None]] = {
    t: (name, note, gq, ysym) for t, name, note, gq, ysym in WATCHLIST_SPECS
}

# Všech 19 firem ve watchlistu je od roku 2026 veřejně obchodovaných (včetně SPCX a ANT na NASDAQ)
PRIVATE_TICKERS: set[str] = set()
IPO_LOCKUP_TICKERS: set[str] = {"SPCX", "ANT"}

# Makro dotazy pro živé RSS (Yahoo Finance indexy + Google News)
YAHOO_MACRO_SYMBOLS: tuple[str, ...] = ("^GSPC", "^IXIC", "^TNX")
MACRO_NEWS_QUERIES: tuple[tuple[str, str], ...] = (
    (
        "Makro / Fed / AI",
        '("Federal Reserve" OR "US inflation" OR "Treasury yields" OR "semiconductor" OR "AI chips") economy OR market',
    ),
)

# Modely Gemini Flash v přesném pořadí fallbacku (primární -> záložní)
DEFAULT_FLASH_MODELS: tuple[str, ...] = (
    "gemini-3.6-flash",
    "gemini-3.5-flash",
    "gemini-2.5-flash",
    "gemini-3.5-flash-lite",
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
1. Piš VÝHRADNĚ česky, věcně, stručně, strukturovaně a bez omáčky (žádné zdvořilostní úvody ani závěry).
2. ZÁKAZ technické analýzy: nikdy nezmiňuj grafy, supporty, rezistence, RSI, MACD, klouzavé průměry, trendové čáry, cenové formace ani technické indikátory.
3. ZÁKAZ investičních doporučení: nikdy nepoužívej rady typu „kup“, „prodej“, „drž“, „přikup“, „redukuj“, „atraktivní nákupní příležitost“ apod. Obchodní rozhodnutí jsou čistě na uživateli.
4. Aktivně propojuj a porovnávej přiložená tvrdá fundamentální data (yfinance: cena, vzdálenost od 52T High, Trailing/Forward P/E, růst tržeb YoY, hrubá a provozní marže, Free Cash Flow, Hotovost/Dluh, kalendář Earnings a historický skok PEAD) s aktuálními událostmi z živého vyhledávání (Google Search) a přiložených RSS zpráv.
   - Výslovně upozorňuj na případné rozpory a rizika: např. vysoká valuace vs. zpomalující růst tržeb, tlak na hrubou/provozní marži, vysoké zadlužení vůči hotovosti/FCF nebo zvýšené riziko blížících se Earnings.
   - Nikdy si nevymýšlej chybějící čísla, data earnings ani zprávy. Pokud údaj chybí („—“) a nelze jej spolehlivě ověřit, uveď to věcně.
5. U firem s blížícími se Earnings do 14 dní na ně vždy jasně upozorni (včetně přesného data a počtu dnů) a v radaru použij semafor 🔴.
6. Striktně dodržuj přiřazení firem a u každé firmy vždy vypiš přesný ticker v zadání:
   - SPCX = výhradně SpaceX (včetně Starlink a xAI), NIKDY nezaměňovat se SPAC ETF!
   - ANT = výhradně Anthropic (AI společnost, tvůrce Claude).
   - SNDK = výhradně SanDisk Corporation.
   - VRT = vždy vypisuj jako VRT (Vertiv), nikdy jen samotné Vertiv.
"""

# Lehká in-memory TTL cache pro yfinance data (sdílená pro CLI/skripty)
_YF_CACHE_LOCK = threading.Lock()
_YF_METRICS_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_YF_PEAD_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_YF_QUARTERLY_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
DEFAULT_YF_CACHE_TTL = 3600


# ==============================================================================
# POMOCNÉ FUNKCE — NORMALIZACE, ČASOVÉ ZÓNY A ČESKÉ FORMÁTOVÁNÍ
# ==============================================================================
def normalize_stock_ticker(raw_ticker: str) -> str:
    """Normalizuje ticker z obchodního účtu (např. tokenizovaný prefix 'xASML'/'XASML' -> 'ASML', 'xGOOGL' -> 'GOOG')."""
    t = str(raw_ticker or "").strip()
    if not t:
        return ""
    if len(t) > 1 and t[0] == "x" and t[1:].upper() == t[1:]:
        cand = t[1:].upper()
        return "GOOG" if cand == "GOOGL" else cand
    up = t.upper()
    if len(up) > 1 and up[0] == "X":
        stripped = up[1:]
        if stripped in WATCHLIST_MAP:
            return stripped
        if stripped == "GOOGL":
            return "GOOG"
    return up


def ticker_to_okx_symbol(ticker: str) -> str:
    """Převede burzovní ticker z watchlistu na zobrazovaný symbol pro OKX Rychlý nákup (např. NVDA -> xNVDA, GOOG -> xGOOGL)."""
    norm = normalize_stock_ticker(ticker)
    if not norm:
        return ""
    if norm == "GOOG":
        return "xGOOGL"
    return f"x{norm}"


def guess_ticker_from_filename(filename: str) -> str | None:
    """Zkusí automaticky rozpoznat ticker z názvu nahraného obrázku grafu (např. NVDA_12M.png, xGOOGL.jpg, spacex.png)."""
    stem = os.path.splitext(os.path.basename(str(filename or "")))[0]
    if not stem:
        return None

    tokens = [tok for tok in re.split(r"[^A-Za-z0-9]+", stem.upper()) if tok]
    valid_tickers = set(WATCHLIST_MAP.keys())

    # 1) Přesná shoda tokenu na ticker nebo xTICKER / XGOOGL / GOOGL
    for tok in tokens:
        if tok in valid_tickers:
            return tok
        if tok in ("GOOGL", "XGOOGL"):
            return "GOOG"
        if len(tok) > 1 and tok.startswith("X") and tok[1:] in valid_tickers:
            return tok[1:]

    # 2) Shoda podle názvu firmy v názvu souboru
    low = stem.lower()
    name_aliases: list[tuple[str, tuple[str, ...]]] = [
        ("TSM", ("tsmc", "taiwan")),
        ("MU", ("micron",)),
        ("PLTR", ("palantir",)),
        ("UNH", ("unitedhealth",)),
        ("AVGO", ("broadcom",)),
        ("GEV", ("vernova",)),
        ("VRT", ("vertiv",)),
        ("ASML", ("asml",)),
        ("HOOD", ("robinhood",)),
        ("ORCL", ("oracle",)),
        ("SNDK", ("sandisk",)),
        ("SPCX", ("spacex", "starlink")),
        ("TSLA", ("tesla",)),
        ("ANT", ("anthropic", "claude")),
        ("AMZN", ("amazon",)),
        ("META", ("meta", "facebook")),
        ("GOOG", ("alphabet", "google")),
        ("AAPL", ("apple",)),
        ("NVDA", ("nvidia",)),
    ]
    for ticker, aliases in name_aliases:
        if any(a in low for a in aliases):
            return ticker

    return None


def is_private_ticker(ticker: str) -> bool:
    norm = normalize_stock_ticker(ticker)
    if norm in PRIVATE_TICKERS:
        return True
    if norm in WATCHLIST_MAP and WATCHLIST_MAP[norm][3] is None:
        return True
    return False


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


def _today_us_date() -> date:
    return datetime.now(US_EASTERN_TZ).date()


def _today_iso_cs() -> str:
    return datetime.now(timezone.utc).strftime("%d. %m. %Y")


def _safe_num(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        if pd.isna(val):
            return None
    except Exception:
        pass
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num):
        return None
    return num


def _to_eastern_dt(val: Any) -> datetime | None:
    """Bezpečně převede libovolné datum/Timestamp/epoch z yfinance na tz-aware US/Eastern datetime."""
    if val is None:
        return None
    try:
        if pd.isna(val):
            return None
    except Exception:
        pass

    try:
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            if not math.isfinite(float(val)) or float(val) <= 0:
                return None
            # Millisekundy vs sekundy
            sec = float(val) / 1000.0 if float(val) > 1e11 else float(val)
            return datetime.fromtimestamp(sec, tz=timezone.utc).astimezone(US_EASTERN_TZ)

        if isinstance(val, pd.Timestamp):
            if val.tzinfo is not None:
                return val.tz_convert(US_EASTERN_TZ).to_pydatetime()
            return val.to_pydatetime().replace(tzinfo=US_EASTERN_TZ)

        if isinstance(val, datetime):
            if val.tzinfo is not None:
                return val.astimezone(US_EASTERN_TZ)
            return val.replace(tzinfo=US_EASTERN_TZ)

        if isinstance(val, date):
            return datetime(val.year, val.month, val.day, 0, 0, tzinfo=US_EASTERN_TZ)

        ts = pd.to_datetime(val, errors="coerce")
        if pd.isna(ts):
            return None
        if getattr(ts, "tzinfo", None) is not None:
            return ts.tz_convert(US_EASTERN_TZ).to_pydatetime()
        return ts.to_pydatetime().replace(tzinfo=US_EASTERN_TZ)
    except Exception:
        return None


def _to_naive_date(val: Any) -> date | None:
    dt = _to_eastern_dt(val)
    return dt.date() if dt is not None else None


def _days_cs(days: int) -> str:
    if days == 0:
        return "dnes"
    if days == 1:
        return "zítra"
    if 2 <= days <= 4:
        return f"za {days} dny"
    return f"za {days} dní"


def fmt_pct_cs(val: float | None, decimals: int = 1, signed: bool = False) -> str:
    num = _safe_num(val)
    if num is None:
        return "—"
    sign = "+" if (signed and num > 0) else ""
    s = f"{sign}{num:.{decimals}f}".replace(".", ",")
    return f"{s} %"


def fmt_pe_cs(val: float | None, decimals: int = 1) -> str:
    num = _safe_num(val)
    if num is None or num <= 0:
        return "—"
    if decimals == 0:
        return f"{num:.0f}x"
    return f"{num:.{decimals}f}x".replace(".", ",")


def fmt_usd_billions_cs(val: float | None) -> str:
    """Formátuje částku v USD do mld. USD (nebo mil. USD u malých hodnot)."""
    num = _safe_num(val)
    if num is None:
        return "—"
    sign = "-" if num < 0 else ""
    a = abs(num)
    if a >= 1e9:
        bn = a / 1e9
        dec = 1 if bn < 100 else 0
        num_s = f"{bn:.{dec}f}".replace(".", ",")
        return f"{sign}${num_s} mld."
    if a >= 1e6:
        mln = a / 1e6
        return f"{sign}${mln:.0f} mil."
    return f"{sign}${a:,.0f}".replace(",", " ")


def fmt_cash_vs_debt_cs(cash: float | None, debt: float | None) -> str:
    c_num = _safe_num(cash)
    d_num = _safe_num(debt)
    if c_num is None and d_num is None:
        return "—"
    return f"{fmt_usd_billions_cs(c_num)} / {fmt_usd_billions_cs(d_num)}"


def fmt_earnings_date_cs(
    earnings_dt: date | None,
    today: date | None = None,
    *,
    short: bool = False,
) -> tuple[str, int | None]:
    if earnings_dt is None:
        return "—", None
    ref = today or _today_us_date()
    days = (earnings_dt - ref).days
    if short:
        return f"{earnings_dt.day}.{earnings_dt.month}.", days
    base = f"{earnings_dt.day}. {earnings_dt.month}."
    if days >= 0:
        return f"{base} ({_days_cs(days)})", days
    return base, days


def format_telegram_metrics_tag(metric: dict[str, Any] | None) -> str:
    """Sestaví stručný faktický štítek pro Telegram, např. [Fwd P/E 28x | -9% z High | Ern 28.1.]."""
    if not metric or metric.get("is_private"):
        return ""
    parts: list[str] = []

    fwd_pe = _safe_num(metric.get("forward_pe"))
    if fwd_pe is not None and fwd_pe > 0:
        parts.append(f"Fwd P/E {fwd_pe:.0f}x")

    from_high = _safe_num(metric.get("pct_from_52w_high"))
    if from_high is not None:
        parts.append(f"{from_high:+.0f}% z High".replace("+0%", "0%"))

    ern_date = metric.get("next_earnings_date")
    if isinstance(ern_date, date):
        short_d, days = fmt_earnings_date_cs(ern_date, short=True)
        if days is not None and 0 <= days <= 14:
            parts.append(f"Ern {short_d} ({_days_cs(days)})")
        else:
            parts.append(f"Ern {short_d}")

    if not parts:
        return ""
    return f"[{' | '.join(parts)}]"


# ==============================================================================
# YFINANCE — TVRDÁ FUNDAMENTÁLNÍ DATA A KALENDÁŘ EARNINGS
# ==============================================================================
def _extract_next_earnings_date(
    yf_ticker: Any,
    info: dict[str, Any],
    today: date,
) -> date | None:
    """Bezpečně najde nejbližší budoucí datum earnings (>= today) napříč zdroji yfinance."""
    candidates: list[date] = []

    # 1) ticker.calendar (může být dict nebo DataFrame)
    try:
        cal = yf_ticker.calendar
        if isinstance(cal, dict):
            raw_dates = cal.get("Earnings Date")
            if isinstance(raw_dates, (list, tuple)):
                for item in raw_dates:
                    d = _to_naive_date(item)
                    if d is not None:
                        candidates.append(d)
            else:
                d = _to_naive_date(raw_dates)
                if d is not None:
                    candidates.append(d)
        elif isinstance(cal, pd.DataFrame) and not cal.empty:
            if "Earnings Date" in cal.index:
                for val in cal.loc["Earnings Date"].values.flatten():
                    d = _to_naive_date(val)
                    if d is not None:
                        candidates.append(d)
            elif "Earnings Date" in cal.columns:
                for val in cal["Earnings Date"].values.flatten():
                    d = _to_naive_date(val)
                    if d is not None:
                        candidates.append(d)
    except Exception:
        pass

    # 2) info timestamps (velmi rychlé, nevyžaduje další HTTP request)
    for k in ("earningsTimestampStart", "earningsTimestamp", "earningsCallTimestampStart"):
        d = _to_naive_date(info.get(k))
        if d is not None:
            candidates.append(d)

    future = sorted(d for d in candidates if d >= today)
    if future:
        return future[0]

    # 3) Fallback přes get_earnings_dates (jen pokud calendar i info mlčí)
    try:
        edf = yf_ticker.get_earnings_dates(limit=8)
        if isinstance(edf, pd.DataFrame) and not edf.empty:
            for idx_val in edf.index:
                d = _to_naive_date(idx_val)
                if d is not None and d >= today:
                    future.append(d)
            if future:
                return sorted(future)[0]
    except Exception:
        pass

    return None


def _empty_metric_record(ticker: str, *, is_private: bool = False) -> dict[str, Any]:
    norm = normalize_stock_ticker(ticker)
    name = WATCHLIST_MAP[norm][0] if norm in WATCHLIST_MAP else norm
    return {
        "ticker": norm,
        "name": name,
        "is_private": is_private,
        "price": None,
        "high_52w": None,
        "pct_from_52w_high": None,
        "next_earnings_date": None,
        "days_to_earnings": None,
        "earnings_display": "—",
        "forward_pe": None,
        "trailing_pe": None,
        "revenue_growth_yoy": None,
        "gross_margin": None,
        "operating_margin": None,
        "free_cash_flow": None,
        "total_cash": None,
        "total_debt": None,
        "fetched_at": datetime.now(timezone.utc),
    }


CORE_HARD_METRIC_KEYS: tuple[str, ...] = (
    "forward_pe",
    "trailing_pe",
    "revenue_growth_yoy",
    "gross_margin",
    "operating_margin",
    "free_cash_flow",
)


def count_populated_hard_metrics(metrics: dict[str, Any] | None) -> int:
    """Spočítá počet naplněných klíčových tvrdých metrik včetně hotovosti/dluhu."""
    if not isinstance(metrics, dict):
        return 0
    keys = CORE_HARD_METRIC_KEYS + ("total_cash", "total_debt")
    return sum(1 for k in keys if _safe_num(metrics.get(k)) is not None)


def has_core_hard_metrics(metrics: dict[str, Any] | None) -> bool:
    """Vrátí True, pokud záznam obsahuje reálná tvrdá data (nebo jde o neveřejnou firmu)."""
    if not isinstance(metrics, dict):
        return False
    if metrics.get("is_private"):
        return True
    return any(_safe_num(metrics.get(k)) is not None for k in CORE_HARD_METRIC_KEYS)


def is_hard_metrics_complete(metrics: dict[str, Any] | None) -> bool:
    """Vrátí True, pokud je záznam dostatečně úplný pro dlouhé kešování (neveřejná firma nebo >= 3 klíčové metriky)."""
    if not isinstance(metrics, dict):
        return False
    if metrics.get("is_private"):
        return True
    core_count = sum(1 for k in CORE_HARD_METRIC_KEYS if _safe_num(metrics.get(k)) is not None)
    return core_count >= 3


def _fetch_ticker_info_with_retry(yf_ticker: Any, retry_delay: float = 0.8) -> dict[str, Any]:
    """Stáhne ticker.info s 1 opakovaným pokusem po krátké pauze při prázdném slovníku nebo chybě."""
    last_info: dict[str, Any] = {}
    for attempt in range(2):
        try:
            raw_info = yf_ticker.info
            if isinstance(raw_info, dict):
                last_info = raw_info
                if any(v is not None for v in raw_info.values()):
                    return raw_info
        except Exception:
            pass
        if attempt == 0:
            time.sleep(retry_delay)
    return last_info


def _fast_info_num(fi: Any, *keys: str) -> float | None:
    if fi is None:
        return None
    for k in keys:
        val: Any = None
        try:
            val = fi.get(k) if hasattr(fi, "get") else getattr(fi, k, None)
        except Exception:
            try:
                val = fi[k]
            except Exception:
                val = None
        num = _safe_num(val)
        if num is not None:
            return num
    return None


def _get_first_nonempty_df(yf_ticker: Any, attr_names: tuple[str, ...]) -> pd.DataFrame | None:
    for attr in attr_names:
        try:
            df = getattr(yf_ticker, attr, None)
            if isinstance(df, pd.DataFrame) and not df.empty:
                return df
        except Exception:
            continue
    return None


def _sorted_statement_cols(df: pd.DataFrame | None) -> list[tuple[date, Any]]:
    """Vrátí sloupce finančního výkazu seřazené od nejnovějšího data k nejstaršímu."""
    if df is None or not isinstance(df, pd.DataFrame) or df.empty:
        return []
    dated_cols: list[tuple[date, Any]] = []
    seen_dates: set[date] = set()
    for col in df.columns:
        d = _to_naive_date(col)
        if d is not None and d not in seen_dates:
            seen_dates.add(d)
            dated_cols.append((d, col))
    dated_cols.sort(key=lambda item: item[0], reverse=True)
    return dated_cols


def _extract_stmt_fcf(cf_df: pd.DataFrame | None, col: Any) -> float | None:
    """Vytáhne Free Cash Flow pro 1 sloupec cashflow výkazu (příp. OCF - abs(CapEx))."""
    fcf = _lookup_stmt_row_value(cf_df, col, ("free cash flow",))
    if fcf is not None:
        return fcf
    ocf = _lookup_stmt_row_value(
        cf_df,
        col,
        (
            "operating cash flow",
            "cash flow from continuing operating activities",
            "total cash from operating activities",
        ),
    )
    capex = _lookup_stmt_row_value(
        cf_df,
        col,
        (
            "capital expenditure",
            "capital expenditures",
            "purchase of ppe",
            "capital expenditure reported",
        ),
    )
    if ocf is not None and capex is not None:
        return ocf - abs(capex)
    return None


def _compute_ttm_or_latest_margin_pct(
    inc_df: pd.DataFrame | None,
    dated_cols: list[tuple[date, Any]],
    numerator_candidates: tuple[str, ...],
    revenue_candidates: tuple[str, ...],
) -> float | None:
    """Spočítá marži ze součtu posledních 4 kvartálů (TTM); při menším počtu použije nejnovější dostupný."""
    pairs: list[tuple[float, float]] = []
    for _, col in dated_cols:
        num_val = _lookup_stmt_row_value(inc_df, col, numerator_candidates)
        rev_val = _lookup_stmt_row_value(inc_df, col, revenue_candidates)
        if num_val is not None and rev_val is not None:
            pairs.append((num_val, rev_val))

    if len(pairs) >= 4:
        num_sum = sum(p[0] for p in pairs[:4])
        rev_sum = sum(p[1] for p in pairs[:4])
        if rev_sum > 1e-6:
            return (num_sum / rev_sum) * 100.0
    if pairs:
        num_latest, rev_latest = pairs[0]
        if rev_latest > 1e-6:
            return (num_latest / rev_latest) * 100.0
    return None


def _extract_forward_eps_from_estimates(yf_ticker: Any) -> float | None:
    """Vytáhne průměrný odhad EPS pro příští fiskální rok (+1y, příp. 0y) z ticker.earnings_estimate."""
    df = _get_first_nonempty_df(yf_ticker, ("earnings_estimate",))
    if df is None:
        return None
    try:
        col_map = {str(c).strip().lower(): c for c in df.columns}
        avg_col = None
        for cand in ("avg", "mean", "average", "estimate", "eps estimate", "epsestimate"):
            if cand in col_map:
                avg_col = col_map[cand]
                break
        if avg_col is None:
            return None

        idx_map = {str(idx).strip().lower(): idx for idx in df.index}
        for period_key in ("+1y", "1y", "next year", "nextyear", "0y", "current year"):
            real_idx = idx_map.get(period_key)
            if real_idx is not None:
                val = df.loc[real_idx, avg_col]
                if isinstance(val, pd.Series):
                    val = val.dropna().iloc[0] if not val.dropna().empty else None
                num = _safe_num(val)
                if num is not None and num > 1e-6:
                    return num

        period_col = col_map.get("period")
        if period_col is not None:
            period_ser = df[period_col].astype(str).str.strip().str.lower()
            for period_key in ("+1y", "1y", "next year", "nextyear", "0y", "current year"):
                matched = df.loc[period_ser == period_key, avg_col]
                if not matched.empty:
                    num = _safe_num(matched.iloc[0])
                    if num is not None and num > 1e-6:
                        return num
    except Exception:
        return None
    return None


def _extract_balance_sheet_cash_debt(
    bs_df: pd.DataFrame | None,
    dated_cols: list[tuple[date, Any]],
) -> tuple[float | None, float | None]:
    """Vytáhne hotovost a celkový dluh z nejnovějšího dostupného sloupce rozvahy."""
    if bs_df is None or not dated_cols:
        return None, None
    cash_val: float | None = None
    debt_val: float | None = None

    for _, col in dated_cols[:2]:
        if cash_val is None:
            cash_val = _lookup_stmt_row_value(
                bs_df,
                col,
                (
                    "cash cash equivalents and short term investments",
                    "cash and cash equivalents",
                    "cash financial",
                    "cash equivalents",
                ),
            )
        if debt_val is None:
            debt_val = _lookup_stmt_row_value(bs_df, col, ("total debt",))
            if debt_val is None:
                lt_debt = _lookup_stmt_row_value(
                    bs_df,
                    col,
                    ("long term debt", "long term debt and capital lease obligation"),
                )
                st_debt = _lookup_stmt_row_value(
                    bs_df,
                    col,
                    ("current debt", "current debt and capital lease obligation", "short term debt"),
                )
                if lt_debt is not None or st_debt is not None:
                    debt_val = (lt_debt or 0.0) + (st_debt or 0.0)
        if cash_val is not None and debt_val is not None:
            break

    return cash_val, debt_val


def fetch_ticker_hard_metrics(
    ticker: str,
    *,
    cache_ttl: int = DEFAULT_YF_CACHE_TTL,
) -> dict[str, Any]:
    """Stáhne tvrdé fundamentální metriky a nejbližší earnings pro 1 akcii přes yfinance (včetně fallbacků)."""
    norm = normalize_stock_ticker(ticker)
    if not norm:
        return _empty_metric_record(ticker)

    if is_private_ticker(norm):
        return _empty_metric_record(norm, is_private=True)

    now_ts = time.time()
    if cache_ttl > 0:
        with _YF_CACHE_LOCK:
            cached = _YF_METRICS_CACHE.get(norm)
            if cached and (now_ts - cached[0]) < cache_ttl and has_core_hard_metrics(cached[1]):
                return dict(cached[1])

    rec = _empty_metric_record(norm, is_private=False)
    if yf is None:
        return rec

    yahoo_sym = WATCHLIST_MAP[norm][3] if norm in WATCHLIST_MAP else norm
    if not yahoo_sym:
        rec["is_private"] = True
        return rec

    today = _today_us_date()
    try:
        t = yf.Ticker(yahoo_sym)
        info = _fetch_ticker_info_with_retry(t, retry_delay=0.8)

        price = _safe_num(info.get("currentPrice")) or _safe_num(info.get("regularMarketPrice"))
        high_52w = _safe_num(info.get("fiftyTwoWeekHigh"))
        market_cap = _safe_num(info.get("marketCap"))
        shares_out = _safe_num(info.get("sharesOutstanding"))

        # Rychlý fallback z fast_info, pokud info nevrátilo cenu, 52T High nebo Market Cap
        if price is None or high_52w is None or market_cap is None:
            try:
                fi = t.fast_info
                if fi is not None:
                    if price is None:
                        price = _fast_info_num(fi, "last_price", "lastPrice", "regular_market_price")
                    if high_52w is None:
                        high_52w = _fast_info_num(fi, "year_high", "yearHigh")
                    if market_cap is None:
                        market_cap = _fast_info_num(fi, "market_cap", "marketCap")
                    if shares_out is None:
                        shares_out = _fast_info_num(fi, "shares")
            except Exception:
                pass

        # Finální fallback ceny / 52T High z 1Y historie
        if price is None or high_52w is None:
            try:
                h1y = t.history(period="1y", interval="1d", auto_adjust=False)
                if isinstance(h1y, pd.DataFrame) and not h1y.empty:
                    if price is None and "Close" in h1y.columns:
                        c_ser = h1y["Close"].iloc[:, 0] if isinstance(h1y["Close"], pd.DataFrame) else h1y["Close"]
                        c_drop = c_ser.dropna()
                        if not c_drop.empty:
                            price = _safe_num(c_drop.iloc[-1])
                    if high_52w is None and "High" in h1y.columns:
                        h_ser = h1y["High"].iloc[:, 0] if isinstance(h1y["High"], pd.DataFrame) else h1y["High"]
                        h_drop = h_ser.dropna()
                        if not h_drop.empty:
                            high_52w = _safe_num(h_drop.max())
            except Exception:
                pass

        if market_cap is None and price is not None and price > 0 and shares_out is not None and shares_out > 0:
            market_cap = price * shares_out

        pct_from_high = None
        if price is not None and high_52w is not None and high_52w > 0:
            pct_from_high = ((price - high_52w) / high_52w) * 100.0

        next_ern = _extract_next_earnings_date(t, info, today)
        ern_disp, days_to_ern = fmt_earnings_date_cs(next_ern, today)

        rev_g = _safe_num(info.get("revenueGrowth"))
        gross_m = _safe_num(info.get("grossMargins"))
        oper_m = _safe_num(info.get("operatingMargins"))

        forward_pe_raw = _safe_num(info.get("forwardPE"))
        forward_pe = forward_pe_raw if (forward_pe_raw is not None and forward_pe_raw > 0) else None
        trailing_pe_raw = _safe_num(info.get("trailingPE"))
        trailing_pe = trailing_pe_raw if (trailing_pe_raw is not None and trailing_pe_raw > 0) else None

        revenue_growth_yoy = (rev_g * 100.0) if rev_g is not None else None
        gross_margin = (gross_m * 100.0) if gross_m is not None else None
        operating_margin = (oper_m * 100.0) if oper_m is not None else None
        free_cash_flow = _safe_num(info.get("freeCashflow"))
        total_cash = _safe_num(info.get("totalCash"))
        total_debt = _safe_num(info.get("totalDebt"))

        # --- AUTOMATICKÝ FALLBACK Z FINANČNÍCH VÝKAZŮ A ODHADŮ (PŘI HTTP 429 NA ticker.info) ---
        rev_candidates = ("total revenue", "operating revenue", "revenue")
        gp_candidates = ("gross profit",)
        op_candidates = (
            "operating income",
            "total operating income as reported",
            "operating income as reported",
            "ebit",
        )
        ni_candidates = (
            "net income",
            "net income common stockholders",
            "net income continuous operations",
            "net income including noncontrolling interests",
        )

        # 1) Výsledovka (quarterly_income_stmt + příp. roční income_stmt): YoY tržby, marže, Trailing P/E
        if (
            revenue_growth_yoy is None
            or gross_margin is None
            or operating_margin is None
            or trailing_pe is None
        ):
            q_inc_df = _get_first_nonempty_df(t, ("quarterly_income_stmt", "quarterly_financials"))
            q_inc_cols = _sorted_statement_cols(q_inc_df)

            if q_inc_df is not None and q_inc_cols:
                # Růst tržeb YoY z kvartální výsledovky (poslední kvartál vs. stejný kvartál před rokem)
                if revenue_growth_yoy is None:
                    q_revs: list[tuple[date, float]] = []
                    for d_col, col in q_inc_cols:
                        rv = _lookup_stmt_row_value(q_inc_df, col, rev_candidates)
                        if rv is not None:
                            q_revs.append((d_col, rv))
                    if len(q_revs) >= 2:
                        d0, rev0 = q_revs[0]
                        prev_yoy_rev: float | None = None
                        if len(q_revs) >= 5 and 280 <= (d0 - q_revs[4][0]).days <= 450:
                            prev_yoy_rev = q_revs[4][1]
                        else:
                            best_diff = 9999
                            for dk, rvk in q_revs[1:]:
                                gap_days = (d0 - dk).days
                                if 300 <= gap_days <= 430:
                                    diff = abs(gap_days - 365)
                                    if diff < best_diff:
                                        best_diff = diff
                                        prev_yoy_rev = rvk
                            if prev_yoy_rev is None and len(q_revs) >= 5 and d0 > q_revs[4][0]:
                                prev_yoy_rev = q_revs[4][1]
                        if prev_yoy_rev is not None and prev_yoy_rev > 1e-6:
                            revenue_growth_yoy = ((rev0 - prev_yoy_rev) / prev_yoy_rev) * 100.0

                # Hrubá a provozní marže (TTM součet posledních 4 kvartálů, příp. nejnovější dostupný)
                if gross_margin is None:
                    gross_margin = _compute_ttm_or_latest_margin_pct(
                        q_inc_df, q_inc_cols, gp_candidates, rev_candidates
                    )
                if operating_margin is None:
                    operating_margin = _compute_ttm_or_latest_margin_pct(
                        q_inc_df, q_inc_cols, op_candidates, rev_candidates
                    )

                # Trailing P/E: cena / TTM Diluted EPS, případně Market Cap / TTM Net Income
                if trailing_pe is None and price is not None and price > 0:
                    diluted_eps_vals: list[float] = []
                    for _, col in q_inc_cols:
                        ev = _lookup_stmt_row_value(q_inc_df, col, ("diluted eps",))
                        if ev is not None:
                            diluted_eps_vals.append(ev)
                    if len(diluted_eps_vals) < 4:
                        basic_eps_vals: list[float] = []
                        for _, col in q_inc_cols:
                            ev = _lookup_stmt_row_value(q_inc_df, col, ("basic eps",))
                            if ev is not None:
                                basic_eps_vals.append(ev)
                        if len(basic_eps_vals) >= 4:
                            diluted_eps_vals = basic_eps_vals
                    if len(diluted_eps_vals) >= 4:
                        ttm_eps = sum(diluted_eps_vals[:4])
                        if ttm_eps > 1e-6:
                            trailing_pe = price / ttm_eps

                if trailing_pe is None and market_cap is not None and market_cap > 0:
                    ni_vals: list[float] = []
                    for _, col in q_inc_cols:
                        nv = _lookup_stmt_row_value(q_inc_df, col, ni_candidates)
                        if nv is not None:
                            ni_vals.append(nv)
                    if len(ni_vals) >= 4:
                        ttm_ni = sum(ni_vals[:4])
                        if ttm_ni > 1e-6:
                            trailing_pe = market_cap / ttm_ni

            # Roční income_stmt fallback (např. pokud má quarterly_income_stmt jen 4 sloupce bez i+4)
            if (
                revenue_growth_yoy is None
                or gross_margin is None
                or operating_margin is None
                or trailing_pe is None
            ):
                a_inc_df = _get_first_nonempty_df(t, ("income_stmt", "financials"))
                a_inc_cols = _sorted_statement_cols(a_inc_df)
                if a_inc_df is not None and a_inc_cols:
                    if revenue_growth_yoy is None:
                        a_revs: list[float] = []
                        for _, col in a_inc_cols:
                            rv = _lookup_stmt_row_value(a_inc_df, col, rev_candidates)
                            if rv is not None:
                                a_revs.append(rv)
                        if len(a_revs) >= 2 and a_revs[1] > 1e-6:
                            revenue_growth_yoy = ((a_revs[0] - a_revs[1]) / a_revs[1]) * 100.0

                    if gross_margin is None:
                        for _, col in a_inc_cols[:2]:
                            gp = _lookup_stmt_row_value(a_inc_df, col, gp_candidates)
                            rv = _lookup_stmt_row_value(a_inc_df, col, rev_candidates)
                            if gp is not None and rv is not None and rv > 1e-6:
                                gross_margin = (gp / rv) * 100.0
                                break

                    if operating_margin is None:
                        for _, col in a_inc_cols[:2]:
                            op = _lookup_stmt_row_value(a_inc_df, col, op_candidates)
                            rv = _lookup_stmt_row_value(a_inc_df, col, rev_candidates)
                            if op is not None and rv is not None and rv > 1e-6:
                                operating_margin = (op / rv) * 100.0
                                break

                    if trailing_pe is None and price is not None and price > 0:
                        for _, col in a_inc_cols[:1]:
                            ann_eps = _lookup_stmt_row_value(a_inc_df, col, ("diluted eps", "basic eps"))
                            if ann_eps is not None and ann_eps > 1e-6:
                                trailing_pe = price / ann_eps
                                break

                    if trailing_pe is None and market_cap is not None and market_cap > 0:
                        for _, col in a_inc_cols[:1]:
                            ann_ni = _lookup_stmt_row_value(a_inc_df, col, ni_candidates)
                            if ann_ni is not None and ann_ni > 1e-6:
                                trailing_pe = market_cap / ann_ni
                                break

        # 2) Free Cash Flow (TTM) z quarterly_cashflow (příp. roční cashflow)
        if free_cash_flow is None:
            q_cf_df = _get_first_nonempty_df(t, ("quarterly_cashflow", "quarterly_cash_flow"))
            q_cf_cols = _sorted_statement_cols(q_cf_df)
            q_fcf_vals: list[float] = []
            for _, col in q_cf_cols:
                fv = _extract_stmt_fcf(q_cf_df, col)
                if fv is not None:
                    q_fcf_vals.append(fv)
            if len(q_fcf_vals) >= 4:
                free_cash_flow = sum(q_fcf_vals[:4])
            else:
                a_cf_df = _get_first_nonempty_df(t, ("cashflow", "cash_flow"))
                a_cf_cols = _sorted_statement_cols(a_cf_df)
                for _, col in a_cf_cols[:2]:
                    fv = _extract_stmt_fcf(a_cf_df, col)
                    if fv is not None:
                        free_cash_flow = fv
                        break
                if free_cash_flow is None and q_fcf_vals:
                    free_cash_flow = sum(q_fcf_vals)

        # 3) Hotovost / Dluh z quarterly_balance_sheet (příp. roční balance_sheet)
        if total_cash is None or total_debt is None:
            q_bs_df = _get_first_nonempty_df(t, ("quarterly_balance_sheet", "quarterly_balancesheet"))
            q_bs_cols = _sorted_statement_cols(q_bs_df)
            bs_cash, bs_debt = _extract_balance_sheet_cash_debt(q_bs_df, q_bs_cols)
            if total_cash is None and bs_cash is not None:
                total_cash = bs_cash
            if total_debt is None and bs_debt is not None:
                total_debt = bs_debt

            if total_cash is None or total_debt is None:
                a_bs_df = _get_first_nonempty_df(t, ("balance_sheet", "balancesheet"))
                a_bs_cols = _sorted_statement_cols(a_bs_df)
                abs_cash, abs_debt = _extract_balance_sheet_cash_debt(a_bs_df, a_bs_cols)
                if total_cash is None and abs_cash is not None:
                    total_cash = abs_cash
                if total_debt is None and abs_debt is not None:
                    total_debt = abs_debt

        # 4) Forward P/E z ticker.earnings_estimate (cena / průměrný odhad EPS pro příští fiskální rok)
        if forward_pe is None and price is not None and price > 0:
            fwd_eps = _extract_forward_eps_from_estimates(t)
            if fwd_eps is not None and fwd_eps > 1e-6:
                forward_pe = price / fwd_eps

        rec.update(
            {
                "price": price,
                "high_52w": high_52w,
                "pct_from_52w_high": pct_from_high,
                "next_earnings_date": next_ern,
                "days_to_earnings": days_to_ern,
                "earnings_display": ern_disp,
                "forward_pe": _safe_num(forward_pe),
                "trailing_pe": _safe_num(trailing_pe),
                "revenue_growth_yoy": _safe_num(revenue_growth_yoy),
                "gross_margin": _safe_num(gross_margin),
                "operating_margin": _safe_num(operating_margin),
                "free_cash_flow": _safe_num(free_cash_flow),
                "total_cash": _safe_num(total_cash),
                "total_debt": _safe_num(total_debt),
                "fetched_at": datetime.now(timezone.utc),
            }
        )
    except Exception:
        pass

    if cache_ttl > 0 and has_core_hard_metrics(rec):
        with _YF_CACHE_LOCK:
            _YF_METRICS_CACHE[norm] = (now_ts, dict(rec))

    return rec


def fetch_watchlist_hard_metrics(
    *,
    cache_ttl: int = DEFAULT_YF_CACHE_TTL,
    timeout_total: float = 45.0,
) -> dict[str, dict[str, Any]]:
    """Paralelně stáhne přehled tvrdých metrik pro všech 19 tickerů (s bezpečným timeoutem)."""
    results: dict[str, dict[str, Any]] = {}
    public_tickers: list[str] = []

    for ticker, _, _, _, ysym in WATCHLIST_SPECS:
        if ysym is None or ticker in PRIVATE_TICKERS:
            results[ticker] = _empty_metric_record(ticker, is_private=True)
        else:
            results[ticker] = _empty_metric_record(ticker, is_private=False)
            public_tickers.append(ticker)

    if yf is None or not public_tickers:
        return results

    with ThreadPoolExecutor(max_workers=6) as pool:
        futs = {
            pool.submit(fetch_ticker_hard_metrics, t, cache_ttl=cache_ttl): t
            for t in public_tickers
        }
        try:
            for fut in as_completed(futs, timeout=timeout_total):
                t = futs[fut]
                try:
                    results[t] = fut.result(timeout=1.0)
                except Exception:
                    pass
        except Exception:
            # Pokud některé tickery nestihnou celkový timeout, vrátí se bezpečně se znakem "—"
            pass

    return results


def get_upcoming_earnings_summary(
    metrics_map: dict[str, dict[str, Any]],
    within_days: int = 14,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Vrátí (earnings_do_14_dni, vsechny_nadchazejici_serazene)."""
    upcoming: list[dict[str, Any]] = []
    for ticker, _, _ in WATCHLIST:
        m = metrics_map.get(ticker)
        if not m or m.get("is_private"):
            continue
        days = m.get("days_to_earnings")
        ern_date = m.get("next_earnings_date")
        if isinstance(ern_date, date) and isinstance(days, int) and days >= 0:
            upcoming.append(m)

    upcoming.sort(key=lambda x: (x["days_to_earnings"], x["ticker"]))
    soon = [m for m in upcoming if m["days_to_earnings"] <= within_days]
    return soon, upcoming


def build_watchlist_metrics_rows(metrics_map: dict[str, dict[str, Any]]) -> list[dict[str, str]]:
    """Sestaví čisté řádky pro srovnávací tabulku všech 19 firem v app.py."""
    rows: list[dict[str, str]] = []
    for ticker, name, _ in WATCHLIST:
        m = metrics_map.get(ticker) or _empty_metric_record(ticker, is_private=is_private_ticker(ticker))
        days = m.get("days_to_earnings")
        ern_str = m.get("earnings_display", "—")
        if isinstance(days, int) and 0 <= days <= 14:
            ern_str = f"🔴 {ern_str}"
        rows.append(
            {
                "Ticker": f"{ticker} ({name})",
                "Další Earnings": ern_str,
                "Od 52T High": fmt_pct_cs(m.get("pct_from_52w_high"), decimals=1, signed=True),
                "Fwd P/E": fmt_pe_cs(m.get("forward_pe")),
                "Tržby YoY": fmt_pct_cs(m.get("revenue_growth_yoy"), decimals=1, signed=True),
                "Provozní marže": fmt_pct_cs(m.get("operating_margin"), decimals=1, signed=False),
                "FCF": fmt_usd_billions_cs(m.get("free_cash_flow")),
            }
        )
    return rows


# ==============================================================================
# YFINANCE — HISTORIE POSLEDNÍCH 6 EARNINGS VS. REÁLNÝ POHYB CENY (PEAD)
# ==============================================================================
def _extract_past_earnings_records(yf_ticker: Any, today: date) -> list[dict[str, Any]]:
    """Extrahuje minulé earnings reporty (datum, US/Eastern čas, EPS odhad, EPS skutečnost, Beat/Miss %)."""
    records: list[dict[str, Any]] = []

    # 1) Primární zdroj: get_earnings_dates (obsahuje přesné datum i hodinu BMO/AMC + EPS)
    edf = None
    try:
        edf = yf_ticker.get_earnings_dates(limit=24)
    except Exception:
        try:
            edf = yf_ticker.earnings_dates
        except Exception:
            edf = None

    if isinstance(edf, pd.DataFrame) and not edf.empty:
        col_map = {str(c).strip().lower(): c for c in edf.columns}
        est_col = col_map.get("eps estimate")
        rep_col = col_map.get("reported eps")
        surp_col = col_map.get("surprise(%)") or col_map.get("surprise %") or col_map.get("surprise")

        for idx_val, row in edf.iterrows():
            dt_et = _to_eastern_dt(idx_val)
            if dt_et is None:
                continue
            r_date = dt_et.date()
            rep_eps = _safe_num(row[rep_col]) if rep_col is not None else None
            est_eps = _safe_num(row[est_col]) if est_col is not None else None
            surp_raw = _safe_num(row[surp_col]) if surp_col is not None else None

            # Pouze již proběhlé reporty (v minulosti a se zveřejněným EPS, nebo starší než včera)
            if r_date > today:
                continue
            if r_date == today and rep_eps is None:
                continue
            if rep_eps is None and est_eps is None and surp_raw is None:
                continue
            if rep_eps is None and r_date > (today - timedelta(days=2)):
                continue

            # Přesný výpočet Beat/Miss % přímo z Reported vs Estimate (bez rizika záměny jednotek)
            surprise_pct: float | None = None
            if rep_eps is not None and est_eps is not None and abs(est_eps) > 1e-9:
                surprise_pct = ((rep_eps - est_eps) / abs(est_eps)) * 100.0
            elif surp_raw is not None:
                surprise_pct = surp_raw

            records.append(
                {
                    "dt_et": dt_et,
                    "report_date": r_date,
                    "has_time": not (dt_et.hour == 0 and dt_et.minute == 0),
                    "eps_estimate": est_eps,
                    "eps_actual": rep_eps,
                    "surprise_pct": surprise_pct,
                }
            )

    # 2) Fallback: earnings_history (pokud get_earnings_dates nic nevrátilo)
    if not records:
        try:
            eh = yf_ticker.earnings_history
            if isinstance(eh, pd.DataFrame) and not eh.empty:
                col_map = {str(c).strip().lower(): c for c in eh.columns}
                est_col = col_map.get("epsestimate") or col_map.get("eps estimate")
                rep_col = col_map.get("epsactual") or col_map.get("reported eps")
                surp_col = col_map.get("surprisepercent") or col_map.get("surprise(%)")

                for idx_val, row in eh.iterrows():
                    dt_et = _to_eastern_dt(idx_val)
                    if dt_et is None or dt_et.date() >= today:
                        continue
                    rep_eps = _safe_num(row[rep_col]) if rep_col is not None else None
                    est_eps = _safe_num(row[est_col]) if est_col is not None else None
                    surp_raw = _safe_num(row[surp_col]) if surp_col is not None else None

                    surprise_pct = None
                    if rep_eps is not None and est_eps is not None and abs(est_eps) > 1e-9:
                        surprise_pct = ((rep_eps - est_eps) / abs(est_eps)) * 100.0
                    elif surp_raw is not None:
                        # earnings_history často vrací surprisePercent jako poměr (0.05 = 5 %)
                        surprise_pct = surp_raw * 100.0 if abs(surp_raw) < 2.0 else surp_raw

                    records.append(
                        {
                            "dt_et": dt_et,
                            "report_date": dt_et.date(),
                            "has_time": False,
                            "eps_estimate": est_eps,
                            "eps_actual": rep_eps,
                            "surprise_pct": surprise_pct,
                        }
                    )
        except Exception:
            pass

    # Deduplikace podle data reportu (nejnovější první)
    records.sort(key=lambda r: r["report_date"], reverse=True)
    deduped: list[dict[str, Any]] = []
    seen_dates: set[date] = set()
    for r in records:
        d = r["report_date"]
        if d in seen_dates:
            continue
        seen_dates.add(d)
        deduped.append(r)
    return deduped


def _classify_pead_behavior(day1_pct: float | None, week_after_pct: float | None) -> str:
    if day1_pct is None:
        return "—"
    if week_after_pct is None:
        return "Čeká na +5 dnů"
    if abs(day1_pct) < 0.4:
        return "Minimální reakce"
    if abs(week_after_pct) < 0.4:
        return "Konsolidace"
    if (day1_pct > 0 and week_after_pct > 0) or (day1_pct < 0 and week_after_pct < 0):
        return "Pokračování (drift)"
    return "Návrat gapu"


def _format_eps_beat_miss(actual: float | None, estimate: float | None, surprise_pct: float | None) -> str:
    if surprise_pct is not None:
        tag = "Beat" if surprise_pct > 0.05 else ("Miss" if surprise_pct < -0.05 else "In-line")
        pct_str = fmt_pct_cs(surprise_pct, decimals=1, signed=True)
        if actual is not None and estimate is not None:
            a_s = f"{actual:.2f}".replace(".", ",")
            e_s = f"{estimate:.2f}".replace(".", ",")
            return f"{tag} {pct_str} ({a_s} vs {e_s})"
        return f"{tag} {pct_str}"
    if actual is not None:
        return f"EPS {actual:.2f}".replace(".", ",")
    return "—"


def fetch_earnings_pead_history(
    ticker: str,
    *,
    limit: int = 6,
    cache_ttl: int = DEFAULT_YF_CACHE_TTL,
) -> dict[str, Any]:
    """Spočítá historii posledních 6 Earnings spojenou s reálným pohybem ceny (Den +1 a +5 obchodních dnů)."""
    norm = normalize_stock_ticker(ticker)
    empty_out: dict[str, Any] = {
        "ticker": norm,
        "is_private": is_private_ticker(norm),
        "rows": [],
        "avg_abs_day1_pct": None,
        "avg_abs_day1_display": "—",
        "note": "",
    }
    if not norm:
        return empty_out

    if empty_out["is_private"]:
        empty_out["note"] = "Neveřejná firma bez burzovních výkazů a historie obchodování."
        return empty_out

    now_ts = time.time()
    if cache_ttl > 0:
        with _YF_CACHE_LOCK:
            cached = _YF_PEAD_CACHE.get(norm)
            if cached and (now_ts - cached[0]) < cache_ttl:
                return dict(cached[1])

    if yf is None:
        empty_out["note"] = "Knihovna yfinance není dostupná."
        return empty_out

    yahoo_sym = WATCHLIST_MAP[norm][3] if norm in WATCHLIST_MAP else norm
    if not yahoo_sym:
        empty_out["is_private"] = True
        empty_out["note"] = "Neveřejná firma bez burzovních výkazů."
        return empty_out

    today = _today_us_date()
    try:
        t = yf.Ticker(yahoo_sym)
        hist = t.history(period="3y", interval="1d", auto_adjust=True)
        if not isinstance(hist, pd.DataFrame) or hist.empty or "Close" not in hist.columns:
            empty_out["note"] = "Historická cenová data nebyla pro tento ticker nalezena."
            return empty_out

        # Normalizace cenového indexu čistě na US obchodní datetime.date (tz-safe!)
        close_col = hist["Close"].iloc[:, 0] if isinstance(hist["Close"], pd.DataFrame) else hist["Close"]
        trading_dates: list[date] = []
        closes: list[float] = []
        for idx_val, close_val in close_col.items():
            c_num = _safe_num(close_val)
            d_val = _to_naive_date(idx_val)
            if c_num is not None and c_num > 0 and d_val is not None:
                if trading_dates and trading_dates[-1] == d_val:
                    closes[-1] = c_num
                else:
                    trading_dates.append(d_val)
                    closes.append(c_num)

        if len(trading_dates) < 10:
            empty_out["note"] = "Nedostatečná cenová historie pro výpočet PEAD."
            return empty_out

        past_reports = _extract_past_earnings_records(t, today)
        rows: list[dict[str, Any]] = []

        for rep in past_reports:
            if len(rows) >= limit:
                break

            r_date: date = rep["report_date"]
            dt_et: datetime = rep["dt_et"]
            has_time: bool = rep["has_time"]

            # Správné určení Pre-report close a Den +1 (BMO před otevřením vs AMC po zavření trhu)
            idx_pre: int | None = None
            idx_d1: int | None = None
            session_tag = ""

            if has_time:
                is_amc = (dt_et.hour >= 16) or (dt_et.hour == 15 and dt_et.minute >= 55)
                is_bmo = (dt_et.hour < 9) or (dt_et.hour == 9 and dt_et.minute < 35)
                if is_amc:
                    # Report po zavření -> Pre-close je poslední seance <= r_date, Den +1 je další seance
                    pos_pre = bisect_right(trading_dates, r_date) - 1
                    pos_d1 = pos_pre + 1
                    session_tag = "AMC"
                elif is_bmo:
                    # Report před otevřením -> Den +1 je první seance >= r_date, Pre-close je předchozí seance
                    pos_d1 = bisect_left(trading_dates, r_date)
                    pos_pre = pos_d1 - 1
                    session_tag = "BMO"
                else:
                    pos_d1 = bisect_left(trading_dates, r_date)
                    pos_pre = pos_d1 - 1
                    session_tag = "INTRA"
                idx_pre, idx_d1 = pos_pre, pos_d1
            else:
                # Pokud Yahoo neuvede hodinu (00:00), urči BMO vs AMC podle toho, která ze dvou seancí nesla gap
                pos_bmo_d1 = bisect_left(trading_dates, r_date)
                pos_bmo_pre = pos_bmo_d1 - 1
                pos_amc_pre = bisect_right(trading_dates, r_date) - 1
                pos_amc_d1 = pos_amc_pre + 1

                bmo_move = (
                    abs((closes[pos_bmo_d1] - closes[pos_bmo_pre]) / closes[pos_bmo_pre])
                    if (0 <= pos_bmo_pre and pos_bmo_d1 < len(closes))
                    else -1.0
                )
                amc_move = (
                    abs((closes[pos_amc_d1] - closes[pos_amc_pre]) / closes[pos_amc_pre])
                    if (0 <= pos_amc_pre and pos_amc_d1 < len(closes))
                    else -1.0
                )
                if amc_move > bmo_move and amc_move >= 0:
                    idx_pre, idx_d1 = pos_amc_pre, pos_amc_d1
                    session_tag = "AMC*"
                else:
                    idx_pre, idx_d1 = pos_bmo_pre, pos_bmo_d1
                    session_tag = "BMO*"

            if idx_pre is None or idx_d1 is None or idx_pre < 0 or idx_d1 >= len(closes):
                continue

            day1_pct = ((closes[idx_d1] - closes[idx_pre]) / closes[idx_pre]) * 100.0
            idx_d6 = idx_d1 + 5
            week_after_pct = (
                ((closes[idx_d6] - closes[idx_d1]) / closes[idx_d1]) * 100.0
                if idx_d6 < len(closes)
                else None
            )
            behavior = _classify_pead_behavior(day1_pct, week_after_pct)

            eps_pair_str = ""
            if rep["eps_actual"] is not None and rep["eps_estimate"] is not None:
                a_s = f"{rep['eps_actual']:.2f}".replace(".", ",")
                e_s = f"{rep['eps_estimate']:.2f}".replace(".", ",")
                eps_pair_str = f"({a_s} vs {e_s})"
            elif rep["eps_actual"] is not None:
                a_s = f"{rep['eps_actual']:.2f}".replace(".", ",")
                eps_pair_str = f"(EPS {a_s})"

            rows.append(
                {
                    "report_date": r_date,
                    "date_display": r_date.strftime("%d. %m. %Y"),
                    "date_short": f"{r_date.day}. {r_date.month}. {r_date.year % 100:02d}",
                    "chart_label": f"{r_date.day}.{r_date.month}.{r_date.year % 100:02d}",
                    "session": session_tag,
                    "eps_actual": rep["eps_actual"],
                    "eps_estimate": rep["eps_estimate"],
                    "surprise_pct": rep["surprise_pct"],
                    "eps_pct_display": fmt_pct_cs(rep["surprise_pct"], decimals=1, signed=True),
                    "eps_pair_display": eps_pair_str,
                    "eps_display": _format_eps_beat_miss(
                        rep["eps_actual"], rep["eps_estimate"], rep["surprise_pct"]
                    ),
                    "day1_pct": day1_pct,
                    "day1_display": fmt_pct_cs(day1_pct, decimals=1, signed=True),
                    "week_after_pct": week_after_pct,
                    "week_after_display": fmt_pct_cs(week_after_pct, decimals=1, signed=True),
                    "behavior": behavior,
                }
            )

        valid_abs = [abs(r["day1_pct"]) for r in rows if r["day1_pct"] is not None]
        avg_abs = (sum(valid_abs) / len(valid_abs)) if valid_abs else None
        avg_disp = f"±{avg_abs:.1f} %".replace(".", ",") if avg_abs is not None else "—"

        out = {
            "ticker": norm,
            "is_private": False,
            "rows": rows,
            "avg_abs_day1_pct": avg_abs,
            "avg_abs_day1_display": avg_disp,
            "note": "" if rows else "Historie proběhlých earnings nebyla u tohoto tickeru dostupná.",
        }
        if cache_ttl > 0 and rows:
            with _YF_CACHE_LOCK:
                _YF_PEAD_CACHE[norm] = (now_ts, dict(out))
        return out
    except Exception:
        empty_out["note"] = "Nepodařilo se načíst historii earnings z Yahoo Finance."
        return empty_out


# ==============================================================================
# YFINANCE — HISTORIE KVARTÁLNÍCH METRIK (TRŽBY, MARŽE, FREE CASH FLOW)
# ==============================================================================
def _lookup_stmt_row_value(
    df: pd.DataFrame | None,
    col: Any,
    row_candidates: tuple[str, ...],
) -> float | None:
    """Bezpečně vytáhne číselnou hodnotu z řádku finančního výkazu (case-insensitive)."""
    if df is None or not isinstance(df, pd.DataFrame) or df.empty or col is None:
        return None
    if col not in df.columns:
        return None
    idx_map = {str(idx).strip().lower(): idx for idx in df.index}
    for name in row_candidates:
        real_idx = idx_map.get(name.lower())
        if real_idx is not None:
            val = df.loc[real_idx, col]
            if isinstance(val, pd.Series):
                val = val.dropna().iloc[0] if not val.dropna().empty else None
            num = _safe_num(val)
            if num is not None:
                return num
    return None


def _match_nearest_col(target_date: date, date_to_col: dict[date, Any], max_gap_days: int = 10) -> Any:
    if target_date in date_to_col:
        return date_to_col[target_date]
    best_col = None
    best_gap = max_gap_days + 1
    for d, col in date_to_col.items():
        gap = abs((d - target_date).days)
        if gap < best_gap:
            best_gap = gap
            best_col = col
    return best_col


def _format_margin_pair_cs(gross_pct: float | None, oper_pct: float | None) -> str:
    g = _safe_num(gross_pct)
    o = _safe_num(oper_pct)
    if g is None and o is None:
        return "—"
    g_s = f"{g:.1f}".replace(".", ",") if g is not None else "—"
    o_s = f"{o:.1f}".replace(".", ",") if o is not None else "—"
    return f"{g_s} / {o_s} %"


def _quarter_label(d: date) -> str:
    q = ((d.month - 1) // 3) + 1
    return f"Q{q} {d.year % 100:02d}"


def fetch_quarterly_metrics_history(
    ticker: str,
    *,
    limit: int = 6,
    cache_ttl: int = DEFAULT_YF_CACHE_TTL,
) -> dict[str, Any]:
    """Stáhne historii posledních 4–6 čtvrtletních výkazů z yfinance (Tržby, Hrubá/Provozní marže, FCF)."""
    norm = normalize_stock_ticker(ticker)
    empty_out: dict[str, Any] = {
        "ticker": norm,
        "is_private": is_private_ticker(norm),
        "rows": [],
        "note": "",
    }
    if not norm:
        return empty_out

    if empty_out["is_private"]:
        empty_out["note"] = "Neveřejná firma bez burzovních čtvrtletních výkazů."
        return empty_out

    now_ts = time.time()
    if cache_ttl > 0:
        with _YF_CACHE_LOCK:
            cached = _YF_QUARTERLY_CACHE.get(norm)
            if cached and (now_ts - cached[0]) < cache_ttl:
                return dict(cached[1])

    if yf is None:
        empty_out["note"] = "Knihovna yfinance není dostupná."
        return empty_out

    yahoo_sym = WATCHLIST_MAP[norm][3] if norm in WATCHLIST_MAP else norm
    if not yahoo_sym:
        empty_out["is_private"] = True
        empty_out["note"] = "Neveřejná firma bez burzovních čtvrtletních výkazů."
        return empty_out

    try:
        t = yf.Ticker(yahoo_sym)

        inc_df: pd.DataFrame | None = None
        for attr in ("quarterly_income_stmt", "quarterly_financials"):
            try:
                cand_df = getattr(t, attr, None)
                if isinstance(cand_df, pd.DataFrame) and not cand_df.empty:
                    inc_df = cand_df
                    break
            except Exception:
                continue

        cf_df: pd.DataFrame | None = None
        for attr in ("quarterly_cashflow", "quarterly_cash_flow"):
            try:
                cand_df = getattr(t, attr, None)
                if isinstance(cand_df, pd.DataFrame) and not cand_df.empty:
                    cf_df = cand_df
                    break
            except Exception:
                continue

        if inc_df is None and cf_df is None:
            empty_out["note"] = "Čtvrtletní výkazy nejsou pro tento ticker v Yahoo Finance dostupné."
            return empty_out

        inc_cols: dict[date, Any] = {}
        if inc_df is not None:
            for col in inc_df.columns:
                d = _to_naive_date(col)
                if d is not None:
                    inc_cols[d] = col

        cf_cols: dict[date, Any] = {}
        if cf_df is not None:
            for col in cf_df.columns:
                d = _to_naive_date(col)
                if d is not None:
                    cf_cols[d] = col

        # Sloučení dostupných období (primárně dle výsledovky, doplněno o cashflow)
        all_dates: list[date] = sorted(inc_cols.keys(), reverse=True)
        for d in sorted(cf_cols.keys(), reverse=True):
            if _match_nearest_col(d, inc_cols, max_gap_days=10) is None:
                all_dates.append(d)
        all_dates = sorted(set(all_dates), reverse=True)

        raw_periods: list[dict[str, Any]] = []
        for p_date in all_dates:
            i_col = _match_nearest_col(p_date, inc_cols, max_gap_days=10)
            c_col = _match_nearest_col(p_date, cf_cols, max_gap_days=10)

            revenue = _lookup_stmt_row_value(
                inc_df,
                i_col,
                ("total revenue", "operating revenue", "revenue"),
            )
            gross_profit = _lookup_stmt_row_value(
                inc_df,
                i_col,
                ("gross profit",),
            )
            operating_income = _lookup_stmt_row_value(
                inc_df,
                i_col,
                (
                    "operating income",
                    "total operating income as reported",
                    "operating income as reported",
                    "ebit",
                ),
            )

            fcf = _lookup_stmt_row_value(
                cf_df,
                c_col,
                ("free cash flow",),
            )
            if fcf is None:
                ocf = _lookup_stmt_row_value(
                    cf_df,
                    c_col,
                    (
                        "operating cash flow",
                        "cash flow from continuing operating activities",
                        "total cash from operating activities",
                    ),
                )
                capex = _lookup_stmt_row_value(
                    cf_df,
                    c_col,
                    (
                        "capital expenditure",
                        "capital expenditures",
                        "purchase of ppe",
                        "capital expenditure reported",
                    ),
                )
                if ocf is not None and capex is not None:
                    fcf = ocf - abs(capex)

            # Přeskoč zcela prázdný sloupec bez tržeb i bez FCF
            if revenue is None and fcf is None and operating_income is None:
                continue

            gross_margin_pct: float | None = None
            if gross_profit is not None and revenue is not None and abs(revenue) > 1e-6:
                gross_margin_pct = (gross_profit / revenue) * 100.0

            oper_margin_pct: float | None = None
            if operating_income is not None and revenue is not None and abs(revenue) > 1e-6:
                oper_margin_pct = (operating_income / revenue) * 100.0

            raw_periods.append(
                {
                    "period_date": p_date,
                    "quarter_label": _quarter_label(p_date),
                    "period_month_label": f"{p_date.month:02d}/{p_date.year}",
                    "revenue": revenue,
                    "revenue_bn": (revenue / 1e9) if revenue is not None else None,
                    "revenue_display": fmt_usd_billions_cs(revenue),
                    "gross_margin_pct": gross_margin_pct,
                    "operating_margin_pct": oper_margin_pct,
                    "margins_display": _format_margin_pair_cs(gross_margin_pct, oper_margin_pct),
                    "fcf": fcf,
                    "fcf_bn": (fcf / 1e9) if fcf is not None else None,
                    "fcf_display": fmt_usd_billions_cs(fcf),
                }
            )

        # Výpočet změny tržeb (YoY pokud je dostupný i+4, jinak QoQ pokud je i+1)
        for idx, item in enumerate(raw_periods):
            rev = item["revenue"]
            rev_chg_pct: float | None = None
            rev_chg_tag = ""
            if rev is not None:
                if idx + 4 < len(raw_periods):
                    prev_yoy = raw_periods[idx + 4]["revenue"]
                    if prev_yoy is not None and prev_yoy > 1e-6:
                        rev_chg_pct = ((rev - prev_yoy) / prev_yoy) * 100.0
                        rev_chg_tag = "YoY"
                if rev_chg_pct is None and idx + 1 < len(raw_periods):
                    prev_qoq = raw_periods[idx + 1]["revenue"]
                    if prev_qoq is not None and prev_qoq > 1e-6:
                        rev_chg_pct = ((rev - prev_qoq) / prev_qoq) * 100.0
                        rev_chg_tag = "QoQ"
            item["rev_chg_pct"] = rev_chg_pct
            item["rev_chg_tag"] = rev_chg_tag
            item["rev_chg_display"] = (
                f"{fmt_pct_cs(rev_chg_pct, decimals=1, signed=True)} {rev_chg_tag}"
                if rev_chg_pct is not None
                else ""
            )

        selected = raw_periods[:limit]

        # Pojistka proti kolizi popisků na ose X (např. 52/53týdenní fiskální rok)
        seen_labels: dict[str, int] = {}
        for item in selected:
            lbl = item["quarter_label"]
            seen_labels[lbl] = seen_labels.get(lbl, 0) + 1
        for item in selected:
            if seen_labels.get(item["quarter_label"], 0) > 1:
                item["quarter_label"] = item["period_month_label"]

        out = {
            "ticker": norm,
            "is_private": False,
            "rows": selected,
            "note": "" if selected else "Čtvrtletní výkazy neobsahují dostatek dat.",
        }
        if cache_ttl > 0 and selected:
            with _YF_CACHE_LOCK:
                _YF_QUARTERLY_CACHE[norm] = (now_ts, dict(out))
        return out
    except Exception:
        empty_out["note"] = "Nepodařilo se načíst čtvrtletní výkazy z Yahoo Finance."
        return empty_out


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
    """Stáhne živé makro RSS + RSS zprávy pro všech 19 firem bez zahlcení Google News (429)."""
    macro_articles: list[dict[str, Any]] = []
    ticker_articles: dict[str, list[dict[str, Any]]] = {t: [] for t, _, _ in WATCHLIST}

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
            sources.append({"title": f"[MAKRO | {item['date_str']}] {item['title']}", "uri": uri})
    for ticker, _, _ in WATCHLIST:
        for item in ticker_articles.get(ticker, [])[:2]:
            uri = item["uri"]
            if uri not in seen_uris:
                seen_uris.add(uri)
                sources.append({"title": f"[{ticker} | {item['date_str']}] {item['title']}", "uri": uri})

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
# PROMPTY (TVRDÁ DATA + KALENDÁŘ EARNINGS + PEAD + ŽIVÉ RSS)
# ==============================================================================
def _format_hard_metrics_for_radar_prompt(metrics_map: dict[str, dict[str, Any]]) -> str:
    lines: list[str] = ["=== TVRDÁ FUNDAMENTÁLNÍ DATA A KALENDÁŘ EARNINGS (YFINANCE) ==="]
    soon, _ = get_upcoming_earnings_summary(metrics_map, within_days=14)
    if soon:
        soon_str = ", ".join(f"{m['ticker']} ({m['earnings_display']})" for m in soon)
        lines.append(f"⚠️ EARNINGS DO 14 DNÍ (povinně označit 🔴 a zdůraznit): {soon_str}")
    else:
        lines.append("Žádná ze sledovaných veřejných firem nemá v datech Earnings v nejbližších 14 dnech.")

    for idx, (ticker, name, _, _, _) in enumerate(WATCHLIST_SPECS, start=1):
        m = metrics_map.get(ticker)
        if not m or m.get("is_private"):
            lines.append(f"{idx}. {ticker} ({name}): neveřejná firma (bez burzovních výkazů yfinance)")
            continue
        alert = " [⚠️ EARNINGS DO 14 DNÍ!]" if isinstance(m.get("days_to_earnings"), int) and 0 <= m["days_to_earnings"] <= 14 else ""
        lines.append(
            f"{idx}. {ticker} ({name}): "
            f"Earnings={m.get('earnings_display', '—')}{alert} | "
            f"Od 52T High={fmt_pct_cs(m.get('pct_from_52w_high'), signed=True)} | "
            f"Fwd P/E={fmt_pe_cs(m.get('forward_pe'))} | "
            f"Trl P/E={fmt_pe_cs(m.get('trailing_pe'))} | "
            f"Tržby YoY={fmt_pct_cs(m.get('revenue_growth_yoy'), signed=True)} | "
            f"Hrubá marže={fmt_pct_cs(m.get('gross_margin'))} | "
            f"Prov. marže={fmt_pct_cs(m.get('operating_margin'))} | "
            f"FCF={fmt_usd_billions_cs(m.get('free_cash_flow'))} | "
            f"Hotovost/Dluh={fmt_cash_vs_debt_cs(m.get('total_cash'), m.get('total_debt'))}"
        )
    return "\n".join(lines)


def _format_rss_context_for_radar(rss_bundle: dict[str, Any]) -> str:
    lines: list[str] = ["=== ŽIVÉ MAKRO ZPRÁVY (YAHOO FINANCE + GOOGLE NEWS RSS, POSLEDNÍCH 7 DNÍ) ==="]
    macro_items = rss_bundle.get("macro") or []
    if macro_items:
        for it in macro_items:
            lines.append(f"- [{it['date_str']} | {it['source']}] {it['title']}")
    else:
        lines.append("- (Nepodařilo se načíst makro RSS zprávy.)")

    lines.append("\n=== ŽIVÉ ZPRÁVY PODLE FIREM (POSLEDNÍCH 14 DNÍ) ===")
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


def build_quick_radar_prompt(
    rss_bundle: dict[str, Any],
    metrics_map: dict[str, dict[str, Any]] | None = None,
) -> str:
    """Vytvoří prompt pro Rychlý radar všech 19 firem s tvrdými daty a živými RSS zprávami."""
    today = _today_iso_cs()
    hard_block = _format_hard_metrics_for_radar_prompt(metrics_map or {})
    rss_context = _format_rss_context_for_radar(rss_bundle)
    return (
        f"Dnešní datum: {today}.\n"
        "Níže máš čerstvě stažená tvrdá fundamentální data a kalendář Earnings (yfinance) "
        "a živé RSS zprávy z posledních 7–14 dní pro makro situaci a všech 19 firem mého watchlistu.\n\n"
        f"{hard_block}\n\n"
        f"{rss_context}\n\n"
        "ÚKOL — ZPRACUJ PŘEHLEDNÝ FUNDAMENTÁLNÍ RADAR V PŘESNĚ TOMTO FORMÁTU (ČESKY, BEZ OMÁČKY):\n\n"
        "### Makro shrnutí\n"
        "- [Odrážka 1: nejdůležitější makro téma posledních dní pro US trh / AI / čipy / energie]\n"
        "- [Odrážka 2: měnová politika, sazby, inflace, cla nebo geopolitika s dopadem na watchlist]\n"
        "- [Odrážka 3: klíčový sektorový vývoj / tok kapitálu v klíčových sektorech watchlistu]\n\n"
        "### Watchlist radar (19 firem)\n"
        "Pro KAŽDOU z 19 firem v přesném pořadí (1 až 19 výše) vypiš právě jeden řádek ve formátu:\n"
        "[SEMAFOR] **TICKER (Název)** — 1–2 věcné věty o nejzásadnější fundamentální zprávě "
        "za posledních 7–14 dní a případně o blížících se Earnings (pokud jsou do 14 dní, vždy je zdůrazni).\n\n"
        "PŘÍSNÁ PRAVIDLA:\n"
        "- Semafory: 🟢 klid / standardní či pozitivní vývoj | 🟡 sledovat (katalyzátor, zakázka, regulace) | "
        "🔴 red flag NEBO blížící se Earnings do 14 dní.\n"
        "- VŽDY vypiš přesný ticker i název u každé z 19 firem (např. **VRT (Vertiv)**, **SPCX (SpaceX (včetně xAI))**, **ANT (Anthropic)**).\n"
        "- Do textové věty NEVKLÁDEJ hranaté závorky s metrikami (ty doplní systém), zaměř se čistě na věcný fundament a zprávy.\n"
        "- ZÁKAZ technické analýzy a ZÁKAZ rad kup/prodej.\n"
        "- U SPCX informuj výhradně o SpaceX včetně xAI (nikdy SPAC ETF). Vypiš všech 19 firem bez výjimky."
    )


def _format_cash_debt_with_ratio_cs(cash: Any, debt: Any) -> str:
    """Bezpečně naformátuje Hotovost / Dluh včetně poměru (ošetřuje None/NaN a dělení nulou)."""
    base = fmt_cash_vs_debt_cs(cash, debt)
    c_num = _safe_num(cash)
    d_num = _safe_num(debt)
    if c_num is not None and d_num is not None:
        if d_num > 1e-6:
            ratio = c_num / d_num
            ratio_s = f"{ratio:.2f}".replace(".", ",")
            return f"{base} (poměr Hotovost/Dluh: {ratio_s}x)"
        if abs(d_num) <= 1e-6:
            return f"{base} (bez dluhu)"
    return base


def _format_rss_context_for_detail(
    norm: str,
    company_name: str,
    rss_bundle: dict[str, Any] | None,
) -> list[str]:
    rss_lines: list[str] = [f"\n=== DOPLŇKOVÉ ŽIVÉ RSS ZPRÁVY PRO {norm} ({company_name}) ==="]
    grouped = (rss_bundle or {}).get("grouped") or {}
    if not grouped:
        rss_lines.append("- Žádné doplňkové RSS zprávy.")
        return rss_lines
    for section_label, items in grouped.items():
        rss_lines.append(f"\n[{section_label}]")
        if items:
            for it in items:
                extra = f" — {it['summary']}" if it.get("summary") else ""
                rss_lines.append(f"- [{it['date_str']} | {it['source']}] {it['title']}{extra}")
        else:
            rss_lines.append("- Žádné nové RSS zprávy v této kategorii.")
    return rss_lines


def build_detailed_fundamental_prompt(
    ticker: str,
    rss_bundle: dict[str, Any],
    metrics: dict[str, Any] | None = None,
    pead: dict[str, Any] | None = None,
    quarterly: dict[str, Any] | None = None,
) -> str:
    """Vytvoří prompt pro Detailní fundamentální rozbor 1 akcie s tvrdými daty, PEAD a živými RSS."""
    today = _today_iso_cs()
    norm = normalize_stock_ticker(ticker)
    if norm in WATCHLIST_MAP:
        company_name, note, _, _ = WATCHLIST_MAP[norm]
        identity = f"{norm} — {company_name} ({note})"
    else:
        company_name = norm
        identity = f"{norm} (veřejně obchodovaná společnost)"

    m = metrics if isinstance(metrics, dict) else {}
    days_ern = m.get("days_to_earnings")
    ern_warn = (
        " ⚠️ POZOR: EARNINGS DO 14 DNÍ — VÝRAZNĚ ZDŮRAZNI RIZIKO!"
        if isinstance(days_ern, int) and 0 <= days_ern <= 14
        else ""
    )
    ern_disp = str(m.get("earnings_display") or "—")
    avg_jump_disp = str((pead or {}).get("avg_abs_day1_display") or "—")
    extra_ipo_note = (
        " U nově zalistované akcie (IPO 2026) zohledni také případné lockup expirace, riziko ředění (dilution) a krátkou burzovní historii."
        if norm in IPO_LOCKUP_TICKERS
        else ""
    )

    # Kompletní blok tvrdých metrik (ošetřený proti None / NaN)
    hard_lines: list[str] = [
        f"=== TVRDÁ FUNDAMENTÁLNÍ DATA (YFINANCE) PRO {norm} ===",
        f"- Aktuální cena: {fmt_usd_price_cs(m.get('price'))} | 52T High: {fmt_usd_price_cs(m.get('high_52w'))} | Vzdálenost od 52T High: {fmt_pct_cs(m.get('pct_from_52w_high'), signed=True)}",
        f"- Trailing P/E: {fmt_pe_cs(m.get('trailing_pe'))} | Forward P/E: {fmt_pe_cs(m.get('forward_pe'))}",
        f"- Růst tržeb YoY: {fmt_pct_cs(m.get('revenue_growth_yoy'), signed=True)}",
        f"- Hrubá marže: {fmt_pct_cs(m.get('gross_margin'))} | Provozní marže: {fmt_pct_cs(m.get('operating_margin'))}",
        f"- Free Cash Flow (TTM): {fmt_usd_billions_cs(m.get('free_cash_flow'))}",
        f"- Hotovost / Dluh: {_format_cash_debt_with_ratio_cs(m.get('total_cash'), m.get('total_debt'))}",
        f"- Nejbližší Earnings: {ern_disp}{ern_warn}",
        f"- Historický průměrný skok v Den +1 (PEAD): {avg_jump_disp}",
    ]

    if pead and pead.get("rows"):
        hard_lines.append(
            f"\n=== HISTORIE POSLEDNÍCH {len(pead['rows'])} EARNINGS (PEAD — PRŮMĚRNÝ SKOK DEN +1: {avg_jump_disp}) ==="
        )
        for r in pead["rows"]:
            hard_lines.append(
                f"- {r.get('date_display', '—')} ({r.get('session', '')}): EPS {r.get('eps_display', '—')} | "
                f"Den +1: {r.get('day1_display', '—')} | Další týden (+5 dnů): {r.get('week_after_display', '—')} | {r.get('behavior', '—')}"
            )

    if quarterly and quarterly.get("rows"):
        hard_lines.append(
            f"\n=== KVARTÁLNÍ VÝVOJ METRIK (POSLEDNÍCH {len(quarterly['rows'])} KVARTÁLŮ) ==="
        )
        for q in quarterly["rows"]:
            chg = f" ({q['rev_chg_display']})" if q.get("rev_chg_display") else ""
            hard_lines.append(
                f"- {q.get('quarter_label', '—')}: Tržby {q.get('revenue_display', '—')}{chg} | "
                f"Hrubá/Prov. marže {q.get('margins_display', '—')} | FCF {q.get('fcf_display', '—')}"
            )

    rss_lines = _format_rss_context_for_detail(norm, company_name, rss_bundle)

    return (
        f"Dnešní datum: {today}.\n"
        f"Vypracuj věcný, hloubkový fundamentální rozbor společnosti: {identity}.\n"
        "Vycházej z přiložených tvrdých dat (yfinance), historie reakcí na earnings (PEAD), kvartálního vývoje, "
        "doplňkových RSS zpráv a aktivně si přes Google Search ověř nejčerstvější výsledky, guidance a aktuální zprávy.\n\n"
        + "\n".join(hard_lines)
        + "\n"
        + "\n".join(rss_lines)
        + "\n\n"
        "POŽADOVANÁ STRUKTURA VÝSTUPU (ČESKY, STRUČNĚ, KONKRÉTNĚ, BEZ OMÁČKY):\n\n"
        f"## {norm} — {company_name}\n\n"
        "### a) Aktuální zprávy a katalyzátory\n"
        "- 3–5 konkrétních bodů z živého vyhledávání a RSS (čerstvé výsledky, guidance, produkty, zakázky, kapacity, partnerství, regulace).\n\n"
        "### b) Tvrdá čísla vs. aktuální vývoj (valuace, růst, marže, rozvaha)\n"
        "- Aktivně porovnej přiložená tvrdá čísla s realitou byznysu:\n"
        "  * Valuace (Trailing P/E, Forward P/E, vzdálenost od 52T High) vs. tempo růstu tržeb YoY — upozorni na případný rozpor.\n"
        "  * Hrubá a provozní marže a tvorba Free Cash Flow (TTM) — zhodnoť kvalitu ziskovosti či tlak na marže.\n"
        "  * Rozvaha (Hotovost / Dluh) — zhodnoť finanční polštář nebo dluhové riziko.\n"
        "- Chybějící metriky („—“) si nevymýšlej.\n\n"
        "### c) Nejbližší Earnings a historický kontext PEAD\n"
        "- Přesné datum nejbližších výsledků a odpočet dnů (pokud do 14 dní, výrazně na riziko upozorni), "
        "co trh sleduje a jaký je historický průměrný skok v Den +1 (PEAD) — čistě statisticky, bez TA.\n\n"
        "### d) Hlavní fundamentální rizika / red flags\n"
        f"- 3–5 konkrétních fundamentálních rizik (konkurence, koncentrace zákazníků, tlak na marže, zadlužení, regulace, exekuce, riziko Earnings).{extra_ipo_note}\n\n"
        "### e) Verdikt k fundamentu vs. číslům\n"
        "- 2–3 věcné věty shrnující poměr mezi silou fundamentu, tvrdými čísly a hlavními riziky (přísně BEZ investičních doporučení typu „kup/prodej“).\n\n"
        "PŘIPOMÍNKA: ZÁKAZ technické analýzy a ZÁKAZ rad kup/prodej."
    )


# ==============================================================================
# NORMALIZACE TICKERŮ A OBOHACENÍ RADARU O TVRDÉ ŠTÍTKY (PRO TELEGRAM)
# ==============================================================================
def enrich_radar_text_with_metrics(
    md_text: str,
    metrics_map: dict[str, dict[str, Any]],
) -> str:
    """Zajistí u každé firmy přesný ticker (např. VRT (Vertiv)) a doplní faktický štítek [Fwd P/E ...]."""
    out_lines: list[str] = []
    # Mapování pro rozpoznání firmy na řádku watchlistu (ticker nebo název)
    lookup_specs = [
        (ticker, name, format_telegram_metrics_tag(metrics_map.get(ticker)))
        for ticker, name, _ in WATCHLIST
    ]

    aliases: dict[str, tuple[str, ...]] = {
        "SPCX": ("spacex", "xai"),
        "UNH": ("unitedhealth",),
        "MU": ("micron",),
        "META": ("meta",),
        "GOOG": ("alphabet", "google"),
        "TSM": ("tsmc", "taiwan semiconductor"),
    }

    for raw_line in (md_text or "").splitlines():
        line = raw_line
        stripped = line.strip()
        # Hledáme řádky se semaforem (🟢 / 🟡 / 🔴)
        m_sem = re.match(r"^(?:[-*•]\s*)?([🟢🟡🔴])\s+(.*)$", stripped)
        if m_sem:
            sem, rest = m_sem.group(1), m_sem.group(2).strip()
            # Rozděl na hlavičku firmy a popis oddělený pomlčkou (—, –, - nebo :)
            m_parts = re.match(r"^(.+?)\s*(?:—|–|\s-\s|:)\s*(.*)$", rest)
            head = m_parts.group(1).strip() if m_parts else rest
            desc = m_parts.group(2).strip() if m_parts else ""
            head_clean = re.sub(r"[*_`]", "", head).strip()
            head_low = head_clean.lower()

            matched = None
            for ticker, name, tag in lookup_specs:
                ticker_hit = bool(re.match(rf"^{re.escape(ticker)}\b", head_clean, flags=re.IGNORECASE))
                name_hit = name.lower() in head_low
                alias_hit = any(a in head_low for a in aliases.get(ticker, ()))
                if ticker_hit or name_hit or alias_hit:
                    matched = (ticker, name, tag)
                    break

            if matched:
                ticker, name, tag = matched
                tag_part = f" {tag}" if tag else ""
                canonical = f"**{ticker} ({name})**"
                if desc:
                    # Odstraň případný duplicitní štítek v hranatých závorkách na začátku popisu
                    desc_clean = re.sub(r"^\[[^\]]{4,80}\]\s*(?:—|–|-)?\s*", "", desc).strip()
                    line = f"{sem} {canonical}{tag_part} — {desc_clean}"
                else:
                    line = f"{sem} {canonical}{tag_part}"

        out_lines.append(line)

    return "\n".join(out_lines)


# ==============================================================================
# VOLÁNÍ GEMINI API (OFICIÁLNÍ SDK google-genai + GOOGLE SEARCH GROUNDING + FALLBACK)
# ==============================================================================
def _extract_error_detail(resp: requests.Response) -> tuple[str, str]:
    """Bezpečně vytáhne (reason, message) z chybové odpovědi API bez úniku klíče."""
    try:
        data = resp.json()
        if isinstance(data, list) and data:
            data = data[0]
        err = data.get("error", {}) if isinstance(data, dict) else {}
        msg = str(err.get("message", "") or "").strip()
        reason = str(err.get("status", "") or "").strip()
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


def _extract_rest_grounding_sources(payload: dict[str, Any]) -> list[dict[str, str]]:
    """Vytáhne webové zdroje z groundingMetadata (REST odpověď)."""
    sources: list[dict[str, str]] = []
    seen: set[str] = set()
    try:
        candidates = payload.get("candidates") or []
        if not candidates:
            return []
        gm = candidates[0].get("groundingMetadata") or {}
        for chunk in gm.get("groundingChunks") or []:
            web = chunk.get("web") if isinstance(chunk, dict) else None
            if not isinstance(web, dict):
                continue
            uri = str(web.get("uri") or "").strip()
            title = str(web.get("title") or "Web zdroj").strip()
            if uri and uri not in seen:
                seen.add(uri)
                sources.append({"title": f"[Web] {title}", "uri": uri})
    except Exception:
        return []
    return sources


def _extract_sdk_response_text_and_sources(response: Any) -> tuple[str, list[dict[str, str]]]:
    """Bezpečně vytáhne text i Google Search grounding zdroje z odpovědi google-genai SDK."""
    text = ""
    candidates = getattr(response, "candidates", None) or []
    if candidates:
        cand0 = candidates[0]
        content = getattr(cand0, "content", None)
        parts = getattr(content, "parts", None) or []
        chunks = [
            str(getattr(p, "text", "") or "")
            for p in parts
            if getattr(p, "text", None) and not getattr(p, "thought", False)
        ]
        text = "\n".join(c.strip() for c in chunks if c.strip()).strip()

    if not text:
        try:
            raw_t = getattr(response, "text", None)
            if raw_t:
                text = str(raw_t).strip()
        except Exception:
            text = ""

    if not text:
        finish = getattr(candidates[0], "finish_reason", "UNKNOWN") if candidates else "EMPTY"
        raise RuntimeError(f"Gemini vrátil prázdný text (finishReason: {finish}).")

    web_sources: list[dict[str, str]] = []
    seen_uris: set[str] = set()
    try:
        if candidates:
            gm = getattr(candidates[0], "grounding_metadata", None)
            g_chunks = getattr(gm, "grounding_chunks", None) or []
            for ch in g_chunks:
                web = getattr(ch, "web", None)
                if web is None:
                    continue
                uri = str(getattr(web, "uri", "") or "").strip()
                title = str(getattr(web, "title", "") or "Web zdroj").strip()
                if uri and uri not in seen_uris:
                    seen_uris.add(uri)
                    web_sources.append({"title": f"[Web] {title}", "uri": uri})
    except Exception:
        pass

    return text, web_sources


def _classify_gemini_exception(exc: Exception) -> tuple[int | None, str, str]:
    """Vytáhne (http_code, status_upper, message) z google-genai APIError nebo obecné výjimky."""
    code_raw = getattr(exc, "code", None)
    if code_raw is None:
        code_raw = getattr(exc, "status_code", None)
    try:
        code = int(code_raw) if code_raw is not None else None
    except (TypeError, ValueError):
        code = None

    status = str(getattr(exc, "status", "") or "").strip().upper()
    msg = str(getattr(exc, "message", "") or str(exc) or "").strip()
    low = f"{status} {msg}".lower()

    if code is None:
        if "404" in low or "not_found" in low or "not found" in low:
            code = 404
        elif "429" in low or "resource_exhausted" in low or "quota" in low or "rate limit" in low:
            code = 429
        elif "403" in low or "permission_denied" in low:
            code = 403
        elif "401" in low or "unauthenticated" in low or "api_key_invalid" in low:
            code = 401
        elif "503" in low or "unavailable" in low:
            code = 503
        elif "400" in low or "invalid_argument" in low:
            code = 400

    return code, status, msg[:260]


def _is_invalid_api_key_error(code: int | None, status: str, msg: str) -> bool:
    low = f"{status} {msg}".lower()
    if code == 401:
        return True
    if "api_key_invalid" in low or "api key not valid" in low or "invalid api key" in low:
        return True
    return False


def _call_single_model_sdk(
    client: Any,
    model: str,
    user_prompt: str,
    *,
    temperature: float,
    max_output_tokens: int,
    use_google_search: bool,
) -> tuple[str, list[dict[str, str]]]:
    config_kwargs: dict[str, Any] = {
        "system_instruction": SYSTEM_INSTRUCTION,
        "temperature": temperature,
        "max_output_tokens": max_output_tokens,
    }
    if use_google_search:
        config_kwargs["tools"] = [
            genai_types.Tool(google_search=genai_types.GoogleSearch())
        ]
    config = genai_types.GenerateContentConfig(**config_kwargs)
    response = client.models.generate_content(
        model=model,
        contents=user_prompt,
        config=config,
    )
    return _extract_sdk_response_text_and_sources(response)


def _call_single_model_rest(
    api_key: str,
    model: str,
    user_prompt: str,
    *,
    timeout: int,
    temperature: float,
    max_output_tokens: int,
    use_google_search: bool,
) -> tuple[str, list[dict[str, str]]]:
    payload: dict[str, Any] = {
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
    if use_google_search:
        payload["tools"] = [{"google_search": {}}]

    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": api_key,
    }
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    resp = requests.post(url, headers=headers, json=payload, timeout=timeout)
    if resp.status_code == 200:
        data = resp.json()
        return _parse_gemini_text(data), _extract_rest_grounding_sources(data)

    reason, msg = _extract_error_detail(resp)
    err = RuntimeError(msg or f"HTTP {resp.status_code}")
    setattr(err, "code", resp.status_code)
    setattr(err, "status", reason)
    setattr(err, "message", msg)
    raise err


def call_gemini_flash(
    api_key: str,
    user_prompt: str,
    *,
    models: tuple[str, ...] | None = None,
    enable_google_search: bool = False,
    timeout: int = 90,
    temperature: float = 0.2,
    max_output_tokens: int = 8192,
) -> dict[str, Any]:
    """Zavolá Gemini Flash přes oficiální SDK google-genai (s REST fallbackem), pořadím záložních modelů a Google Search pojistkou."""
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

    use_sdk = google_genai is not None and genai_types is not None
    client = google_genai.Client(api_key=key) if use_sdk else None
    endpoint_tag = "google-genai-sdk" if use_sdk else "generativelanguage-v1beta"

    # Průchod 1: s Google Search Grounding (pokud požadováno);
    # Průchod 2 (pojistka Free Tieru): bez vyhledávacího nástroje, pokud selže na kvótě/oprávnění.
    search_passes: list[bool] = [True, False] if enable_google_search else [False]
    missing_models: set[str] = set()
    last_error = "Neznámá chyba Gemini API."

    for use_search in search_passes:
        for model in model_list:
            if model in missing_models:
                continue
            try:
                if use_sdk and client is not None:
                    text, web_sources = _call_single_model_sdk(
                        client,
                        model,
                        user_prompt,
                        temperature=temperature,
                        max_output_tokens=max_output_tokens,
                        use_google_search=use_search,
                    )
                else:
                    text, web_sources = _call_single_model_rest(
                        key,
                        model,
                        user_prompt,
                        timeout=timeout,
                        temperature=temperature,
                        max_output_tokens=max_output_tokens,
                        use_google_search=use_search,
                    )
                return {
                    "text": text,
                    "model": model,
                    "google_search_active": use_search,
                    "web_sources": web_sources,
                    "endpoint": endpoint_tag,
                    "generated_at": datetime.now(timezone.utc),
                }
            except requests.RequestException as exc:
                last_error = f"[{model}] Chyba síťového připojení ke Gemini API ({type(exc).__name__})."
                continue
            except Exception as exc:
                code, status, msg = _classify_gemini_exception(exc)
                detail = f"HTTP {code}" if code is not None else type(exc).__name__
                if status:
                    detail += f" ({status})"
                if msg:
                    detail += f": {msg}"
                search_lbl = "search=on" if use_search else "search=off"
                last_error = f"[{model} | {search_lbl}] {detail}"

                # Neplatný API klíč -> okamžitě skonči
                if _is_invalid_api_key_error(code, status, msg):
                    raise RuntimeError(
                        "Gemini API odmítlo klíč (HTTP 401/403). "
                        f"Ověř GEMINI_API_KEY v Google AI Studio. Detail: {last_error}"
                    ) from None

                # Bez vyhledávání je 403 skutečná chyba oprávnění klíče/projektu
                if code == 403 and not use_search:
                    raise RuntimeError(
                        "Gemini API odmítlo přístup (HTTP 403). "
                        f"Ověř oprávnění GEMINI_API_KEY. Detail: {last_error}"
                    ) from None

                # Model neexistuje (404 / NOT_FOUND) -> přeskoč jej i v záložním průchodu
                if code == 404 or "NOT_FOUND" in status:
                    missing_models.add(model)
                    continue

                # Limit / kvóta (429 / RESOURCE_EXHAUSTED) nebo dočasná nedostupnost (503) -> další model
                if code in (429, 503) or "RESOURCE_EXHAUSTED" in status:
                    time.sleep(0.8)
                    continue

                # Chyba oprávnění/nepodporovaného nástroje při Google Search (403/400) -> zkus další model / průchod bez search
                if use_search and code in (400, 403):
                    continue

                # Jakákoli jiná neočekávaná chyba modelu -> zkus další model v pořadí
                continue

    raise RuntimeError(f"Volání Gemini API selhalo: {last_error}")


def run_quick_radar(
    api_key: str,
    *,
    metrics_map: dict[str, dict[str, Any]] | None = None,
    timeout: int = 110,
) -> dict[str, Any]:
    """Stáhne tvrdá data (yfinance) + živé RSS pro makro a 19 firem a spustí Rychlý radar."""
    hard_metrics = metrics_map if metrics_map is not None else fetch_watchlist_hard_metrics()
    rss_bundle = fetch_quick_radar_rss(days=14)
    prompt = build_quick_radar_prompt(rss_bundle, hard_metrics)
    res = call_gemini_flash(
        api_key=api_key,
        user_prompt=prompt,
        enable_google_search=False,
        timeout=timeout,
        temperature=0.2,
        max_output_tokens=8192,
    )
    res["sources"] = rss_bundle["sources"]
    res["rss_count"] = rss_bundle["total_articles"]
    res["grounded"] = rss_bundle["total_articles"] > 0
    res["metrics_map"] = hard_metrics
    return res


def run_detailed_fundamental(
    api_key: str,
    ticker: str,
    *,
    metrics: dict[str, Any] | None = None,
    pead: dict[str, Any] | None = None,
    quarterly: dict[str, Any] | None = None,
    timeout: int = 100,
) -> dict[str, Any]:
    """Stáhne tvrdá data + historii Earnings (PEAD) + kvartální výkazy + živé RSS a spustí Gemini s Google Search."""
    norm = normalize_stock_ticker(ticker)
    hard_metrics = metrics if metrics is not None else fetch_ticker_hard_metrics(norm)
    pead_data = pead if pead is not None else fetch_earnings_pead_history(norm)
    quarterly_data = quarterly if quarterly is not None else fetch_quarterly_metrics_history(norm)

    rss_bundle = fetch_detailed_ticker_rss(norm)
    prompt = build_detailed_fundamental_prompt(norm, rss_bundle, hard_metrics, pead_data, quarterly_data)
    res = call_gemini_flash(
        api_key=api_key,
        user_prompt=prompt,
        enable_google_search=True,
        timeout=timeout,
        temperature=0.2,
        max_output_tokens=8192,
    )

    # Sloučení RSS zdrojů a případných ověřených webových zdrojů z Google Search Grounding
    merged_sources: list[dict[str, str]] = []
    seen_uris: set[str] = set()
    for src in (res.get("web_sources") or []) + (rss_bundle.get("sources") or []):
        uri = str(src.get("uri") or "").strip()
        if uri and uri not in seen_uris:
            seen_uris.add(uri)
            merged_sources.append({"title": str(src.get("title") or "Zdroj"), "uri": uri})

    res["sources"] = merged_sources
    res["rss_count"] = rss_bundle["total_articles"]
    res["grounded"] = bool(res.get("google_search_active") or rss_bundle["total_articles"] > 0)
    res["metrics"] = hard_metrics
    res["pead"] = pead_data
    res["quarterly"] = quarterly_data
    return res


# ==============================================================================
# MĚSÍČNÍ AKUMULAČNÍ PLÁN Z GRAFŮ (12M + MONTHLY TA + YFINANCE TEST PŘEŽITÍ)
# ==============================================================================
MONTHLY_PLAN_SYSTEM_INSTRUCTION = """Jsi disciplinovaný analytik pro dlouhodobou 3+ letou bear-market akumulaci kvalitních akcií (bez tradingu).
Dodržuj BEZ VÝJIMKY tato pravidla:
1. Piš VÝHRADNĚ česky, věcně, stručně a bez omáčky.
2. STRATEGIE (3+ letá bear-market akumulace):
   - CÍL: Vyhledat akcie v hlubokém bear-market drawdownu, které TEĎ NEMAJÍ TA palivo k okamžitému breakoutu nahoru, ale mají silný fundament pro přežití další dekády (žádné SL/TP, žádné Weekly PA, žádný krátkodobý trading).
   - ANTI-BREAKOUT PRAVIDLO: Akcie blízko ATH, nad Monthly VAH nebo v čerstvém breakoutu nahoru AUTOMATICKY vyřaď jako 🔴 Mimo slevu.
3. BAREVNÁ LEGENDA GRAFŮ Z CHARTEE.IO (12M + Monthly):
   - Modrá čára = Yearly S/R (12M)
   - Zelená čára = Monthly S/R
   - Oranžová čára = HTF likvidita (swing high/low)
   - Oranžový obdélník = Yearly/Monthly FVG
   - Volume Profile (pokud je na grafu) = Monthly VAL / VAH
   - ABC korekce s cenou (pokud je na grafu) = hloubka korekční struktury
4. KLÍČOVÉ KRITÉRIUM VÝBĚRU:
   - Jak hluboko je akcie v bear marketu a jak blízko je k HTF magnetům (oranžová likvidita, oranžový FVG, Monthly VAL, modrá/zelená HTF S/R pod cenou).
   - V kombinaci s přiloženými tvrdými daty z yfinance (vzdálenost od 52T High, Fwd P/E, FCF, Hotovost vs. Dluh, hrubá/provozní marže) jako testem přežití proti Value Trapu.
5. Nikdy si nevymýšlej čísla, která chybí („—“). Žádné SL/TP, žádné Weekly PA, žádné obecné fráze.
"""


def call_gemini_flash_multimodal(
    api_key: str,
    user_prompt: str,
    images: list[dict[str, Any]],
    *,
    system_instruction: str = MONTHLY_PLAN_SYSTEM_INSTRUCTION,
    models: tuple[str, ...] | None = None,
    timeout: int = 120,
    temperature: float = 0.2,
    max_output_tokens: int = 8192,
) -> dict[str, Any]:
    """Zavolá Gemini Flash s obrázky grafů přes oficiální SDK google-genai (s REST fallbackem a fallbackem modelů)."""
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

    use_sdk = google_genai is not None and genai_types is not None
    client = google_genai.Client(api_key=key) if use_sdk else None
    endpoint_tag = "google-genai-sdk" if use_sdk else "generativelanguage-v1beta"
    last_error = "Neznámá chyba Gemini API."

    for model in model_list:
        try:
            if use_sdk and client is not None:
                contents: list[Any] = [user_prompt]
                for img in images:
                    lbl = str(img.get("label") or "Graf")
                    mime = str(img.get("mime_type") or "image/png")
                    raw_bytes = img.get("data")
                    if not isinstance(raw_bytes, (bytes, bytearray)) or not raw_bytes:
                        continue
                    contents.append(f"\n[GRAF: {lbl}]")
                    contents.append(
                        genai_types.Part.from_bytes(
                            data=bytes(raw_bytes),
                            mime_type=mime,
                        )
                    )
                config = genai_types.GenerateContentConfig(
                    system_instruction=system_instruction,
                    temperature=temperature,
                    max_output_tokens=max_output_tokens,
                )
                response = client.models.generate_content(
                    model=model,
                    contents=contents,
                    config=config,
                )
                text, _ = _extract_sdk_response_text_and_sources(response)
            else:
                parts: list[dict[str, Any]] = [{"text": user_prompt}]
                for img in images:
                    lbl = str(img.get("label") or "Graf")
                    mime = str(img.get("mime_type") or "image/png")
                    raw_bytes = img.get("data")
                    if not isinstance(raw_bytes, (bytes, bytearray)) or not raw_bytes:
                        continue
                    parts.append({"text": f"\n[GRAF: {lbl}]"})
                    parts.append(
                        {
                            "inlineData": {
                                "mimeType": mime,
                                "data": base64.b64encode(bytes(raw_bytes)).decode("ascii"),
                            }
                        }
                    )
                payload = {
                    "systemInstruction": {"parts": [{"text": system_instruction}]},
                    "contents": [{"role": "user", "parts": parts}],
                    "generationConfig": {
                        "temperature": temperature,
                        "maxOutputTokens": max_output_tokens,
                    },
                }
                headers = {
                    "Content-Type": "application/json",
                    "x-goog-api-key": key,
                }
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
                resp = requests.post(url, headers=headers, json=payload, timeout=timeout)
                if resp.status_code != 200:
                    reason, msg = _extract_error_detail(resp)
                    err = RuntimeError(msg or f"HTTP {resp.status_code}")
                    setattr(err, "code", resp.status_code)
                    setattr(err, "status", reason)
                    setattr(err, "message", msg)
                    raise err
                text = _parse_gemini_text(resp.json())

            return {
                "text": text,
                "model": model,
                "endpoint": endpoint_tag,
                "generated_at": datetime.now(timezone.utc),
            }
        except requests.RequestException as exc:
            last_error = f"[{model}] Chyba síťového připojení ke Gemini API ({type(exc).__name__})."
            continue
        except Exception as exc:
            code, status, msg = _classify_gemini_exception(exc)
            detail = f"HTTP {code}" if code is not None else type(exc).__name__
            if status:
                detail += f" ({status})"
            if msg:
                detail += f": {msg}"
            last_error = f"[{model}] {detail}"

            if _is_invalid_api_key_error(code, status, msg) or code == 403:
                raise RuntimeError(
                    "Gemini API odmítlo klíč nebo přístup (HTTP 401/403). "
                    f"Ověř GEMINI_API_KEY. Detail: {last_error}"
                ) from None

            if code in (429, 503) or "RESOURCE_EXHAUSTED" in status:
                time.sleep(0.8)
                continue
            if code == 404 or "NOT_FOUND" in status:
                continue
            continue

    raise RuntimeError(f"Multimodální volání Gemini API selhalo: {last_error}")


def build_monthly_plan_prompt(
    tickers: list[str],
    metrics_by_ticker: dict[str, dict[str, Any]],
    *,
    weekly_budget_eur: float = 20.0,
    target_month: str = "",
) -> str:
    """Sestaví prompt pro měsíční vyhodnocení 12M + Monthly grafů v kombinaci s yfinance tvrdými daty."""
    today = _today_iso_cs()
    month_s = target_month or datetime.now(timezone.utc).strftime("%Y-%m")
    budget_s = f"{weekly_budget_eur:.0f}" if abs(weekly_budget_eur - round(weekly_budget_eur)) < 1e-6 else f"{weekly_budget_eur:.2f}"

    metric_lines: list[str] = ["=== TVRDÁ DATA Z YFINANCE (TEST PŘEŽITÍ PROTI VALUE TRAPU) ==="]
    for ticker in tickers:
        norm = normalize_stock_ticker(ticker)
        name = WATCHLIST_MAP[norm][0] if norm in WATCHLIST_MAP else norm
        m = metrics_by_ticker.get(norm) or {}
        metric_lines.append(
            f"- {norm} ({name}): "
            f"Cena={fmt_usd_price_cs(m.get('price'))} | "
            f"Od 52T High={fmt_pct_cs(m.get('pct_from_52w_high'), signed=True)} | "
            f"Fwd P/E={fmt_pe_cs(m.get('forward_pe'))} | "
            f"Trl P/E={fmt_pe_cs(m.get('trailing_pe'))} | "
            f"Tržby YoY={fmt_pct_cs(m.get('revenue_growth_yoy'), signed=True)} | "
            f"Marže Hrubá/Prov.={fmt_pct_cs(m.get('gross_margin'))} / {fmt_pct_cs(m.get('operating_margin'))} | "
            f"FCF={fmt_usd_billions_cs(m.get('free_cash_flow'))} | "
            f"Hotovost/Dluh={_format_cash_debt_with_ratio_cs(m.get('total_cash'), m.get('total_debt'))} | "
            f"Další Earnings={m.get('earnings_display', '—')}"
        )

    return (
        f"Dnešní datum: {today}. Cílový měsíc akumulačního plánu: {month_s}.\n"
        f"Týdenní rozpočet pro pondělní ruční Rychlý nákup na OKX: {budget_s} EUR (1 akcie každé pondělí).\n"
        f"Nahrané firmy k vyhodnocení ({len(tickers)}): {', '.join(tickers)}.\n\n"
        + "\n".join(metric_lines)
        + "\n\n"
        "V přiložených obrázcích máš 12M / Monthly grafy z Chartee.io pro výše uvedené tickery.\n"
        "ÚKOL:\n"
        "1. Vyhodnoť KAŽDOU nahranou firmu podle 3+ leté bear-market akumulační strategie (hloubka bear-market drawdownu + blízkost HTF magnetů: oranžová likvidita, oranžový FVG, Monthly VAL, modrá/zelená HTF S/R + test přežití z yfinance; aplikuj Anti-Breakout pravidlo).\n"
        "2. Každé nahrané firmě přiřaď právě jeden status: `🟢 Plná sleva`, `🟡 Částečná sleva` nebo `🔴 Mimo slevu` + 1 stručnou věcnou větu (kombinující graf a tvrdá čísla).\n"
        "3. Sestav **návrh pořadí 4–5 pondělních nákupů** pro měsíc "
        f"{month_s} (vždy 1 akcie týdně za {budget_s} EUR; vybírej primárně z `🟢 Plná sleva`, případně doplň `🟡 Částečná sleva`; firmy `🔴 Mimo slevu` do nákupního plánu nezařazuj, pokud existují lepší kandidáti).\n\n"
        "POŽADOVANÝ FORMÁT VÝSTUPU:\n"
        "### Hodnocení nahraných firem\n"
        "- [STATUS] **TICKER (Název)** — 1 stručná věcná věta (HTF magnety/bear struktura + test přežití).\n\n"
        f"### Návrh pořadí pondělních nákupů ({month_s}, {budget_s} EUR / týden)\n"
        "1. **TICKER** (`STATUS`) — 1řádkový konkrétní důvod nákupu.\n"
        "2. ...\n\n"
        "Na úplný konec odpovědi přidej PŘESNĚ tento validní JSON blok (bez komentářů uvnitř JSON) pro automatické načtení do editoru:\n"
        "```json\n"
        "{\n"
        '  "evaluations": [\n'
        '    {"ticker": "NVDA", "status": "🟢 Plná sleva", "reason": "1řádkové shrnutí"}\n'
        "  ],\n"
        '  "picks": [\n'
        '    {"ticker": "NVDA", "status": "🟢 Plná sleva", "reason": "1řádkový důvod pro pondělní rozkaz"}\n'
        "  ]\n"
        "}\n"
        "```"
    )


def _normalize_discount_status(raw: str) -> str:
    s = str(raw or "").strip()
    low = s.lower()
    if "🟢" in s or "plná" in low or "plna" in low:
        return "🟢 Plná sleva"
    if "🟡" in s or "částečn" in low or "castecn" in low:
        return "🟡 Částečná sleva"
    if "🔴" in s or "mimo" in low or "vyřad" in low:
        return "🔴 Mimo slevu"
    return "🟡 Částečná sleva"


def parse_monthly_plan_response(
    raw_text: str,
    allowed_tickers: list[str],
) -> tuple[str, list[dict[str, str]], list[dict[str, str]]]:
    """Oddělí čistý Markdown text od závěrečného JSON bloku a vrátí (clean_md, evaluations, picks)."""
    text = str(raw_text or "").strip()
    allowed_norm = [normalize_stock_ticker(t) for t in allowed_tickers if normalize_stock_ticker(t)]
    allowed_set = set(allowed_norm)

    parsed_obj: dict[str, Any] = {}
    clean_md = text

    json_matches = list(re.finditer(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.DOTALL | re.IGNORECASE))
    if json_matches:
        last_match = json_matches[-1]
        try:
            cand = json.loads(last_match.group(1))
            if isinstance(cand, dict):
                parsed_obj = cand
                clean_md = (text[: last_match.start()] + text[last_match.end() :]).strip()
        except Exception:
            parsed_obj = {}

    evaluations: list[dict[str, str]] = []
    for item in parsed_obj.get("evaluations") or []:
        if not isinstance(item, dict):
            continue
        t = normalize_stock_ticker(str(item.get("ticker", "")))
        if not t:
            continue
        evaluations.append(
            {
                "ticker": t,
                "status": _normalize_discount_status(str(item.get("status", ""))),
                "reason": str(item.get("reason", "") or "").strip(),
            }
        )

    picks: list[dict[str, str]] = []
    for item in parsed_obj.get("picks") or []:
        if not isinstance(item, dict):
            continue
        t = normalize_stock_ticker(str(item.get("ticker", "")))
        if not t or (allowed_set and t not in allowed_set and t not in WATCHLIST_MAP):
            continue
        picks.append(
            {
                "ticker": t,
                "okx_symbol": ticker_to_okx_symbol(t),
                "status": _normalize_discount_status(str(item.get("status", ""))),
                "reason": str(item.get("reason", "") or "").strip(),
            }
        )
        if len(picks) >= 5:
            break

    # Záložní sestavení picks z evaluations, kdyby JSON obsahoval jen evaluations
    if not picks and evaluations:
        ranked = sorted(
            evaluations,
            key=lambda e: 0 if "🟢" in e["status"] else (1 if "🟡" in e["status"] else 2),
        )
        for ev in ranked:
            if "🔴" in ev["status"]:
                continue
            picks.append(
                {
                    "ticker": ev["ticker"],
                    "okx_symbol": ticker_to_okx_symbol(ev["ticker"]),
                    "status": ev["status"],
                    "reason": ev["reason"],
                }
            )
            if len(picks) >= 5:
                break

    return clean_md, evaluations, picks


def run_monthly_accumulation_plan(
    api_key: str,
    charts_by_ticker: dict[str, list[dict[str, Any]]],
    *,
    metrics_by_ticker: dict[str, dict[str, Any]] | None = None,
    weekly_budget_eur: float = 20.0,
    target_month: str = "",
    timeout: int = 120,
) -> dict[str, Any]:
    """Vyhodnotí nahrané 12M/Monthly grafy + tvrdá data z yfinance a sestaví měsíční akumulační plán."""
    tickers: list[str] = []
    flat_images: list[dict[str, Any]] = []

    for raw_t, imgs in charts_by_ticker.items():
        norm = normalize_stock_ticker(raw_t)
        if not norm or not imgs:
            continue
        if norm not in tickers:
            tickers.append(norm)
        for idx, img in enumerate(imgs, start=1):
            fname = str(img.get("name") or f"graf_{idx}")
            flat_images.append(
                {
                    "label": f"{norm} — {fname}",
                    "mime_type": str(img.get("mime_type") or "image/png"),
                    "data": img.get("data"),
                }
            )

    if not tickers or not flat_images:
        raise RuntimeError("Nebyl nahrán žádný graf k vyhodnocení.")

    metrics_map: dict[str, dict[str, Any]] = dict(metrics_by_ticker or {})
    for t in tickers:
        if t not in metrics_map:
            metrics_map[t] = fetch_ticker_hard_metrics(t)

    prompt = build_monthly_plan_prompt(
        tickers,
        metrics_map,
        weekly_budget_eur=weekly_budget_eur,
        target_month=target_month,
    )
    res = call_gemini_flash_multimodal(
        api_key=api_key,
        user_prompt=prompt,
        images=flat_images,
        system_instruction=MONTHLY_PLAN_SYSTEM_INSTRUCTION,
        timeout=timeout,
        temperature=0.2,
        max_output_tokens=8192,
    )
    clean_md, evaluations, picks = parse_monthly_plan_response(res["text"], tickers)
    res["text"] = clean_md
    res["evaluations"] = evaluations
    res["picks"] = picks
    res["tickers"] = tickers
    res["weekly_budget_eur"] = weekly_budget_eur
    res["target_month"] = target_month or datetime.now(timezone.utc).strftime("%Y-%m")
    return res


# ==============================================================================
# CHYTRÉ UDÁLOSTNÍ ALERTY (3 SPOUŠTĚČE PRO TELEGRAM — TICHÝ REŽIM)
# ==============================================================================
def fmt_usd_price_cs(val: float | None) -> str:
    """Formátuje burzovní zavírací cenu v USD (např. $142,80)."""
    num = _safe_num(val)
    if num is None:
        return "—"
    dec = 2 if abs(num) < 1000 else 1
    s = f"{num:,.{dec}f}".replace(",", " ").replace(".", ",")
    return f"${s}"


def _parse_rss_xml_strict_hours(
    xml_bytes: bytes,
    source_fallback: str,
    *,
    max_age_hours: int = 24,
    limit: int = 6,
) -> list[dict[str, Any]]:
    """Přísný RSS parser: propustí POUZE články s platným pubDate za posledních max_age_hours hodin."""
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        return []

    cutoff = datetime.now(timezone.utc) - timedelta(hours=max_age_hours)
    items: list[dict[str, Any]] = []

    for elem in root.findall(".//item"):
        title = _clean_html_text(elem.findtext("title") or "", max_len=220)
        link = (elem.findtext("link") or "").strip()
        if not title or not link:
            continue

        pub_dt = _parse_pub_date(elem.findtext("pubDate") or "")
        # Přísný 24h filtr: vyřadit starší i nedatované zprávy, aby se neopakoval šum
        if pub_dt is None or pub_dt < cutoff:
            continue

        src_el = elem.find("source")
        source_name = (
            (src_el.text or "").strip() if src_el is not None and src_el.text else source_fallback
        )
        desc = _clean_html_text(elem.findtext("description") or "", max_len=200)
        if desc and title.lower()[:40] in desc.lower():
            desc = ""

        items.append(
            {
                "title": title,
                "uri": link,
                "source": source_name,
                "published_at": pub_dt,
                "date_str": pub_dt.strftime("%Y-%m-%d %H:%M UTC"),
                "summary": desc,
            }
        )

    items.sort(key=lambda x: x["published_at"], reverse=True)
    return items[:limit]


def _fetch_google_news_24h(query: str, *, hours: int = 24, limit: int = 5, timeout: int = 10) -> list[dict[str, Any]]:
    full_query = f"{query} when:1d"
    url = (
        f"https://news.google.com/rss/search?q={quote_plus(full_query)}"
        "&hl=en-US&gl=US&ceid=US:en"
    )
    for attempt in range(2):
        try:
            resp = requests.get(url, headers=RSS_HEADERS, timeout=timeout)
            if resp.status_code == 200:
                return _parse_rss_xml_strict_hours(
                    resp.content, "Google News", max_age_hours=hours, limit=limit
                )
            if resp.status_code == 429 and attempt == 0:
                time.sleep(2.5)
                continue
            return []
        except Exception:
            return []
    return []


def _fetch_yahoo_news_24h(symbol: str, *, hours: int = 24, limit: int = 6, timeout: int = 10) -> list[dict[str, Any]]:
    sym = quote_plus(symbol.strip().upper())
    url = f"https://feeds.finance.yahoo.com/rss/2.0/headline?s={sym}&region=US&lang=en-US"
    try:
        resp = requests.get(url, headers=RSS_HEADERS, timeout=timeout)
        if resp.status_code != 200:
            return []
        return _parse_rss_xml_strict_hours(
            resp.content, "Yahoo Finance", max_age_hours=hours, limit=limit
        )
    except Exception:
        return []


def fetch_watchlist_rss_24h(hours: int = 24) -> dict[str, Any]:
    """Stáhne přísně jen čerstvé RSS titulky za posledních 24 hodin pro všech 19 firem."""
    ticker_articles: dict[str, list[dict[str, Any]]] = {t: [] for t, _, _ in WATCHLIST}

    with ThreadPoolExecutor(max_workers=8) as pool:
        yahoo_futs = {
            pool.submit(_fetch_yahoo_news_24h, y_sym, hours=hours, limit=6): ticker
            for ticker, _, _, _, y_sym in WATCHLIST_SPECS
            if y_sym
        }
        for fut in as_completed(yahoo_futs):
            ticker = yahoo_futs[fut]
            try:
                ticker_articles[ticker] = _dedupe_articles(fut.result(), limit=5)
            except Exception:
                ticker_articles[ticker] = []

    # Šetrně sériově přes Google News RSS pro SPCX, ANT a tickery bez 24h Yahoo zpráv
    gnews_jobs: list[tuple[str, str]] = []
    for ticker, _, _, g_query, y_sym in WATCHLIST_SPECS:
        if y_sym is None or len(ticker_articles.get(ticker, [])) == 0:
            gnews_jobs.append((ticker, g_query))

    for idx, (ticker, g_query) in enumerate(gnews_jobs):
        if idx > 0:
            time.sleep(1.1)
        items = _fetch_google_news_24h(g_query, hours=hours, limit=5)
        if items:
            ticker_articles[ticker] = _dedupe_articles(
                ticker_articles.get(ticker, []) + items, limit=5
            )

    total = sum(len(v) for v in ticker_articles.values())
    return {"tickers": ticker_articles, "total_articles": total}


def collect_earnings_alerts(
    metrics_map: dict[str, dict[str, Any]] | None = None,
    *,
    today: date | None = None,
) -> list[dict[str, Any]]:
    """SPOUŠTĚČ 1: Blížící se Earnings přesně za 7 dní (s ošetřením víkendu) nebo za 1 obchodní den."""
    ref = today or _today_us_date()
    is_friday = ref.weekday() == 4
    m_map = metrics_map if metrics_map is not None else fetch_watchlist_hard_metrics()

    triggered: list[dict[str, Any]] = []
    for ticker, name, _ in WATCHLIST:
        m = m_map.get(ticker)
        if not m or m.get("is_private"):
            continue
        ern_date = m.get("next_earnings_date")
        if not isinstance(ern_date, date):
            continue
        days = (ern_date - ref).days

        # Přesné jednorázové okno pro Po–Pá běhy po zavření US trhu (bez duplicit):
        # - 1 obchodní den předem: days == 1 (Po–Pá) + v pátek days in (2, 3) pro pondělní reporty
        # - 7 dní předem: days == 7 (Po–Pá) + v pátek days in (8, 9) pro vzácné víkendové reporty
        hit_1d = (days == 1) or (is_friday and days in (2, 3))
        hit_7d = (days == 7) or (is_friday and days in (8, 9))
        if not (hit_1d or hit_7d):
            continue

        pead = fetch_earnings_pead_history(ticker, limit=6)
        triggered.append(
            {
                "ticker": ticker,
                "name": name,
                "earnings_date": ern_date,
                "date_str": f"{ern_date.day}. {ern_date.month}. {ern_date.year}",
                "days": days,
                "countdown_str": _days_cs(days),
                "window_type": "1d" if hit_1d else "7d",
                "avg_jump_display": pead.get("avg_abs_day1_display", "—"),
            }
        )

    triggered.sort(key=lambda x: (x["days"], x["ticker"]))
    return triggered


def _fetch_single_daily_move(
    ticker: str,
    name: str,
    yahoo_sym: str,
    *,
    today_us: date,
    threshold_pct: float = 5.0,
    allow_stale_session: bool = False,
) -> dict[str, Any] | None:
    if yf is None:
        return None
    try:
        t = yf.Ticker(yahoo_sym)
        hist = t.history(period="2mo", interval="1d", auto_adjust=False)
        if not isinstance(hist, pd.DataFrame) or hist.empty or "Close" not in hist.columns:
            return None

        close_ser = hist["Close"].iloc[:, 0] if isinstance(hist["Close"], pd.DataFrame) else hist["Close"]
        vol_ser = None
        if "Volume" in hist.columns:
            vol_ser = hist["Volume"].iloc[:, 0] if isinstance(hist["Volume"], pd.DataFrame) else hist["Volume"]

        bars: list[tuple[date, float, float | None]] = []
        for idx_val, c_raw in close_ser.items():
            d_val = _to_naive_date(idx_val)
            c_num = _safe_num(c_raw)
            if d_val is None or c_num is None or c_num <= 0:
                continue
            v_num = _safe_num(vol_ser.loc[idx_val]) if vol_ser is not None and idx_val in vol_ser.index else None
            if bars and bars[-1][0] == d_val:
                bars[-1] = (d_val, c_num, v_num)
            else:
                bars.append((d_val, c_num, v_num))

        if len(bars) < 2:
            return None

        last_date, last_close, last_vol = bars[-1]
        _, prev_close, _ = bars[-2]
        if prev_close <= 0:
            return None

        # Na burzovní svátek v USA (kdy dnes nebyla seance) neopakuj včerejší pohyb
        if not allow_stale_session and last_date < today_us:
            return None

        chg_pct = ((last_close - prev_close) / prev_close) * 100.0
        if abs(chg_pct) < threshold_pct:
            return None

        prev_vols = [v for _, _, v in bars[:-1][-20:] if v is not None and v > 0]
        rel_vol: float | None = None
        if last_vol is not None and last_vol > 0 and prev_vols:
            avg_vol = sum(prev_vols) / len(prev_vols)
            if avg_vol > 0:
                rel_vol = last_vol / avg_vol

        return {
            "ticker": ticker,
            "name": name,
            "bar_date": last_date,
            "close_usd": last_close,
            "close_display": fmt_usd_price_cs(last_close),
            "chg_pct": chg_pct,
            "chg_display": fmt_pct_cs(chg_pct, decimals=1, signed=True),
            "rel_volume": rel_vol,
            "rel_volume_display": f"{rel_vol:.1f}×".replace(".", ",") if rel_vol is not None else "—",
            "direction": "up" if chg_pct > 0 else "down",
        }
    except Exception:
        return None


def collect_daily_move_alerts(
    *,
    threshold_pct: float = 5.0,
    allow_stale_session: bool = False,
    timeout_total: float = 40.0,
) -> list[dict[str, Any]]:
    """SPOUŠTĚČ 2: Silný/slabý Daily Close (>= +5,0 % nebo <= -5,0 %) u všech 19 veřejných tickerů."""
    today_us = _today_us_date()
    public_specs = [
        (t, name, y_sym)
        for t, name, _, _, y_sym in WATCHLIST_SPECS
        if y_sym is not None and t not in PRIVATE_TICKERS
    ]
    if yf is None or not public_specs:
        return []

    alerts: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        futs = {
            pool.submit(
                _fetch_single_daily_move,
                t,
                name,
                y_sym,
                today_us=today_us,
                threshold_pct=threshold_pct,
                allow_stale_session=allow_stale_session,
            ): t
            for t, name, y_sym in public_specs
        }
        try:
            for fut in as_completed(futs, timeout=timeout_total):
                try:
                    item = fut.result(timeout=1.0)
                    if item is not None:
                        alerts.append(item)
                except Exception:
                    continue
        except Exception:
            pass

    alerts.sort(key=lambda x: abs(x["chg_pct"]), reverse=True)
    return alerts


def collect_major_news_alerts_24h(
    api_key: str,
    *,
    hours: int = 24,
    timeout: int = 90,
) -> list[str]:
    """SPOUŠTĚČ 3: Zásadní fundamentální zpráva za posledních 24 h (přísný filtr Gemini)."""
    rss_24h = fetch_watchlist_rss_24h(hours=hours)
    if rss_24h["total_articles"] == 0:
        return []

    ticker_map = rss_24h["tickers"]
    feed_lines: list[str] = []
    for ticker, name, note, _, _ in WATCHLIST_SPECS:
        items = ticker_map.get(ticker) or []
        if not items:
            continue
        feed_lines.append(f"\n{ticker} ({name} — {note}):")
        for it in items:
            extra = f" | {it['summary']}" if it.get("summary") else ""
            feed_lines.append(f"  - [{it['date_str']} | {it['source']}] {it['title']}{extra}")

    if not feed_lines:
        return []

    today = _today_iso_cs()
    prompt = (
        f"Dnešní datum: {today}.\n"
        "Jsi extrémně přísný filtr zásadních korporátních zpráv. Níže jsou titulky za posledních 24 hodin "
        "pro sledovaný watchlist 19 firem.\n\n"
        "=== ČERSTVÉ RSS TITULKY (POSLEDNÍCH 24 HODIN) ===\n"
        + "\n".join(feed_lines)
        + "\n\n"
        "EXTRÉMNĚ PŘÍSNÁ FILTRAČNÍ PRAVIDLA:\n"
        "1. IGNORUJ A ZAHODIT VŠECHNO TOTO:\n"
        "   - obecné tržní komentáře a makro články bez dopadu na konkrétní firmu,\n"
        "   - investiční tipy ('best stocks to buy', 'should you buy X', 'why I bought/sold'),\n"
        "   - rutinní úpravy cílových cen (price target) a analytických doporučení bank,\n"
        "   - podcasty, názory komentátorů, klikbajt, nepodložené spekulace, běžné marketingové zprávy.\n"
        "2. PROPUSTIT POUZE TVRDÉ, KONKRÉTNÍ, CENOTVORNÉ UDÁLOSTI PRO KONKRÉTNÍ FIRMU Z WATCHLISTU:\n"
        "   - nečekaná změna výhledu (guidance raise / cut / profit warning),\n"
        "   - čerstvě zveřejněné čtvrtletní hospodářské výsledky (earnings),\n"
        "   - velká akvizice, fúze nebo strategický odprodej,\n"
        "   - nové embargo, exportní omezení, tvrdý regulační zásah nebo velká žaloba,\n"
        "   - zisk nebo ztráta obří zakázky / klíčového zákazníka,\n"
        "   - náhlý odchod CEO / CFO nebo závažný skandál ve vedení,\n"
        "   - nová emise akcií / ředění (offering / dilution),\n"
        "   - u SPCX (SpaceX / xAI — NIKDY SPAC ETF) nebo ANT (Anthropic): konkrétní zpráva o IPO, valuaci nebo lockup expiraci.\n\n"
        "FORMÁT VÝSTUPU:\n"
        "- Pokud ŽÁDNÝ titulek nesplňuje tuto vysokou laťku, odpověz POUZE jedním slovem: NONE\n"
        "- Pokud alespoň jeden titulek laťku splňuje, vypiš VÝHRADNĚ odrážky (česky, bez TA, bez rad kup/prodej, bez úvodu i závěru):\n"
        "- **TICKER (Název)** — 1–2 věcné věty o konkrétní události.\n"
        "- Nevypisuj firmy, u kterých se nic zásadního nestalo."
    )

    res = call_gemini_flash(
        api_key=api_key,
        user_prompt=prompt,
        timeout=timeout,
        temperature=0.1,
        max_output_tokens=2048,
    )
    raw_text = (res.get("text") or "").strip()
    if not raw_text:
        return []

    first_token = re.sub(r"[^A-Za-z]", "", raw_text.splitlines()[0].strip()).upper()
    if first_token == "NONE" or raw_text.upper() in ("NONE", "NONE."):
        return []

    valid_tickers = {t for t, _, _ in WATCHLIST}
    alerts: list[str] = []
    for raw_line in raw_text.splitlines():
        s = raw_line.strip()
        if not s or s.upper() in ("NONE", "NONE."):
            continue
        cleaned = re.sub(r"^[-*•]\s*", "", s).strip()
        if not cleaned:
            continue
        # Ověř, že řádek skutečně odkazuje na některý z 19 sledovaných tickerů
        plain = re.sub(r"[*_`]", "", cleaned)
        m_t = re.match(r"^([A-Z]{2,5})\b", plain)
        if m_t and m_t.group(1) in valid_tickers:
            alerts.append(cleaned)
        elif any(
            (name.lower() in plain.lower())
            for _, name, _ in WATCHLIST
        ):
            alerts.append(cleaned)

    return alerts


def run_smart_alerts(
    api_key: str,
    *,
    move_threshold_pct: float = 5.0,
    news_hours: int = 24,
    allow_stale_session: bool = False,
) -> dict[str, Any]:
    """Vyhodnotí všechny 3 spouštěče chytrých alertů pro 19 firem watchlistu."""
    metrics_map = fetch_watchlist_hard_metrics()
    earnings_alerts = collect_earnings_alerts(metrics_map)
    move_alerts = collect_daily_move_alerts(
        threshold_pct=move_threshold_pct,
        allow_stale_session=allow_stale_session,
    )
    news_alerts: list[str] = []
    news_error: str | None = None
    try:
        news_alerts = collect_major_news_alerts_24h(api_key, hours=news_hours)
    except Exception as exc:
        news_error = str(exc)

    has_any = bool(earnings_alerts or move_alerts or news_alerts)
    return {
        "has_alerts": has_any,
        "earnings_alerts": earnings_alerts,
        "move_alerts": move_alerts,
        "news_alerts": news_alerts,
        "news_error": news_error,
        "generated_at": datetime.now(timezone.utc),
    }


# ==============================================================================
# BEZPEČNÉ FORMÁTOVÁNÍ PRO TELEGRAM (HTML + DĚLENÍ VŽDY PO CELÝCH ŘÁDCÍCH)
# ==============================================================================
def _format_inline_md_to_html(escaped_line: str) -> str:
    """Převede bezpečné jednořádkové Markdown značky v již escapovaném textu na Telegram HTML."""
    line = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", escaped_line)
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

        if re.fullmatch(r"[-_*]{3,}", stripped):
            continue

        m_head = re.match(r"^#{1,6}\s+(.*)$", stripped)
        if m_head:
            heading = html_escape(m_head.group(1).strip(), quote=False)
            heading = re.sub(r"\*\*([^*\n`<>]+?)\*\*", r"\1", heading)
            out_lines.append(f"<b>{heading}</b>")
            continue

        m_bullet = re.match(r"^[-*]\s+(.*)$", stripped)
        if m_bullet:
            body = html_escape(m_bullet.group(1).strip(), quote=False)
            out_lines.append(f"• {_format_inline_md_to_html(body)}")
            continue

        escaped = html_escape(stripped, quote=False)
        out_lines.append(_format_inline_md_to_html(escaped))

    return re.sub(r"\n{3,}", "\n\n", "\n".join(out_lines)).strip()


def split_telegram_messages(html_text: str, max_len: int = 3900) -> list[str]:
    """Rozdělí Telegram HTML zprávu VŽDY po celých řádcích ('\\n'), nikdy uprostřed slova ani HTML tagu."""
    text = (html_text or "").strip()
    if not text:
        return []
    if len(text) <= max_len:
        return [text]

    chunks: list[str] = []
    current_lines: list[str] = []
    current_len = 0

    for line in text.splitlines():
        # Pokud samotný řádek přesahuje max_len (vzácný extrém), rozděl jen po celých slovech
        if len(line) > max_len:
            if current_lines:
                chunks.append("\n".join(current_lines).strip())
                current_lines = []
                current_len = 0
            plain_line = re.sub(r"</?(?:b|i|u|s|code|pre)>", "", line)
            words = plain_line.split()
            buf = ""
            for w in words:
                candidate = f"{buf} {w}".strip() if buf else w
                if len(candidate) <= max_len:
                    buf = candidate
                else:
                    if buf:
                        chunks.append(buf)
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
