import base64
import os
from datetime import datetime
import requests
import streamlit as st

# ==============================================================================
# KONFIGURACE APLIKACE (MOBILE-FIRST | PORTFOLIO 2027 — BTC + AKCIE)
# ==============================================================================
APP_TITLE = "Portfolio 2027"
OKX_BASES = ["https://www.okx.com", "https://aws.okx.com"]
BANNER_CANDIDATES = ["banner.png", "banner.jpg", "banner.jpeg", "banner.webp"]

# Pevná část mimo OKX (Trezor) — neměnná
TREZOR_BTC = 0.0395
TREZOR_INVESTED_CZK = 53000.0

st.set_page_config(
    page_title=APP_TITLE,
    page_icon="₿",
    layout="centered",
    initial_sidebar_state="collapsed",
)


def render_html(html: str) -> None:
    """Odstraní odsazení a prázdné řádky, aby Streamlit nevykreslil HTML jako kód."""
    clean = "\n".join(line.strip() for line in html.splitlines() if line.strip())
    st.markdown(clean, unsafe_allow_html=True)


# ==============================================================================
# TMAVÝ FINTECH STYL (MOBILE-FIRST, OPRAVENÝ HORNÍ OKRAJ PRO MOBIL)
# ==============================================================================
render_html(
    """
    <style>
    @import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&display=swap');

    html, body, [class*="css"] {
        font-family: 'Inter', -apple-system, BlinkMacSystemFont, sans-serif;
    }
    .stApp {
        background: #0a0d14;
        color: #f8fafc;
    }
    .block-container {
        padding-top: 3.6rem !important;
        padding-bottom: 2.5rem !important;
        padding-left: 0.9rem !important;
        padding-right: 0.9rem !important;
        max-width: 640px !important;
    }

    /* Hero banner (podporuje vlastní 3D obrázek banner.png / banner.jpg z GitHubu) */
    .hero-wrap {
        position: relative;
        border-radius: 18px;
        overflow: hidden;
        border: 1px solid rgba(148, 163, 184, 0.16);
        margin-bottom: 0.85rem;
        min-height: 138px;
        background:
            radial-gradient(circle at 85% 20%, rgba(245, 158, 11, 0.26), transparent 52%),
            radial-gradient(circle at 15% 85%, rgba(56, 189, 248, 0.18), transparent 55%),
            linear-gradient(135deg, #111827 0%, #0d1320 55%, #090d16 100%);
        display: flex;
        flex-direction: column;
        justify-content: flex-end;
        padding: 1rem 1.1rem;
    }
    .hero-img {
        position: absolute;
        inset: 0;
        width: 100%;
        height: 100%;
        object-fit: cover;
        object-position: center;
        opacity: 0.65;
    }
    .hero-overlay {
        position: absolute;
        inset: 0;
        background: linear-gradient(180deg, rgba(10, 13, 20, 0.15) 0%, rgba(10, 13, 20, 0.88) 100%);
    }
    .hero-content {
        position: relative;
        z-index: 2;
    }
    .hero-badge {
        display: inline-block;
        font-size: 0.68rem;
        font-weight: 700;
        letter-spacing: 0.08em;
        text-transform: uppercase;
        color: #fbbf24;
        background: rgba(245, 158, 11, 0.14);
        border: 1px solid rgba(245, 158, 11, 0.30);
        padding: 0.18rem 0.55rem;
        border-radius: 999px;
        margin-bottom: 0.45rem;
    }
    .hero-title {
        font-size: 1.48rem;
        font-weight: 800;
        letter-spacing: -0.02em;
        color: #f8fafc;
        line-height: 1.15;
    }
    .hero-sub {
        font-size: 0.80rem;
        color: #cbd5e1;
        margin-top: 0.22rem;
    }

    /* Sekce */
    .sec-head {
        display: flex;
        justify-content: space-between;
        align-items: baseline;
        margin: 1.15rem 0 0.5rem 0;
    }
    .sec-title {
        font-size: 0.76rem;
        font-weight: 700;
        letter-spacing: 0.08em;
        text-transform: uppercase;
        color: #94a3b8;
    }
    .sec-meta {
        font-size: 0.75rem;
        color: #64748b;
    }

    /* Karty */
    .card {
        background: linear-gradient(180deg, #131926 0%, #0f141f 100%);
        border: 1px solid #1f293b;
        border-radius: 16px;
        padding: 0.95rem 1.05rem;
        margin-bottom: 0.7rem;
        box-shadow: 0 6px 20px rgba(0, 0, 0, 0.25);
    }
    .price-main {
        font-size: 2.05rem;
        font-weight: 800;
        letter-spacing: -0.03em;
        line-height: 1.08;
        color: #f8fafc;
    }
    .pill-pos {
        display: inline-block;
        background: rgba(34, 197, 94, 0.14);
        color: #4ade80;
        border: 1px solid rgba(34, 197, 94, 0.28);
        border-radius: 999px;
        padding: 0.2rem 0.6rem;
        font-size: 0.84rem;
        font-weight: 700;
    }
    .pill-neg {
        display: inline-block;
        background: rgba(239, 68, 68, 0.14);
        color: #f87171;
        border: 1px solid rgba(239, 68, 68, 0.28);
        border-radius: 999px;
        padding: 0.2rem 0.6rem;
        font-size: 0.84rem;
        font-weight: 700;
    }
    .pill-neu {
        display: inline-block;
        background: rgba(148, 163, 184, 0.14);
        color: #cbd5e1;
        border: 1px solid rgba(148, 163, 184, 0.25);
        border-radius: 999px;
        padding: 0.2rem 0.6rem;
        font-size: 0.84rem;
        font-weight: 700;
    }
    .pos { color: #4ade80; font-weight: 700; }
    .neg { color: #f87171; font-weight: 700; }
    .neu { color: #cbd5e1; font-weight: 600; }
    .muted { color: #94a3b8; font-size: 0.80rem; }

    /* 2x2 KPI mřížka */
    .grid-2 {
        display: grid;
        grid-template-columns: 1fr 1fr;
        gap: 0.6rem;
        margin-bottom: 0.65rem;
    }
    .kpi {
        background: linear-gradient(180deg, #131926 0%, #0f141f 100%);
        border: 1px solid #1f293b;
        border-radius: 14px;
        padding: 0.8rem 0.9rem;
    }
    .kpi-lbl {
        font-size: 0.72rem;
        font-weight: 600;
        text-transform: uppercase;
        letter-spacing: 0.04em;
        color: #94a3b8;
        margin-bottom: 0.25rem;
    }
    .kpi-val {
        font-size: 1.18rem;
        font-weight: 800;
        letter-spacing: -0.02em;
        color: #f8fafc;
        line-height: 1.2;
    }
    .kpi-sub {
        font-size: 0.76rem;
        margin-top: 0.22rem;
    }

    /* 3-sloupcové detaily uvnitř BTC karty */
    .btc-stats {
        display: grid;
        grid-template-columns: repeat(3, 1fr);
        gap: 0.45rem;
        margin-top: 0.8rem;
        padding-top: 0.75rem;
        border-top: 1px solid #1e293b;
    }
    .btc-stat-lbl {
        font-size: 0.69rem;
        color: #64748b;
        text-transform: uppercase;
        letter-spacing: 0.04em;
    }
    .btc-stat-val {
        font-size: 0.86rem;
        font-weight: 700;
        color: #e2e8f0;
        margin-top: 0.1rem;
    }

    /* Alokační pruh (BTC vs. Akcie) */
    .alloc-bar {
        display: flex;
        height: 8px;
        border-radius: 999px;
        overflow: hidden;
        background: #1e293b;
        margin: 0.55rem 0 0.45rem 0;
    }
    .alloc-btc { background: linear-gradient(90deg, #f59e0b, #fbbf24); }
    .alloc-stk { background: linear-gradient(90deg, #38bdf8, #818cf8); }
    .alloc-legend {
        display: flex;
        justify-content: space-between;
        font-size: 0.76rem;
        color: #94a3b8;
    }
    .dot {
        display: inline-block;
        width: 8px;
        height: 8px;
        border-radius: 50%;
        margin-right: 5px;
        vertical-align: middle;
    }

    /* Kompaktní seznam pozic (připraveno pro 6–10+ akcií bez roztahování mobilu) */
    .asset-list {
        background: linear-gradient(180deg, #131926 0%, #0f141f 100%);
        border: 1px solid #1f293b;
        border-radius: 16px;
        overflow: hidden;
        margin-bottom: 0.7rem;
    }
    .asset-row {
        display: flex;
        justify-content: space-between;
        align-items: center;
        padding: 0.78rem 0.95rem;
        border-bottom: 1px solid #1a2232;
        gap: 0.6rem;
    }
    .asset-row:last-child {
        border-bottom: none;
    }
    .asset-left {
        display: flex;
        align-items: center;
        gap: 0.7rem;
        min-width: 0;
    }
    .asset-icon {
        width: 36px;
        height: 36px;
        border-radius: 10px;
        display: flex;
        align-items: center;
        justify-content: center;
        font-weight: 800;
        font-size: 0.74rem;
        flex-shrink: 0;
        letter-spacing: -0.02em;
    }
    .ico-btc {
        background: rgba(245, 158, 11, 0.16);
        color: #fbbf24;
        border: 1px solid rgba(245, 158, 11, 0.30);
    }
    .ico-stk {
        background: rgba(56, 189, 248, 0.14);
        color: #38bdf8;
        border: 1px solid rgba(56, 189, 248, 0.26);
    }
    .asset-name {
        font-size: 0.93rem;
        font-weight: 700;
        color: #f8fafc;
        line-height: 1.2;
        white-space: nowrap;
        overflow: hidden;
        text-overflow: ellipsis;
    }
    .asset-sub {
        font-size: 0.74rem;
        color: #94a3b8;
        margin-top: 0.16rem;
        white-space: nowrap;
        overflow: hidden;
        text-overflow: ellipsis;
    }
    .asset-right {
        text-align: right;
        flex-shrink: 0;
    }
    .asset-val {
        font-size: 0.94rem;
        font-weight: 700;
        color: #f8fafc;
        line-height: 1.2;
    }
    .asset-pnl {
        font-size: 0.75rem;
        margin-top: 0.16rem;
    }
    .tag-lock {
        font-size: 0.65rem;
        font-weight: 700;
        color: #fbbf24;
        background: rgba(245, 158, 11, 0.12);
        border-radius: 6px;
        padding: 0.08rem 0.35rem;
        margin-left: 0.35rem;
        vertical-align: middle;
    }
    .tag-demo {
        font-size: 0.64rem;
        font-weight: 700;
        color: #a78bfa;
        background: rgba(167, 139, 250, 0.14);
        border: 1px solid rgba(167, 139, 250, 0.3);
        border-radius: 6px;
        padding: 0.08rem 0.38rem;
        margin-left: 0.35rem;
        vertical-align: middle;
    }

    /* Prázdný stav pro akcie před krokem 2 */
    .empty-box {
        background: linear-gradient(180deg, #111723 0%, #0d121c 100%);
        border: 1px dashed #293548;
        border-radius: 16px;
        padding: 1.15rem 1rem;
        text-align: center;
        color: #94a3b8;
        font-size: 0.84rem;
        margin-bottom: 0.7rem;
    }
    .empty-box b {
        color: #e2e8f0;
    }

    /* Stylování tlačítka Obnovit */
    div.stButton > button {
        background: #141c2b;
        color: #e2e8f0;
        border: 1px solid #263248;
        border-radius: 12px;
        font-weight: 600;
        font-size: 0.84rem;
        padding: 0.42rem 0.8rem;
    }
    div.stButton > button:hover {
        background: #1c263a;
        border-color: #38bdf8;
        color: #ffffff;
    }
    </style>
    """
)


# ==============================================================================
# DATOVÁ VRSTVA — VEŘEJNÁ CENA BTC (OKX) + KURZ USD/CZK
# ==============================================================================
def okx_get(path: str, params: dict | None = None, timeout: int = 10) -> list:
    last_err = None
    for base in OKX_BASES:
        try:
            r = requests.get(f"{base}{path}", params=params or {}, timeout=timeout)
            r.raise_for_status()
            payload = r.json()
            if str(payload.get("code")) == "0":
                return payload.get("data", [])
            last_err = payload.get("msg", "OKX API error")
        except Exception as e:
            last_err = str(e)
    raise RuntimeError(f"OKX chyba ({path}): {last_err}")


@st.cache_data(ttl=15)
def fetch_btc_live() -> dict:
    ticker = okx_get("/api/v5/market/ticker", {"instId": "BTC-USDT"})
    s = ticker[0] if ticker else {}

    last_px = float(s.get("last", 0) or 0)
    open24 = float(s.get("open24h", last_px) or last_px)
    chg_usd = last_px - open24
    chg_pct = (chg_usd / open24 * 100.0) if open24 > 0 else 0.0

    return {
        "price_usd": last_px,
        "chg_24h_usd": chg_usd,
        "chg_24h_pct": chg_pct,
        "high_24h": float(s.get("high24h", 0) or 0),
        "low_24h": float(s.get("low24h", 0) or 0),
        "vol_24h_btc": float(s.get("vol24h", 0) or 0),
        "updated_at": datetime.now().strftime("%H:%M:%S"),
    }


@st.cache_data(ttl=1800)
def fetch_usd_czk_rate() -> float:
    for url in [
        "https://open.er-api.com/v6/latest/USD",
        "https://api.frankfurter.app/latest?from=USD&to=CZK",
    ]:
        try:
            r = requests.get(url, timeout=6)
            r.raise_for_status()
            rate = float(r.json().get("rates", {}).get("CZK", 0) or 0)
            if rate > 10:
                return round(rate, 2)
        except Exception:
            continue
    return 22.92


def load_banner_data_uri() -> str | None:
    """Načte vlastní 3D obrázek z repozitáře (banner.png / banner.jpg), pokud existuje."""
    for fname in BANNER_CANDIDATES:
        if os.path.exists(fname):
            ext = fname.rsplit(".", 1)[-1].lower()
            mime = "jpeg" if ext in ("jpg", "jpeg") else ext
            try:
                with open(fname, "rb") as f:
                    b64 = base64.b64encode(f.read()).decode("ascii")
                return f"data:image/{mime};base64,{b64}"
            except Exception:
                return None
    return None


def get_demo_stocks(usd_czk: float) -> list[dict]:
    """Pouze vizuální ukázka rozložení pro 7 akcií (vypnuto ve výchozím stavu)."""
    raw = [
        ("xASML", "ASML Holding", 0.35, 1290.0, 1361.6),
        ("xUNH", "UnitedHealth", 1.20, 338.0, 347.0),
        ("xVRT", "Vertiv Holdings", 2.80, 118.5, 126.4),
        ("xAAPL", "Apple Inc.", 1.90, 234.0, 229.8),
        ("xMETA", "Meta Platforms", 0.55, 705.0, 731.5),
        ("xLLY", "Eli Lilly", 0.28, 1280.0, 1334.6),
        ("xJNJ", "Johnson & Johnson", 1.50, 261.0, 257.6),
    ]
    out = []
    for ticker, name, qty, avg_usd, px_usd in raw:
        invested_czk = qty * avg_usd * usd_czk
        value_czk = qty * px_usd * usd_czk
        pnl_czk = value_czk - invested_czk
        pnl_pct = (pnl_czk / invested_czk * 100.0) if invested_czk > 0 else 0.0
        out.append(
            {
                "ticker": ticker,
                "name": name,
                "qty": qty,
                "avg_usd": avg_usd,
                "price_usd": px_usd,
                "invested_czk": invested_czk,
                "value_czk": value_czk,
                "pnl_czk": pnl_czk,
                "pnl_pct": pnl_pct,
            }
        )
    return out


# ==============================================================================
# FORMÁTOVÁNÍ
# ==============================================================================
def fmt_czk(val: float, signed: bool = False) -> str:
    if abs(val) < 0.5:
        val = 0.0
    sign = "+" if (signed and val > 0) else ""
    return f"{sign}{val:,.0f} Kč".replace(",", " ")


def fmt_usd(val: float, dec: int = 0, signed: bool = False) -> str:
    if dec == 0 and abs(val) < 0.5:
        val = 0.0
    sign = "+" if (signed and val > 0) else ""
    return f"{sign}${val:,.{dec}f}".replace(",", " ")


def cls_sign(val: float) -> str:
    return "pos" if val > 0 else ("neg" if val < 0 else "neu")


def pill_sign(val: float) -> str:
    return "pill-pos" if val > 0 else ("pill-neg" if val < 0 else "pill-neu")


# ==============================================================================
# NAČTENÍ ŽIVÝCH DAT A VÝPOČET PORTFOLIA
# ==============================================================================
try:
    btc = fetch_btc_live()
except Exception as e:
    st.error(f"Chyba načítání ceny BTC z OKX: {e}")
    st.stop()

usd_czk = fetch_usd_czk_rate()
btc_price_czk = btc["price_usd"] * usd_czk
vol_24h_str = f"{btc['vol_24h_btc']:,.0f}".replace(",", " ")

# Pevná BTC pozice (Trezor)
btc_value_czk = TREZOR_BTC * btc_price_czk
btc_pnl_czk = btc_value_czk - TREZOR_INVESTED_CZK
btc_pnl_pct = (btc_pnl_czk / TREZOR_INVESTED_CZK * 100.0) if TREZOR_INVESTED_CZK > 0 else 0.0
btc_avg_czk = TREZOR_INVESTED_CZK / TREZOR_BTC
btc_avg_usd = btc_avg_czk / usd_czk
btc_vs_avg_usd = btc["price_usd"] - btc_avg_usd

# ==============================================================================
# 1. HERO BANNER (VLASTNÍ 3D OBRÁZEK NEBO TMAVÉ 3D POZADÍ) + OBNOVIT
# ==============================================================================
banner_uri = load_banner_data_uri()
banner_img_html = f'<img class="hero-img" src="{banner_uri}" alt="3D Banner"/>' if banner_uri else ""

render_html(
    f"""
    <div class="hero-wrap">
        {banner_img_html}
        <div class="hero-overlay"></div>
        <div class="hero-content">
            <div class="hero-badge">PORTFOLIO 2027 • LIVE</div>
            <div class="hero-title">BTC &amp; Akcie</div>
            <div class="hero-sub">OKX Spot + Trezor &nbsp;•&nbsp; USD/CZK {usd_czk:.2f} Kč &nbsp;•&nbsp; {btc['updated_at']}</div>
        </div>
    </div>
    """
)

if st.button("🔄 Obnovit živé ceny", use_container_width=True):
    st.cache_data.clear()
    st.rerun()

# ==============================================================================
# 2. AKTUÁLNÍ DETAILY K BTC (ŽIVÁ CENA)
# ==============================================================================
render_html(
    """
    <div class="sec-head">
        <div class="sec-title">Bitcoin • Aktuální trh</div>
        <div class="sec-meta">OKX Spot BTC/USDT</div>
    </div>
    """
)

render_html(
    f"""
    <div class="card">
        <div style="display:flex; justify-content:space-between; align-items:center; gap:0.5rem;">
            <div>
                <div class="price-main">{fmt_usd(btc['price_usd'], 1)}</div>
                <div class="muted" style="margin-top:0.2rem;">{fmt_czk(btc_price_czk)} / 1 BTC</div>
            </div>
            <div style="text-align:right;">
                <div class="{pill_sign(btc['chg_24h_pct'])}">{btc['chg_24h_pct']:+.2f}%</div>
                <div class="muted" style="margin-top:0.25rem;">{fmt_usd(btc['chg_24h_usd'], 0, signed=True)} (24h)</div>
            </div>
        </div>
        <div class="btc-stats">
            <div>
                <div class="btc-stat-lbl">24H High</div>
                <div class="btc-stat-val">{fmt_usd(btc['high_24h'], 0)}</div>
            </div>
            <div>
                <div class="btc-stat-lbl">24H Low</div>
                <div class="btc-stat-val">{fmt_usd(btc['low_24h'], 0)}</div>
            </div>
            <div>
                <div class="btc-stat-lbl">Objem 24H</div>
                <div class="btc-stat-val">{vol_24h_str} BTC</div>
            </div>
        </div>
    </div>
    """
)

# ==============================================================================
# 3. CELKOVÉ PORTFOLIO (PŘIPRAVENO PRO BTC + 6–7+ AKCIÍ Z OKX)
# ==============================================================================
# V kroku 2 se sem automaticky načtou reálné akcie přes OKX Read-only API.
show_demo = st.toggle("👁️ Náhled vzhledu se 7 akciemi (jen ukázka)", value=False)
stock_positions = get_demo_stocks(usd_czk) if show_demo else []

stocks_value_czk = sum(s["value_czk"] for s in stock_positions)
stocks_invested_czk = sum(s["invested_czk"] for s in stock_positions)

total_value_czk = btc_value_czk + stocks_value_czk
total_invested_czk = TREZOR_INVESTED_CZK + stocks_invested_czk
total_pnl_czk = total_value_czk - total_invested_czk
total_pnl_pct = (total_pnl_czk / total_invested_czk * 100.0) if total_invested_czk > 0 else 0.0

btc_share_pct = (btc_value_czk / total_value_czk * 100.0) if total_value_czk > 0 else 100.0
stk_share_pct = max(0.0, 100.0 - btc_share_pct)

mode_meta = "UKÁZKA + TREZOR" if show_demo else "REÁLNÝ STAV"
render_html(
    f"""
    <div class="sec-head">
        <div class="sec-title">Celkové Portfolio</div>
        <div class="sec-meta">{mode_meta}</div>
    </div>
    """
)

pnl_cls = cls_sign(total_pnl_czk)
btc_pnl_cls = cls_sign(btc_pnl_czk)

render_html(
    f"""
    <div class="grid-2">
        <div class="kpi">
            <div class="kpi-lbl">Skutečná bilance</div>
            <div class="kpi-val">{fmt_czk(total_value_czk)}</div>
            <div class="kpi-sub muted">{1 + len(stock_positions)} {'aktivum' if not stock_positions else 'aktiv celkem'}</div>
        </div>
        <div class="kpi">
            <div class="kpi-lbl">Celkové PnL</div>
            <div class="kpi-val {pnl_cls}">{fmt_czk(total_pnl_czk, signed=True)}</div>
            <div class="kpi-sub {pnl_cls}">{total_pnl_pct:+.2f}%</div>
        </div>
        <div class="kpi">
            <div class="kpi-lbl">Investovaná částka</div>
            <div class="kpi-val">{fmt_czk(total_invested_czk)}</div>
            <div class="kpi-sub muted">Trezor {fmt_czk(TREZOR_INVESTED_CZK)}</div>
        </div>
        <div class="kpi">
            <div class="kpi-lbl">BTC AVG cena</div>
            <div class="kpi-val">{fmt_usd(btc_avg_usd, 0)}</div>
            <div class="kpi-sub {cls_sign(btc_vs_avg_usd)}">vs. trh {fmt_usd(btc_vs_avg_usd, 0, signed=True)}</div>
        </div>
    </div>
    """
)

# Alokační pruh (BTC vs. Akcie)
render_html(
    f"""
    <div class="card" style="padding:0.75rem 0.95rem;">
        <div style="display:flex; justify-content:space-between; align-items:center;">
            <span class="kpi-lbl" style="margin:0;">Rozložení majetku</span>
            <span class="muted">{fmt_czk(total_value_czk)}</span>
        </div>
        <div class="alloc-bar">
            <div class="alloc-btc" style="width:{btc_share_pct:.1f}%;"></div>
            <div class="alloc-stk" style="width:{stk_share_pct:.1f}%;"></div>
        </div>
        <div class="alloc-legend">
            <span><span class="dot" style="background:#fbbf24;"></span>Bitcoin <b>{btc_share_pct:.1f}%</b> ({fmt_czk(btc_value_czk)})</span>
            <span><span class="dot" style="background:#38bdf8;"></span>Akcie <b>{stk_share_pct:.1f}%</b> ({fmt_czk(stocks_value_czk)})</span>
        </div>
    </div>
    """
)

# ==============================================================================
# 4. POZICE — PEVNÝ BITCOIN (TREZOR)
# ==============================================================================
render_html(
    """
    <div class="sec-head">
        <div class="sec-title">Bitcoin • Trezor</div>
        <div class="sec-meta">Pevný stav</div>
    </div>
    """
)

render_html(
    f"""
    <div class="asset-list">
        <div class="asset-row">
            <div class="asset-left">
                <div class="asset-icon ico-btc">₿</div>
                <div style="min-width:0;">
                    <div class="asset-name">Bitcoin <span class="tag-lock">PEVNÉ</span></div>
                    <div class="asset-sub">{TREZOR_BTC:.4f} BTC • AVG {fmt_usd(btc_avg_usd, 0)} • Inv. {fmt_czk(TREZOR_INVESTED_CZK)}</div>
                </div>
            </div>
            <div class="asset-right">
                <div class="asset-val">{fmt_czk(btc_value_czk)}</div>
                <div class="asset-pnl {btc_pnl_cls}">{fmt_czk(btc_pnl_czk, signed=True)} ({btc_pnl_pct:+.1f}%)</div>
            </div>
        </div>
    </div>
    """
)

# ==============================================================================
# 5. POZICE — AKCIE (OKX API — PŘIPRAVENO PRO 6–7+ AKCIÍ)
# ==============================================================================
stk_meta = f"{len(stock_positions)} pozic • UKÁZKA" if show_demo else "Čeká na OKX API (Krok 2)"
render_html(
    f"""
    <div class="sec-head">
        <div class="sec-title">Akcie • OKX</div>
        <div class="sec-meta">{stk_meta}</div>
    </div>
    """
)

if stock_positions:
    rows_html = []
    for s in sorted(stock_positions, key=lambda x: x["value_czk"], reverse=True):
        s_cls = cls_sign(s["pnl_czk"])
        short_badge = s["ticker"].lstrip("x")[:4]
        share = (s["value_czk"] / total_value_czk * 100.0) if total_value_czk > 0 else 0.0
        demo_tag = '<span class="tag-demo">DEMO</span>' if show_demo else ""
        rows_html.append(
            f"""
            <div class="asset-row">
                <div class="asset-left">
                    <div class="asset-icon ico-stk">{short_badge}</div>
                    <div style="min-width:0;">
                        <div class="asset-name">{s['ticker']} {demo_tag}</div>
                        <div class="asset-sub">{s['qty']:.3f} ks • AVG {fmt_usd(s['avg_usd'], 1)} • Trh {fmt_usd(s['price_usd'], 1)} • {share:.1f}%</div>
                    </div>
                </div>
                <div class="asset-right">
                    <div class="asset-val">{fmt_czk(s['value_czk'])}</div>
                    <div class="asset-pnl {s_cls}">{fmt_czk(s['pnl_czk'], signed=True)} ({s['pnl_pct']:+.1f}%)</div>
                </div>
            </div>
            """
        )
    render_html(f'<div class="asset-list">{"".join(rows_html)}</div>')
else:
    render_html(
        """
        <div class="empty-box">
            <b>Zatím bez napojení na OKX API</b><br/>
            V kroku 2 připojíme nový Read-only API klíč a všechny tvoje nakoupené akcie z OKX
            (6, 7 i více) se tady automaticky zobrazí s počtem kusů, AVG cenou, hodnotou v Kč a PnL.
        </div>
        """
    )
