import base64
from datetime import datetime, timezone
import hashlib
import hmac
from html import escape as html_escape
import os
import re
from urllib.parse import urlencode
import pandas as pd
import plotly.graph_objects as go
import requests
import streamlit as st

from fundamental_agent import (
    WATCHLIST,
    build_selectable_tickers,
    build_watchlist_metrics_rows,
    fetch_earnings_pead_history,
    fetch_quarterly_metrics_history,
    fetch_ticker_hard_metrics,
    fetch_watchlist_hard_metrics,
    fmt_cash_vs_debt_cs,
    fmt_pct_cs,
    fmt_pe_cs,
    fmt_usd_billions_cs,
    get_upcoming_earnings_summary,
    is_private_ticker,
    run_detailed_fundamental,
    run_quick_radar,
)

# ==============================================================================
# KONFIGURACE APLIKACE (MOBILE-FIRST | PORTFOLIO — BTC + AKCIE)
# ==============================================================================
APP_TITLE = "Portfolio"
OKX_BASES = [
    "https://www.okx.com",
    "https://eea.okx.com",
    "https://aws.okx.com",
]
BANNER_CANDIDATES = ["banner.png", "banner.jpg", "banner.jpeg", "banner.webp"]

# Pevná část BTC — neměnná
FIXED_BTC = 0.0395
FIXED_BTC_INVESTED_CZK = 53000.0

# Filtr aktiv z obchodního účtu (ignorovat fiat/stablecoiny a drobky pod 20 Kč)
IGNORED_CCYS = {"USDC", "USDT", "USDG", "EUR", "USD", "CZK", "DAI", "FDUSD"}
DUST_THRESHOLD_CZK = 20.0

# Počátek počítání Trading PnL (uzavřené pozice od 1. 1. 2027 00:00 UTC)
TRADING_PNL_START_UTC = datetime(2027, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
TRADING_PNL_START_MS = int(TRADING_PNL_START_UTC.timestamp() * 1000)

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
# TMAVÝ FINTECH STYL (MOBILE-FIRST)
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
        padding-left: 0.85rem !important;
        padding-right: 0.85rem !important;
        max-width: 640px !important;
    }

    /* Hero banner — vycentrovaný žlutý nadpis uprostřed + podpora 3D obrázku */
    .hero-wrap {
        position: relative;
        border-radius: 18px;
        overflow: hidden;
        border: 1px solid rgba(148, 163, 184, 0.16);
        margin-bottom: 0.85rem;
        min-height: 136px;
        background:
            radial-gradient(circle at 80% 25%, rgba(245, 158, 11, 0.25), transparent 52%),
            radial-gradient(circle at 20% 80%, rgba(56, 189, 248, 0.18), transparent 55%),
            linear-gradient(135deg, #111827 0%, #0d1320 55%, #090d16 100%);
        display: flex;
        flex-direction: column;
        justify-content: center;
        align-items: center;
        text-align: center;
        padding: 1.1rem 1rem;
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
        background: linear-gradient(180deg, rgba(10, 13, 20, 0.35) 0%, rgba(10, 13, 20, 0.78) 100%);
    }
    .hero-content {
        position: relative;
        z-index: 2;
        display: flex;
        flex-direction: column;
        align-items: center;
        justify-content: center;
    }
    .hero-badge {
        display: inline-block;
        font-size: 0.74rem;
        font-weight: 800;
        letter-spacing: 0.12em;
        text-transform: uppercase;
        color: #fbbf24;
        background: rgba(245, 158, 11, 0.16);
        border: 1px solid rgba(245, 158, 11, 0.35);
        padding: 0.24rem 0.75rem;
        border-radius: 999px;
        margin-bottom: 0.5rem;
    }
    .hero-title {
        font-size: 1.65rem;
        font-weight: 800;
        letter-spacing: -0.02em;
        color: #f8fafc;
        line-height: 1.15;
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
        font-size: 0.74rem;
        color: #64748b;
    }
    .portfolio-head {
        display: flex;
        justify-content: space-between;
        align-items: center;
        margin: 1.2rem 0 0.6rem 0;
        gap: 0.5rem;
    }
    .portfolio-title {
        font-size: 1.06rem;
        font-weight: 800;
        letter-spacing: 0.09em;
        text-transform: uppercase;
        color: #f8fafc;
        border-left: 3px solid #38bdf8;
        padding-left: 0.58rem;
        line-height: 1.15;
    }
    .portfolio-meta {
        font-size: 0.74rem;
        font-weight: 700;
        color: #38bdf8;
        background: rgba(56, 189, 248, 0.11);
        border: 1px solid rgba(56, 189, 248, 0.28);
        border-radius: 999px;
        padding: 0.16rem 0.6rem;
        white-space: nowrap;
    }

    /* Karty */
    .card {
        background: linear-gradient(180deg, #131b2c 0%, #0e1422 100%);
        border: 1px solid #1f2d45;
        border-radius: 16px;
        padding: 0.95rem 0.95rem;
        margin-bottom: 0.7rem;
        box-shadow: 0 6px 20px rgba(0, 0, 0, 0.25);
    }
    .btc-market-card {
        background: linear-gradient(180deg, #131d31 0%, #0e1525 100%);
        border: 1px solid rgba(56, 189, 248, 0.24);
        border-radius: 18px;
        padding: 1.05rem 0.95rem 0.92rem 0.95rem;
        margin: 0.75rem 0 0.85rem 0;
        box-shadow: 0 8px 24px rgba(0, 0, 0, 0.28);
        text-align: center;
    }
    .btc-market-head {
        display: flex;
        flex-direction: column;
        align-items: center;
        justify-content: center;
        text-align: center;
        gap: 0.42rem;
    }
    .btc-market-kicker {
        font-size: 0.72rem;
        font-weight: 700;
        letter-spacing: 0.11em;
        text-transform: uppercase;
        color: #94a3b8;
    }
    .price-main {
        font-size: 2.15rem;
        font-weight: 800;
        letter-spacing: -0.03em;
        line-height: 1.06;
        color: #f8fafc;
    }
    .pill-pos {
        display: inline-block;
        background: rgba(34, 197, 94, 0.14);
        color: #4ade80;
        border: 1px solid rgba(34, 197, 94, 0.28);
        border-radius: 999px;
        padding: 0.24rem 0.68rem;
        font-size: 0.88rem;
        font-weight: 700;
    }
    .pill-neg {
        display: inline-block;
        background: rgba(239, 68, 68, 0.14);
        color: #f87171;
        border: 1px solid rgba(239, 68, 68, 0.28);
        border-radius: 999px;
        padding: 0.24rem 0.68rem;
        font-size: 0.88rem;
        font-weight: 700;
    }
    .pill-neu {
        display: inline-block;
        background: rgba(148, 163, 184, 0.14);
        color: #cbd5e1;
        border: 1px solid rgba(148, 163, 184, 0.25);
        border-radius: 999px;
        padding: 0.24rem 0.68rem;
        font-size: 0.88rem;
        font-weight: 700;
    }
    .pos { color: #4ade80; font-weight: 700; }
    .neg { color: #f87171; font-weight: 700; }
    .neu { color: #cbd5e1; font-weight: 600; }
    .muted { color: #94a3b8; font-size: 0.80rem; }

    /* 5-sloupcové detaily uvnitř BTC karty (24H High, 24H Low, OI, CVD, Spot CVD vedle sebe) */
    .btc-stats-5 {
        display: grid;
        grid-template-columns: repeat(5, minmax(0, 1fr));
        gap: 0.28rem;
        margin-top: 0.85rem;
        padding-top: 0.78rem;
        border-top: 1px solid #1e293b;
    }
    .btc-stat-item {
        min-width: 0;
        text-align: center;
    }
    .btc-stat-lbl {
        font-size: 0.60rem;
        font-weight: 600;
        color: #64748b;
        text-transform: uppercase;
        letter-spacing: 0.03em;
        white-space: nowrap;
        overflow: hidden;
        text-overflow: ellipsis;
    }
    .btc-stat-val {
        font-size: 0.76rem;
        font-weight: 700;
        color: #e2e8f0;
        margin-top: 0.14rem;
        white-space: nowrap;
        letter-spacing: -0.02em;
    }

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

    /* Sjednocené karty pozic v sekci PORTFOLIO (BTC i budoucí akcie ve stejném stylu) */
    .pos-card {
        background: linear-gradient(180deg, #131b2c 0%, #0e1422 100%);
        border: 1px solid #1f2d45;
        border-radius: 16px;
        padding: 0.85rem 0.95rem;
        margin-bottom: 0.58rem;
        box-shadow: 0 6px 18px rgba(0, 0, 0, 0.22);
    }
    .asset-list {
        background: linear-gradient(180deg, #131b2c 0%, #0e1422 100%);
        border: 1px solid #1f2d45;
        border-radius: 16px;
        overflow: hidden;
        margin-bottom: 0.7rem;
    }
    .asset-row {
        display: flex;
        justify-content: space-between;
        align-items: center;
        gap: 0.6rem;
    }
    .asset-left {
        display: flex;
        align-items: flex-start;
        gap: 0.72rem;
        min-width: 0;
        flex: 1 1 auto;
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
        margin-top: 0.1rem;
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
        font-size: 0.95rem;
        font-weight: 700;
        color: #f8fafc;
        line-height: 1.22;
    }
    .asset-sub-line {
        font-size: 0.74rem;
        color: #94a3b8;
        margin-top: 0.18rem;
        line-height: 1.32;
        white-space: normal;
        overflow: visible;
        text-overflow: clip;
    }
    .asset-sub-inv {
        font-size: 0.73rem;
        color: #cbd5e1;
        margin-top: 0.12rem;
        line-height: 1.3;
        white-space: normal;
        overflow: visible;
        text-overflow: clip;
    }
    .asset-right {
        text-align: right;
        flex-shrink: 0;
    }
    .asset-val {
        font-size: 0.96rem;
        font-weight: 700;
        color: #f8fafc;
        line-height: 1.22;
        white-space: nowrap;
    }
    .asset-pnl {
        font-size: 0.75rem;
        margin-top: 0.18rem;
        white-space: nowrap;
    }
    .portfolio-info-card {
        background: linear-gradient(180deg, #111929 0%, #0d1320 100%);
        border: 1px solid #1e2c42;
        border-radius: 14px;
        padding: 0.68rem 0.9rem;
        margin-bottom: 0.7rem;
        color: #94a3b8;
        font-size: 0.78rem;
        line-height: 1.42;
        text-align: left;
    }
    .portfolio-info-card b {
        color: #e2e8f0;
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

    /* Karta Trading PnL */
    .tpnl-top {
        display: flex;
        justify-content: space-between;
        align-items: center;
        gap: 0.6rem;
    }
    .tpnl-main {
        font-size: 1.55rem;
        font-weight: 800;
        letter-spacing: -0.02em;
        line-height: 1.15;
    }
    .tpnl-foot {
        display: flex;
        justify-content: space-between;
        align-items: center;
        gap: 0.5rem;
        margin-top: 0.72rem;
        padding-top: 0.62rem;
        border-top: 1px solid #1e293b;
        font-size: 0.74rem;
        color: #94a3b8;
        flex-wrap: wrap;
    }

    /* Tlačítko Obnovit */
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

    /* Sekce Fundamentální analýza (AI) — modrý aktivní akcent bez výchozí červené */
    .stTabs [data-baseweb="tab-list"] {
        gap: 0.35rem;
        background: #0f1625;
        border: 1px solid #1f2d45;
        border-radius: 12px;
        padding: 0.25rem;
        margin-bottom: 0.65rem;
    }
    .stTabs [data-baseweb="tab"] {
        flex: 1 1 0;
        justify-content: center;
        background: transparent;
        color: #94a3b8;
        border-radius: 9px;
        padding: 0.46rem 0.6rem;
        font-size: 0.82rem;
        font-weight: 700;
        border: 1px solid transparent;
        transition: all 0.15s ease;
    }
    .stTabs [data-baseweb="tab"]:hover {
        color: #e2e8f0 !important;
        background: rgba(56, 189, 248, 0.08) !important;
    }
    .stTabs [aria-selected="true"] {
        background: #162238 !important;
        color: #f8fafc !important;
        border: 1px solid rgba(56, 189, 248, 0.45) !important;
        border-bottom: 2px solid #38bdf8 !important;
        box-shadow: 0 2px 10px rgba(56, 189, 248, 0.14) !important;
    }
    .stTabs [aria-selected="true"] p {
        color: #f8fafc !important;
    }
    .stTabs [data-baseweb="tab-highlight"] {
        background-color: #38bdf8 !important;
        height: 2px !important;
        display: none !important;
    }
    .stTabs [data-baseweb="tab-border"] {
        display: none !important;
    }

    /* Tmavomodrý Streamlit Selectbox + dropdown menu (místo výchozí šedé) */
    div[data-testid="stSelectbox"] div[data-baseweb="select"] > div,
    div[data-baseweb="select"] > div {
        background: linear-gradient(180deg, #141e32 0%, #101829 100%) !important;
        border: 1px solid rgba(56, 189, 248, 0.42) !important;
        border-radius: 12px !important;
        color: #f8fafc !important;
        min-height: 42px;
        box-shadow: 0 4px 14px rgba(0, 0, 0, 0.22);
        transition: border-color 0.15s ease, box-shadow 0.15s ease;
    }
    div[data-testid="stSelectbox"] div[data-baseweb="select"] > div > div,
    div[data-baseweb="select"] > div > div {
        background: transparent !important;
    }
    div[data-testid="stSelectbox"] div[data-baseweb="select"] > div:hover,
    div[data-testid="stSelectbox"] div[data-baseweb="select"] > div:focus-within,
    div[data-baseweb="select"] > div:hover,
    div[data-baseweb="select"] > div:focus-within {
        border-color: #38bdf8 !important;
        box-shadow: 0 0 0 1px rgba(56, 189, 248, 0.48), 0 4px 16px rgba(56, 189, 248, 0.16) !important;
    }
    div[data-testid="stSelectbox"] div[data-baseweb="select"] span,
    div[data-testid="stSelectbox"] div[data-baseweb="select"] input,
    div[data-baseweb="select"] span,
    div[data-baseweb="select"] input {
        color: #f8fafc !important;
        font-weight: 600;
        font-size: 0.88rem;
    }
    div[data-testid="stSelectbox"] div[data-baseweb="select"] svg,
    div[data-baseweb="select"] svg {
        fill: #38bdf8 !important;
        color: #38bdf8 !important;
    }
    div[data-baseweb="popover"],
    div[data-baseweb="menu"] {
        background: #101829 !important;
        border: 1px solid rgba(56, 189, 248, 0.42) !important;
        border-radius: 12px !important;
        box-shadow: 0 12px 30px rgba(0, 0, 0, 0.55) !important;
        overflow: hidden;
    }
    div[data-baseweb="popover"] > div,
    div[data-baseweb="popover"] ul[role="listbox"],
    ul[role="listbox"] {
        background: #101829 !important;
        color: #e2e8f0 !important;
        padding: 0.25rem !important;
    }
    ul[role="listbox"] li[role="option"] {
        background: transparent !important;
        color: #e2e8f0 !important;
        border-radius: 8px !important;
        margin: 0.1rem 0 !important;
        font-size: 0.86rem !important;
        font-weight: 500 !important;
        transition: background 0.12s ease, color 0.12s ease;
    }
    ul[role="listbox"] li[role="option"]:hover,
    ul[role="listbox"] li[role="option"]:focus {
        background: rgba(56, 189, 248, 0.18) !important;
        color: #ffffff !important;
    }
    ul[role="listbox"] li[role="option"][aria-selected="true"] {
        background: rgba(56, 189, 248, 0.26) !important;
        color: #ffffff !important;
        font-weight: 700 !important;
        border-left: 3px solid #38bdf8 !important;
    }
    .ai-meta-bar {
        display: flex;
        justify-content: space-between;
        align-items: center;
        flex-wrap: wrap;
        gap: 0.4rem;
        background: #111723;
        border: 1px solid #1f293b;
        border-radius: 12px;
        padding: 0.5rem 0.78rem;
        margin: 0.55rem 0 0.65rem 0;
        font-size: 0.73rem;
        color: #94a3b8;
    }
    .ai-badge {
        display: inline-block;
        background: rgba(56, 189, 248, 0.14);
        color: #38bdf8;
        border: 1px solid rgba(56, 189, 248, 0.28);
        border-radius: 999px;
        padding: 0.12rem 0.52rem;
        font-size: 0.70rem;
        font-weight: 700;
    }
    .ai-hint {
        color: #94a3b8;
        font-size: 0.77rem;
        margin-bottom: 0.55rem;
        line-height: 1.4;
    }
    .ai-subhead {
        font-size: 0.72rem;
        font-weight: 700;
        text-transform: uppercase;
        letter-spacing: 0.06em;
        color: #94a3b8;
        margin: 0.75rem 0 0.4rem 0;
    }
    .ern-alert-box {
        background: linear-gradient(180deg, rgba(239, 68, 68, 0.12) 0%, rgba(15, 20, 31, 0.96) 100%);
        border: 1px solid rgba(239, 68, 68, 0.36);
        border-radius: 14px;
        padding: 0.72rem 0.88rem;
        margin: 0.55rem 0 0.65rem 0;
    }
    .ern-alert-title {
        font-size: 0.76rem;
        font-weight: 800;
        color: #fca5a5;
        letter-spacing: 0.03em;
        margin-bottom: 0.4rem;
    }
    .ern-calm-box {
        background: #111723;
        border: 1px solid #1f293b;
        border-radius: 14px;
        padding: 0.65rem 0.85rem;
        margin: 0.55rem 0 0.65rem 0;
    }
    .ern-chips {
        display: flex;
        flex-wrap: wrap;
        gap: 0.35rem;
    }
    .ern-chip {
        display: inline-block;
        background: rgba(239, 68, 68, 0.16);
        color: #fecaca;
        border: 1px solid rgba(239, 68, 68, 0.34);
        border-radius: 999px;
        padding: 0.18rem 0.58rem;
        font-size: 0.74rem;
        font-weight: 700;
    }
    .ern-chip-neu {
        display: inline-block;
        background: rgba(148, 163, 184, 0.12);
        color: #cbd5e1;
        border: 1px solid rgba(148, 163, 184, 0.24);
        border-radius: 999px;
        padding: 0.18rem 0.58rem;
        font-size: 0.74rem;
        font-weight: 600;
    }
    .pead-banner {
        display: flex;
        justify-content: space-between;
        align-items: center;
        gap: 0.5rem;
        background: linear-gradient(180deg, #131926 0%, #0f141f 100%);
        border: 1px solid rgba(251, 191, 36, 0.30);
        border-radius: 14px;
        padding: 0.72rem 0.9rem;
        margin: 0.45rem 0 0.7rem 0;
    }
    .pead-jump-val {
        font-size: 1.15rem;
        font-weight: 800;
        color: #fbbf24;
        letter-spacing: -0.02em;
        flex-shrink: 0;
    }

    /* Kompaktní mobilní tmavé tabulky (100 % šířky bez horizontálního scrollu) */
    .ftable-wrap {
        background: linear-gradient(180deg, #131926 0%, #0f141f 100%);
        border: 1px solid #1f293b;
        border-radius: 14px;
        overflow: hidden;
        margin: 0.25rem 0 0.8rem 0;
        box-shadow: 0 6px 20px rgba(0, 0, 0, 0.22);
    }
    .ftable {
        width: 100%;
        table-layout: fixed;
        border-collapse: collapse;
        font-variant-numeric: tabular-nums;
    }
    .ftable thead th {
        background: rgba(15, 23, 42, 0.90);
        color: #94a3b8;
        font-size: 0.66rem;
        font-weight: 700;
        text-transform: uppercase;
        letter-spacing: 0.04em;
        padding: 0.54rem 0.4rem;
        border-bottom: 1px solid #1f293b;
        text-align: left;
        white-space: nowrap;
        overflow: hidden;
        text-overflow: ellipsis;
    }
    .ftable tbody td {
        padding: 0.52rem 0.4rem;
        border-bottom: 1px solid #1a2232;
        font-size: 0.76rem;
        color: #e2e8f0;
        vertical-align: middle;
        line-height: 1.25;
        white-space: nowrap;
        overflow: hidden;
        text-overflow: ellipsis;
    }
    .ftable tbody tr:last-child td {
        border-bottom: none;
    }
    .ftable .num {
        text-align: right;
    }
    .ftable .sub {
        display: block;
        font-size: 0.63rem;
        color: #64748b;
        font-weight: 500;
        margin-top: 0.1rem;
        white-space: nowrap;
        overflow: hidden;
        text-overflow: ellipsis;
    }

    /* Kompaktní legenda nad grafy */
    .chart-legend {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: 0.75rem;
        font-size: 0.71rem;
        color: #94a3b8;
        margin: 0.25rem 0 0.1rem 0.1rem;
    }
    .chart-leg-item {
        display: inline-flex;
        align-items: center;
        gap: 0.32rem;
    }
    .chart-swatch {
        display: inline-block;
        width: 9px;
        height: 9px;
        border-radius: 3px;
        flex-shrink: 0;
    }
    </style>
    """
)


# ==============================================================================
# DATOVÁ VRSTVA — VEŘEJNÁ I PRIVÁTNÍ API V5 (HMAC-SHA256)
# ==============================================================================
def safe_float(val, default: float = 0.0) -> float:
    if val is None or val == "":
        return default
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def get_secret_str(key: str, default: str = "") -> str:
    try:
        val = st.secrets.get(key, default)
        return str(val).strip() if val is not None else default
    except Exception:
        return default


def get_api_credentials() -> tuple[str, str, str] | None:
    api_key = get_secret_str("OKX_API_KEY")
    secret_key = get_secret_str("OKX_SECRET_KEY")
    passphrase = get_secret_str("OKX_PASSPHRASE")
    if api_key and secret_key and passphrase:
        return api_key, secret_key, passphrase
    return None


def get_trading_pnl_offset_usd() -> float:
    return safe_float(get_secret_str("TRADING_PNL_OFFSET_USD", "0.0"), 0.0)


def get_gemini_api_key() -> str:
    key = get_secret_str("GEMINI_API_KEY")
    if key:
        return key
    return str(os.environ.get("GEMINI_API_KEY", "") or "").strip()


def escape_st_markdown(text: str) -> str:
    """Escapuje znak $ tak, aby Streamlit nevykresloval dolarové částky jako LaTeX matematiku."""
    return re.sub(r"(?<!\\)\$", r"\\$", text or "")


@st.cache_data(ttl=3600, show_spinner=False)
def cached_watchlist_hard_metrics() -> dict:
    """Kešované stažení tvrdých metrik pro 19 firem (spouští se až po kliknutí na tlačítko)."""
    return fetch_watchlist_hard_metrics(cache_ttl=0)


@st.cache_data(ttl=3600, show_spinner=False)
def cached_ticker_hard_metrics(ticker: str) -> dict:
    """Kešované stažení tvrdých metrik pro 1 akcii."""
    return fetch_ticker_hard_metrics(ticker, cache_ttl=0)


@st.cache_data(ttl=3600, show_spinner=False)
def cached_ticker_pead(ticker: str) -> dict:
    """Kešované stažení historie posledních 6 Earnings + reakcí ceny (PEAD)."""
    return fetch_earnings_pead_history(ticker, limit=6, cache_ttl=0)


@st.cache_data(ttl=3600, show_spinner=False)
def cached_ticker_quarterly(ticker: str) -> dict:
    """Kešované stažení kvartální historie metrik (Tržby, marže, FCF)."""
    return fetch_quarterly_metrics_history(ticker, limit=6, cache_ttl=0)


def render_upcoming_earnings_banner(metrics_map: dict) -> None:
    """Zvýrazní firmy s Earnings do 14 dní (nebo zobrazí 3 nejbližší termíny)."""
    soon, upcoming = get_upcoming_earnings_summary(metrics_map, within_days=14)
    if soon:
        chips = "".join(
            f'<span class="ern-chip">🔴 {html_escape(m["ticker"])} ({html_escape(m["name"])}) — {html_escape(m["earnings_display"])}</span>'
            for m in soon
        )
        render_html(
            f"""
            <div class="ern-alert-box">
                <div class="ern-alert-title">📅 EARNINGS DO 14 DNÍ ({len(soon)})</div>
                <div class="ern-chips">{chips}</div>
            </div>
            """
        )
    elif upcoming:
        top3 = upcoming[:3]
        chips = "".join(
            f'<span class="ern-chip-neu">{html_escape(m["ticker"])} — {html_escape(m["earnings_display"])}</span>'
            for m in top3
        )
        render_html(
            f"""
            <div class="ern-calm-box">
                <div class="kpi-lbl" style="margin-bottom:0.35rem;">📅 Žádné Earnings do 14 dní • Nejbližší termíny</div>
                <div class="ern-chips">{chips}</div>
            </div>
            """
        )


def render_watchlist_metrics_table(metrics_map: dict) -> None:
    """Zobrazí srovnávací tabulku tvrdých metrik všech 19 firem."""
    rows = build_watchlist_metrics_rows(metrics_map)
    if not rows:
        return
    render_html('<div class="ai-subhead">Tvrdá fundamentální data (19 firem)</div>')
    df = pd.DataFrame(rows)
    st.dataframe(df, use_container_width=True, hide_index=True)


def _html_safe_text(val: object) -> str:
    """Escapuje HTML znaky i '$' (jako &#36;), aby Streamlit KaTeX nikdy nerozbil HTML tabulky."""
    return html_escape(str(val)).replace("$", "&#36;")


def _cls_optional_num(val: float | None) -> str:
    if val is None:
        return "neu"
    if val > 0.05:
        return "pos"
    if val < -0.05:
        return "neg"
    return "neu"


def _render_pead_chart(pead_rows: list[dict]) -> None:
    """Tenký tmavý sloupcový graf Den +1 vs. Týden +5d (chronologicky zleva -> vpravo, bez lišty)."""
    chron = list(reversed(pead_rows))
    x_labels = [str(r.get("chart_label") or r.get("date_short") or r.get("date_display", "")) for r in chron]
    d1_vals = [r.get("day1_pct") for r in chron]
    w5_vals = [r.get("week_after_pct") for r in chron]
    d1_colors = ["#22c55e" if (v is not None and v >= 0) else "#ef4444" for v in d1_vals]

    render_html(
        """
        <div class="chart-legend">
            <span class="chart-leg-item">
                <span class="chart-swatch" style="background:linear-gradient(90deg,#22c55e 50%,#ef4444 50%);"></span>
                Den +1 (+ / −)
            </span>
            <span class="chart-leg-item">
                <span class="chart-swatch" style="background:rgba(56,189,248,0.58); border:1px solid rgba(56,189,248,0.9);"></span>
                Týden +5d
            </span>
        </div>
        """
    )

    fig = go.Figure()
    fig.add_trace(
        go.Bar(
            name="Den +1",
            x=x_labels,
            y=d1_vals,
            marker=dict(color=d1_colors, line=dict(width=0)),
        )
    )
    fig.add_trace(
        go.Bar(
            name="Týden +5d",
            x=x_labels,
            y=w5_vals,
            marker=dict(
                color="rgba(56, 189, 248, 0.52)",
                line=dict(color="rgba(56, 189, 248, 0.88)", width=1),
            ),
        )
    )
    fig.update_layout(
        barmode="group",
        bargap=0.28,
        bargroupgap=0.08,
        height=190,
        showlegend=False,
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        margin=dict(l=38, r=8, t=8, b=28),
        font=dict(family="Inter, -apple-system, sans-serif", size=10, color="#94a3b8"),
        xaxis=dict(
            type="category",
            showgrid=False,
            tickfont=dict(size=10, color="#94a3b8"),
            fixedrange=True,
        ),
        yaxis=dict(
            ticksuffix="%",
            showgrid=True,
            gridcolor="rgba(148, 163, 184, 0.10)",
            zeroline=True,
            zerolinecolor="rgba(148, 163, 184, 0.45)",
            zerolinewidth=1,
            tickfont=dict(size=10, color="#94a3b8"),
            fixedrange=True,
        ),
    )
    st.plotly_chart(
        fig,
        use_container_width=True,
        config={"displayModeBar": False, "staticPlot": True},
    )


def _render_pead_html_table(pead_rows: list[dict]) -> None:
    """Vlastní tmavá 4sloupcová HTML tabulka (Datum | EPS | Den +1 | Týden +5d) bez horizontálního scrollu."""
    body_rows: list[str] = []
    for r in pead_rows:
        date_s = html_escape(str(r.get("date_short") or r.get("date_display", "—")))
        surp = r.get("surprise_pct")
        eps_cls = _cls_optional_num(surp)
        eps_pct = html_escape(str(r.get("eps_pct_display") or "—"))
        eps_pair = str(r.get("eps_pair_display") or "").strip()
        eps_sub = f'<span class="sub">{html_escape(eps_pair)}</span>' if eps_pair else ""

        d1_cls = _cls_optional_num(r.get("day1_pct"))
        d1_s = html_escape(str(r.get("day1_display", "—")))

        w5_cls = _cls_optional_num(r.get("week_after_pct"))
        w5_s = html_escape(str(r.get("week_after_display", "—")))

        body_rows.append(
            f"""
            <tr>
                <td>{date_s}</td>
                <td><span class="{eps_cls}">{eps_pct}</span>{eps_sub}</td>
                <td class="num {d1_cls}">{d1_s}</td>
                <td class="num {w5_cls}">{w5_s}</td>
            </tr>
            """
        )

    render_html(
        f"""
        <div class="ftable-wrap">
            <table class="ftable">
                <colgroup>
                    <col style="width:24%;"/>
                    <col style="width:32%;"/>
                    <col style="width:22%;"/>
                    <col style="width:22%;"/>
                </colgroup>
                <thead>
                    <tr>
                        <th>Datum</th>
                        <th>EPS</th>
                        <th class="num">Den +1</th>
                        <th class="num">Týden +5d</th>
                    </tr>
                </thead>
                <tbody>
                    {"".join(body_rows)}
                </tbody>
            </table>
        </div>
        """
    )


def _render_quarterly_chart(q_rows: list[dict]) -> None:
    """Tenký tmavý sloupcový graf Tržby vs. Free Cash Flow (v mld. USD, chronologicky zleva -> vpravo)."""
    chron = list(reversed(q_rows))
    x_labels = [str(q.get("quarter_label", "")) for q in chron]
    rev_vals = [q.get("revenue_bn") for q in chron]
    fcf_vals = [q.get("fcf_bn") for q in chron]

    if not any(v is not None for v in rev_vals) and not any(v is not None for v in fcf_vals):
        return

    fcf_colors = ["#22c55e" if (v is None or v >= 0) else "#ef4444" for v in fcf_vals]

    render_html(
        """
        <div class="chart-legend">
            <span class="chart-leg-item">
                <span class="chart-swatch" style="background:#38bdf8;"></span>
                Tržby (mld. &#36;)
            </span>
            <span class="chart-leg-item">
                <span class="chart-swatch" style="background:#22c55e;"></span>
                Free Cash Flow (mld. &#36;)
            </span>
        </div>
        """
    )

    fig = go.Figure()
    fig.add_trace(
        go.Bar(
            name="Tržby",
            x=x_labels,
            y=rev_vals,
            marker=dict(color="#38bdf8", line=dict(width=0)),
        )
    )
    fig.add_trace(
        go.Bar(
            name="FCF",
            x=x_labels,
            y=fcf_vals,
            marker=dict(color=fcf_colors, line=dict(width=0)),
        )
    )
    fig.update_layout(
        barmode="group",
        bargap=0.28,
        bargroupgap=0.08,
        height=175,
        showlegend=False,
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        margin=dict(l=44, r=8, t=8, b=26),
        font=dict(family="Inter, -apple-system, sans-serif", size=10, color="#94a3b8"),
        xaxis=dict(
            type="category",
            showgrid=False,
            tickfont=dict(size=10, color="#94a3b8"),
            fixedrange=True,
        ),
        yaxis=dict(
            tickprefix="$",
            ticksuffix="B",
            showgrid=True,
            gridcolor="rgba(148, 163, 184, 0.10)",
            zeroline=True,
            zerolinecolor="rgba(148, 163, 184, 0.45)",
            zerolinewidth=1,
            tickfont=dict(size=10, color="#94a3b8"),
            fixedrange=True,
        ),
    )
    st.plotly_chart(
        fig,
        use_container_width=True,
        config={"displayModeBar": False, "staticPlot": True},
    )


def _render_quarterly_html_table(q_rows: list[dict]) -> None:
    """Vlastní tmavá 4sloupcová HTML tabulka (Kvartál | Tržby | Hrubá / Prov. | FCF) bez scrollu."""
    body_rows: list[str] = []
    for q in q_rows:
        q_lbl = _html_safe_text(q.get("quarter_label", "—"))
        rev_s = _html_safe_text(q.get("revenue_display", "—"))
        rev_chg = str(q.get("rev_chg_display") or "").strip()
        rev_sub = f'<span class="sub">{_html_safe_text(rev_chg)}</span>' if rev_chg else ""
        mar_s = _html_safe_text(q.get("margins_display", "—"))

        fcf_num = q.get("fcf")
        fcf_cls = "pos" if (fcf_num is not None and fcf_num > 0) else ("neg" if (fcf_num is not None and fcf_num < 0) else "neu")
        fcf_s = _html_safe_text(q.get("fcf_display", "—"))

        body_rows.append(
            f"""
            <tr>
                <td><b>{q_lbl}</b></td>
                <td class="num">{rev_s}{rev_sub}</td>
                <td class="num">{mar_s}</td>
                <td class="num {fcf_cls}">{fcf_s}</td>
            </tr>
            """
        )

    render_html(
        f"""
        <div class="ftable-wrap">
            <table class="ftable">
                <colgroup>
                    <col style="width:18%;"/>
                    <col style="width:28%;"/>
                    <col style="width:30%;"/>
                    <col style="width:24%;"/>
                </colgroup>
                <thead>
                    <tr>
                        <th>Kvartál</th>
                        <th class="num">Tržby</th>
                        <th class="num">Hrubá / Prov.</th>
                        <th class="num">FCF</th>
                    </tr>
                </thead>
                <tbody>
                    {"".join(body_rows)}
                </tbody>
            </table>
        </div>
        """
    )


def render_detail_hard_metrics_and_pead(
    ticker: str,
    metrics: dict | None,
    pead: dict | None,
    quarterly: dict | None = None,
) -> None:
    """Vykreslí přehled 6 tvrdých metrik, graf + tabulku 6 Earnings (PEAD) a kvartální vývoj metrik."""
    if is_private_ticker(ticker) or (metrics and metrics.get("is_private")):
        render_html(
            """
            <div class="empty-box" style="margin-top:0.55rem;">
                <b>Neveřejná firma bez burzovních výkazů</b><br/>
                Pro tento titul nejsou na Yahoo Finance veřejné finanční výkazy ani burzovní historie reakcí na earnings (PEAD).
                Níže je aktuální živý RSS fundamentální rozbor včetně sledování IPO, valuace, lockup expirací a ředění.
            </div>
            """
        )
        return

    if metrics:
        days_ern = metrics.get("days_to_earnings")
        ern_is_soon = isinstance(days_ern, int) and 0 <= days_ern <= 14
        ern_cls = "neg" if ern_is_soon else ""
        ern_disp = ("🔴 " if ern_is_soon else "") + str(metrics.get("earnings_display", "—"))

        from_high = metrics.get("pct_from_52w_high")
        high_cls = "neg" if (from_high is not None and from_high <= -15) else ("pos" if (from_high is not None and from_high >= -3) else "neu")

        rev_yoy = metrics.get("revenue_growth_yoy")
        rev_cls = "pos" if (rev_yoy is not None and rev_yoy > 0) else ("neg" if (rev_yoy is not None and rev_yoy < 0) else "neu")

        fcf_val = metrics.get("free_cash_flow")
        fcf_cls = "pos" if (fcf_val is not None and fcf_val > 0) else ("neg" if (fcf_val is not None and fcf_val < 0) else "neu")

        render_html('<div class="ai-subhead">Tvrdé fundamentální metriky (yfinance)</div>')
        render_html(
            f"""
            <div class="grid-2">
                <div class="kpi">
                    <div class="kpi-lbl">Další Earnings</div>
                    <div class="kpi-val {ern_cls}" style="font-size:1.0rem;">{html_escape(ern_disp)}</div>
                    <div class="kpi-sub muted">{"Pozor: do 14 dní" if ern_is_soon else "Kalendář výsledků"}</div>
                </div>
                <div class="kpi">
                    <div class="kpi-lbl">Od 52T High</div>
                    <div class="kpi-val {high_cls}" style="font-size:1.05rem;">{html_escape(fmt_pct_cs(from_high, signed=True))}</div>
                    <div class="kpi-sub muted">52T vzdálenost od maxima</div>
                </div>
                <div class="kpi">
                    <div class="kpi-lbl">Valuace (P/E)</div>
                    <div class="kpi-val" style="font-size:1.05rem;">Fwd {html_escape(fmt_pe_cs(metrics.get("forward_pe")))}</div>
                    <div class="kpi-sub muted">Trailing P/E: {html_escape(fmt_pe_cs(metrics.get("trailing_pe")))}</div>
                </div>
                <div class="kpi">
                    <div class="kpi-lbl">Růst tržeb YoY</div>
                    <div class="kpi-val {rev_cls}" style="font-size:1.05rem;">{html_escape(fmt_pct_cs(rev_yoy, signed=True))}</div>
                    <div class="kpi-sub muted">Meziroční tempo</div>
                </div>
                <div class="kpi">
                    <div class="kpi-lbl">Marže (Hrubá / Prov.)</div>
                    <div class="kpi-val" style="font-size:1.0rem;">{html_escape(fmt_pct_cs(metrics.get("gross_margin")))} / {html_escape(fmt_pct_cs(metrics.get("operating_margin")))}</div>
                    <div class="kpi-sub muted">Hrubá / Provozní marže</div>
                </div>
                <div class="kpi">
                    <div class="kpi-lbl">Free Cash Flow</div>
                    <div class="kpi-val {fcf_cls}" style="font-size:1.05rem;">{_html_safe_text(fmt_usd_billions_cs(fcf_val))}</div>
                    <div class="kpi-sub muted">Hotovost / Dluh: {_html_safe_text(fmt_cash_vs_debt_cs(metrics.get("total_cash"), metrics.get("total_debt")))}</div>
                </div>
            </div>
            """
        )

    # Historie posledních 6 Earnings vs. reálný pohyb ceny (PEAD) — graf + čistá HTML tabulka
    render_html('<div class="ai-subhead">Historie posledních 6 Earnings vs. pohyb ceny (PEAD)</div>')
    if pead and pead.get("rows"):
        avg_disp = html_escape(str(pead.get("avg_abs_day1_display", "—")))
        render_html(
            f"""
            <div class="pead-banner">
                <div>
                    <div class="kpi-lbl" style="margin:0;">Průměrný skok v Den +1</div>
                    <div class="muted" style="font-size:0.73rem;">Typické riziko gapu po výsledcích ({len(pead['rows'])} reportů)</div>
                </div>
                <div class="pead-jump-val">{avg_disp}</div>
            </div>
            """
        )
        _render_pead_chart(pead["rows"])
        _render_pead_html_table(pead["rows"])
    else:
        note = (pead or {}).get("note") or "Historie proběhlých earnings nebyla pro tento ticker nalezena."
        render_html(f'<div class="empty-box">{html_escape(note)}</div>')

    # Kvartální vývoj metrik (vázaný na earnings) — graf Tržby vs. FCF + čistá HTML tabulka
    render_html('<div class="ai-subhead">Kvartální vývoj metrik (vázaný na Earnings)</div>')
    if quarterly and quarterly.get("rows"):
        _render_quarterly_chart(quarterly["rows"])
        _render_quarterly_html_table(quarterly["rows"])
    else:
        q_note = (quarterly or {}).get("note") or "Čtvrtletní finanční výkazy nejsou pro tento ticker dostupné."
        render_html(f'<div class="empty-box">{html_escape(q_note)}</div>')


def render_ai_result(result: dict) -> None:
    """Vykreslí výsledek Fundamentálního AI Agenta včetně metadat a živých RSS zdrojů."""
    gen_dt = result.get("generated_at")
    ts_str = gen_dt.astimezone().strftime("%d. %m. %Y %H:%M") if isinstance(gen_dt, datetime) else "—"
    model_safe = html_escape(str(result.get("model", "gemini-3.5-flash-lite")))
    sources = result.get("sources") or []
    rss_count = int(result.get("rss_count") or len(sources))
    grounded_label = (
        f"📰 Živé RSS ({rss_count} zpráv)"
        if rss_count > 0
        else "📰 Živé RSS"
    )
    render_html(
        f"""
        <div class="ai-meta-bar">
            <span><span class="ai-badge">{grounded_label}</span> &nbsp;<code>{model_safe}</code></span>
            <span>{html_escape(ts_str)}</span>
        </div>
        """
    )
    with st.container(border=True):
        st.markdown(escape_st_markdown(result.get("text", "")))

    if sources:
        with st.expander(f"🔗 Ověřené RSS zdroje ({len(sources)})", expanded=False):
            lines = []
            for src in sources[:30]:
                title = str(src.get("title", "Zdroj")).replace("[", "(").replace("]", ")")
                uri = str(src.get("uri", "")).strip()
                if uri:
                    lines.append(f"- [{title}]({uri})")
            if lines:
                st.markdown("\n".join(lines))


def sanitize_err(msg: str) -> str:
    return re.sub(r"(?i)\bokx\b", "API", str(msg or "")).strip()


def okx_get(path: str, params: dict | None = None, timeout: int = 8) -> list:
    last_err = None
    for base in OKX_BASES:
        try:
            r = requests.get(f"{base}{path}", params=params or {}, timeout=timeout)
            r.raise_for_status()
            payload = r.json()
            if str(payload.get("code")) == "0":
                return payload.get("data", [])
            last_err = sanitize_err(payload.get("msg", "API error"))
        except Exception as e:
            last_err = type(e).__name__
    raise RuntimeError(f"Chyba načítání tržních dat ({last_err})")


def okx_private_get(
    path: str,
    params: dict | None = None,
    timeout: int = 10,
) -> list:
    creds = get_api_credentials()
    if not creds:
        raise RuntimeError("API klíče nejsou nastaveny.")
    api_key, secret_key, passphrase = creds

    query = urlencode(params) if params else ""
    request_path = f"{path}?{query}" if query else path

    last_err = None
    for base in OKX_BASES:
        try:
            timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
            prehash = f"{timestamp}GET{request_path}"
            signature = base64.b64encode(
                hmac.new(
                    secret_key.encode("utf-8"),
                    prehash.encode("utf-8"),
                    hashlib.sha256,
                ).digest()
            ).decode("utf-8")

            headers = {
                "OK-ACCESS-KEY": api_key,
                "OK-ACCESS-SIGN": signature,
                "OK-ACCESS-TIMESTAMP": timestamp,
                "OK-ACCESS-PASSPHRASE": passphrase,
                "Content-Type": "application/json",
            }
            r = requests.get(f"{base}{request_path}", headers=headers, timeout=timeout)
            if r.status_code == 200:
                payload = r.json()
                if str(payload.get("code")) == "0":
                    return payload.get("data", [])
                last_err = f"code {payload.get('code')}: {sanitize_err(payload.get('msg', 'API error'))}"
            else:
                try:
                    payload = r.json()
                    last_err = f"HTTP {r.status_code} ({payload.get('code', '')}: {sanitize_err(payload.get('msg', ''))})"
                except Exception:
                    last_err = f"HTTP {r.status_code}"
        except Exception as e:
            last_err = type(e).__name__
    raise RuntimeError(f"Chyba autentizace nebo připojení k účtu ({last_err})")


@st.cache_data(ttl=30)
def fetch_trading_stocks(usd_czk: float) -> list[dict]:
    """Načte akcie z obchodního účtu (/api/v5/account/balance), bez fiat/stablecoinů a drobků < 20 Kč."""
    data = okx_private_get("/api/v5/account/balance", timeout=10)
    if not data:
        return []

    details = data[0].get("details", []) or []
    out: list[dict] = []
    for d in details:
        ticker = str(d.get("ccy", "") or "").strip()
        if not ticker or ticker.upper() in IGNORED_CCYS:
            continue

        qty = safe_float(d.get("eq"), 0.0)
        if qty <= 0:
            qty = safe_float(d.get("cashBal"), 0.0)
        if qty <= 0:
            continue

        eq_usd = safe_float(d.get("eqUsd"), 0.0)
        value_czk = eq_usd * usd_czk
        if value_czk < DUST_THRESHOLD_CZK:
            continue

        price_usd = (eq_usd / qty) if qty > 0 else 0.0

        avg_usd = safe_float(d.get("openAvgPx"), 0.0)
        if avg_usd <= 0:
            avg_usd = safe_float(d.get("accAvgPx"), 0.0)

        has_avg = avg_usd > 0
        if has_avg:
            invested_czk = qty * avg_usd * usd_czk
            pnl_czk = value_czk - invested_czk
            pnl_pct = (pnl_czk / invested_czk * 100.0) if invested_czk > 0 else 0.0
        else:
            invested_czk = value_czk
            pnl_czk = 0.0
            pnl_pct = 0.0

        out.append(
            {
                "ticker": ticker,
                "name": ticker,
                "qty": qty,
                "avg_usd": avg_usd,
                "has_avg": has_avg,
                "price_usd": price_usd,
                "invested_czk": invested_czk,
                "value_czk": value_czk,
                "pnl_czk": pnl_czk,
                "pnl_pct": pnl_pct,
            }
        )

    out.sort(key=lambda x: x["value_czk"], reverse=True)
    return out


@st.cache_data(ttl=60)
def fetch_trading_pnl_closed() -> dict:
    """Načte čisté realizované PnL uzavřených pozic od 1. 1. 2027 00:00 UTC + offset ze secrets."""
    realized_usd = 0.0
    closed_count = 0
    seen_keys: set[tuple[str, str, str]] = set()
    after_cursor: str | None = None

    for _ in range(30):
        params: dict[str, str] = {"limit": "100"}
        if after_cursor:
            params["after"] = after_cursor

        rows = okx_private_get("/api/v5/account/positions-history", params=params, timeout=10)
        if not rows:
            break

        reached_cutoff = False
        for row in rows:
            u_time_str = str(row.get("uTime", "") or "")
            u_time_ms = int(safe_float(u_time_str, 0.0))
            if u_time_ms < TRADING_PNL_START_MS:
                reached_cutoff = True
                continue

            dedup_key = (
                str(row.get("posId", "") or ""),
                u_time_str,
                str(row.get("cTime", "") or ""),
            )
            if dedup_key in seen_keys:
                continue
            seen_keys.add(dedup_key)

            realized_usd += safe_float(row.get("realizedPnl"), 0.0)
            closed_count += 1

        if reached_cutoff or len(rows) < 100:
            break

        next_cursor = str(rows[-1].get("uTime", "") or "")
        if not next_cursor or next_cursor == after_cursor:
            break
        after_cursor = next_cursor

    offset_usd = get_trading_pnl_offset_usd()
    total_usd = realized_usd + offset_usd
    return {
        "realized_usd": realized_usd,
        "offset_usd": offset_usd,
        "total_usd": total_usd,
        "closed_count": closed_count,
    }


@st.cache_data(ttl=15)
def fetch_btc_live() -> dict:
    ticker = okx_get("/api/v5/market/ticker", {"instId": "BTC-USDT"})
    s = ticker[0] if ticker else {}

    last_px = float(s.get("last", 0) or 0)
    open24 = float(s.get("open24h", last_px) or last_px)
    chg_pct = ((last_px - open24) / open24 * 100.0) if open24 > 0 else 0.0

    return {
        "price_usd": last_px,
        "chg_24h_pct": chg_pct,
        "high_24h": float(s.get("high24h", 0) or 0),
        "low_24h": float(s.get("low24h", 0) or 0),
    }


@st.cache_data(ttl=60)
def fetch_btc_flow_okx(btc_price: float) -> dict:
    """Načte OI (BTC) a 24H Perp CVD + 24H Spot CVD (BTC) čistě z jednoho zdroje pro férové srovnání."""
    oi_btc = 0.0
    oi_ok = False
    for inst_id in ("BTC-USDT-SWAP", "BTC-USD-SWAP", "BTC-USDC-SWAP"):
        try:
            data = okx_get("/api/v5/public/open-interest", {"instType": "SWAP", "instId": inst_id}, timeout=6)
            if data:
                oi_btc += float(data[0].get("oiCcy", 0) or 0)
                oi_ok = True
        except Exception:
            continue

    perp_cvd_btc = None
    try:
        rows = okx_get(
            "/api/v5/rubik/stat/taker-volume",
            {"ccy": "BTC", "instType": "CONTRACTS", "period": "1H"},
            timeout=6,
        )
        if rows and btc_price > 0:
            rows_sorted = sorted(rows, key=lambda x: int(x[0]))[-24:]
            delta_usd = sum(float(r[2]) - float(r[1]) for r in rows_sorted)
            perp_cvd_btc = delta_usd / btc_price
    except Exception:
        pass

    spot_cvd_btc = None
    try:
        rows = okx_get(
            "/api/v5/rubik/stat/taker-volume",
            {"ccy": "BTC", "instType": "SPOT", "period": "1H"},
            timeout=6,
        )
        if rows:
            rows_sorted = sorted(rows, key=lambda x: int(x[0]))[-24:]
            spot_cvd_btc = sum(float(r[2]) - float(r[1]) for r in rows_sorted)
    except Exception:
        pass

    return {
        "oi_btc": oi_btc if oi_ok else None,
        "perp_cvd_btc": perp_cvd_btc,
        "spot_cvd_btc": spot_cvd_btc,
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
                "has_avg": True,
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


def fmt_compact_btc(val: float, signed: bool = False) -> str:
    if abs(val) < 0.5:
        return "0"
    sign = "+" if (signed and val > 0) else ("-" if val < 0 else "")
    a = abs(val)
    if a >= 10000:
        return f"{sign}{a / 1000.0:.1f}k"
    if a >= 1000:
        return f"{sign}{a / 1000.0:.2f}k"
    return f"{sign}{a:,.0f}".replace(",", " ")


def fmt_qty(val: float) -> str:
    if val < 0.01:
        return f"{val:.4f}"
    return f"{val:.3f}"


def fmt_price_usd(val: float) -> str:
    dec = 2 if val < 10 else 1
    return fmt_usd(val, dec)


def plural_cs(n: int, one: str, few: str, many: str) -> str:
    if n == 1:
        return f"{n} {one}"
    if 2 <= n <= 4:
        return f"{n} {few}"
    return f"{n} {many}"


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
    st.error(f"Chyba načítání ceny BTC: {e}")
    st.stop()

flow = fetch_btc_flow_okx(btc["price_usd"])
usd_czk = fetch_usd_czk_rate()
btc_price_czk = btc["price_usd"] * usd_czk

# Pevná BTC pozice
btc_value_czk = FIXED_BTC * btc_price_czk
btc_pnl_czk = btc_value_czk - FIXED_BTC_INVESTED_CZK
btc_pnl_pct = (btc_pnl_czk / FIXED_BTC_INVESTED_CZK * 100.0) if FIXED_BTC_INVESTED_CZK > 0 else 0.0
btc_avg_czk = FIXED_BTC_INVESTED_CZK / FIXED_BTC
btc_avg_usd = btc_avg_czk / usd_czk
btc_vs_avg_usd = btc["price_usd"] - btc_avg_usd

# ==============================================================================
# 1. HERO BANNER
# ==============================================================================
banner_uri = load_banner_data_uri()
banner_img_html = f'<img class="hero-img" src="{banner_uri}" alt="3D Banner"/>' if banner_uri else ""

render_html(
    f"""
    <div class="hero-wrap">
        {banner_img_html}
        <div class="hero-overlay"></div>
        <div class="hero-content">
            <div class="hero-badge">PORTFOLIO • LIVE</div>
            <div class="hero-title">BTC &amp; Akcie</div>
        </div>
    </div>
    """
)

if st.button("🔄 Obnovit živé ceny", use_container_width=True):
    st.cache_data.clear()
    st.rerun()

# ==============================================================================
# 2. BITCOIN • AKTUÁLNÍ TRH (VYCENTROVANÁ KARTA + 5 STATISTIK POD TÍM)
# ==============================================================================
oi_str = fmt_compact_btc(flow["oi_btc"], signed=False) if flow["oi_btc"] is not None else "—"
cvd_str = fmt_compact_btc(flow["perp_cvd_btc"], signed=True) if flow["perp_cvd_btc"] is not None else "—"
spot_str = fmt_compact_btc(flow["spot_cvd_btc"], signed=True) if flow["spot_cvd_btc"] is not None else "—"

cvd_cls = cls_sign(flow["perp_cvd_btc"]) if flow["perp_cvd_btc"] is not None else "neu"
spot_cls = cls_sign(flow["spot_cvd_btc"]) if flow["spot_cvd_btc"] is not None else "neu"

render_html(
    f"""
    <div class="btc-market-card">
        <div class="btc-market-head">
            <div class="btc-market-kicker">Bitcoin • Aktuální trh</div>
            <div class="price-main">{_html_safe_text(fmt_usd(btc['price_usd'], 1))}</div>
            <div class="{pill_sign(btc['chg_24h_pct'])}">{btc['chg_24h_pct']:+.2f}% (24h)</div>
        </div>
        <div class="btc-stats-5">
            <div class="btc-stat-item">
                <div class="btc-stat-lbl">24H High</div>
                <div class="btc-stat-val">{_html_safe_text(fmt_usd(btc['high_24h'], 0))}</div>
            </div>
            <div class="btc-stat-item">
                <div class="btc-stat-lbl">24H Low</div>
                <div class="btc-stat-val">{_html_safe_text(fmt_usd(btc['low_24h'], 0))}</div>
            </div>
            <div class="btc-stat-item">
                <div class="btc-stat-lbl">OI</div>
                <div class="btc-stat-val">{oi_str}</div>
            </div>
            <div class="btc-stat-item">
                <div class="btc-stat-lbl">CVD</div>
                <div class="btc-stat-val {cvd_cls}">{cvd_str}</div>
            </div>
            <div class="btc-stat-item">
                <div class="btc-stat-lbl">Spot CVD</div>
                <div class="btc-stat-val {spot_cls}">{spot_str}</div>
            </div>
        </div>
    </div>
    """
)

# ==============================================================================
# 3. PORTFOLIO (SJEDNOCENÝ PŘEHLED — BITCOIN + AKCIE Z OBCHODNÍHO ÚČTU)
# ==============================================================================
api_connected = False
api_error: str | None = None
live_stocks: list[dict] = []
trading_pnl_data: dict | None = None
trading_pnl_error: str | None = None

if get_api_credentials() is not None:
    try:
        live_stocks = fetch_trading_stocks(usd_czk)
        api_connected = True
    except Exception as e:
        api_error = str(e)

    if api_connected:
        try:
            trading_pnl_data = fetch_trading_pnl_closed()
        except Exception as e:
            trading_pnl_error = str(e)

if api_connected:
    show_demo = False
    stock_positions = live_stocks
else:
    if api_error:
        st.warning(f"Nepodařilo se načíst data z obchodního účtu: {api_error}")
    show_demo = st.toggle("👁️ Náhled vzhledu se 7 akciemi (jen ukázka)", value=False)
    stock_positions = get_demo_stocks(usd_czk) if show_demo else []

stocks_value_czk = sum(s["value_czk"] for s in stock_positions)
stocks_invested_czk = sum(s["invested_czk"] for s in stock_positions)

total_value_czk = btc_value_czk + stocks_value_czk
btc_share_pct = (btc_value_czk / total_value_czk * 100.0) if total_value_czk > 0 else 100.0
stk_share_pct = max(0.0, 100.0 - btc_share_pct)

btc_pnl_cls = cls_sign(btc_pnl_czk)
positions_total = 1 + len(stock_positions)
pos_count_label = plural_cs(positions_total, "pozice", "pozice", "pozic")
if api_connected:
    portfolio_meta = f"{pos_count_label} • LIVE"
elif show_demo:
    portfolio_meta = f"{pos_count_label} • UKÁZKA"
else:
    portfolio_meta = f"{pos_count_label} • REÁLNÝ STAV"

render_html(
    f"""
    <div class="portfolio-head">
        <div class="portfolio-title">PORTFOLIO</div>
        <div class="portfolio-meta">{portfolio_meta}</div>
    </div>
    """
)

# Alokační pruh zobraz jen když jsou v portfoliu i akcie (aby neduplikoval 100% BTC)
if stock_positions:
    render_html(
        f"""
        <div class="card" style="padding:0.72rem 0.95rem;">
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

# Karta pozice — Bitcoin (bez štítku PEVNÉ, 2 přehledné neuseknuté řádky)
render_html(
    f"""
    <div class="pos-card">
        <div class="asset-row">
            <div class="asset-left">
                <div class="asset-icon ico-btc">₿</div>
                <div style="min-width:0;">
                    <div class="asset-name">Bitcoin</div>
                    <div class="asset-sub-line">{FIXED_BTC:.4f} BTC • AVG {_html_safe_text(fmt_usd(btc_avg_usd, 0))}</div>
                    <div class="asset-sub-inv">Investováno: {fmt_czk(FIXED_BTC_INVESTED_CZK)}</div>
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

# Karty pozic — nakoupené akcie ve zcela stejném formátu karet hned pod BTC
if stock_positions:
    cards_html = []
    for s in sorted(stock_positions, key=lambda x: x["value_czk"], reverse=True):
        has_avg = bool(s.get("has_avg", True) and s["avg_usd"] > 0)
        s_cls = cls_sign(s["pnl_czk"]) if has_avg else "neu"
        stripped = s["ticker"].lstrip("x") or s["ticker"]
        short_badge = html_escape(stripped[:4].upper())
        ticker_safe = html_escape(s["ticker"])
        share = (s["value_czk"] / total_value_czk * 100.0) if total_value_czk > 0 else 0.0
        demo_tag = '<span class="tag-demo">DEMO</span>' if show_demo else ""
        avg_str = _html_safe_text(fmt_price_usd(s["avg_usd"])) if has_avg else "—"
        mkt_str = _html_safe_text(fmt_price_usd(s["price_usd"]))
        inv_line = (
            f"Investováno: {fmt_czk(s['invested_czk'])} • {share:.1f}%"
            if has_avg
            else f"Podíl: {share:.1f}%"
        )
        pnl_str = (
            f"{fmt_czk(s['pnl_czk'], signed=True)} ({s['pnl_pct']:+.1f}%)"
            if has_avg
            else "—"
        )
        cards_html.append(
            f"""
            <div class="pos-card">
                <div class="asset-row">
                    <div class="asset-left">
                        <div class="asset-icon ico-stk">{short_badge}</div>
                        <div style="min-width:0;">
                            <div class="asset-name">{ticker_safe} {demo_tag}</div>
                            <div class="asset-sub-line">{fmt_qty(s['qty'])} ks • AVG {avg_str} • Trh {mkt_str}</div>
                            <div class="asset-sub-inv">{inv_line}</div>
                        </div>
                    </div>
                    <div class="asset-right">
                        <div class="asset-val">{fmt_czk(s['value_czk'])}</div>
                        <div class="asset-pnl {s_cls}">{pnl_str}</div>
                    </div>
                </div>
            </div>
            """
        )
    render_html("".join(cards_html))
elif api_connected:
    render_html(
        """
        <div class="portfolio-info-card">
            <b>Obchodní účet připojen</b> — nakoupené akcie se zde automaticky zobrazí hned pod Bitcoinem.
        </div>
        """
    )
else:
    render_html(
        """
        <div class="portfolio-info-card">
            <b>Obchodní účet zatím nepřipojen</b> — po zadání Read-only API klíčů se zde nakoupené akcie automaticky zobrazí.
        </div>
        """
    )

# ==============================================================================
# 5.5 FUNDAMENTÁLNÍ ANALÝZA (YFINANCE TVRDÁ DATA + PEAD + ŽIVÉ RSS + GEMINI)
# ==============================================================================
gemini_api_key = get_gemini_api_key()
ai_meta = f"{len(WATCHLIST)} firem • YF + RSS" if gemini_api_key else "Čeká na klíč"

render_html(
    f"""
    <div class="sec-head">
        <div class="sec-title">Fundamentální analýza</div>
        <div class="sec-meta">{ai_meta}</div>
    </div>
    """
)

if not gemini_api_key:
    render_html(
        """
        <div class="empty-box">
            <b>Fundamentální AI Agent čeká na API klíč</b><br/>
            Pro aktivaci přidej <code>GEMINI_API_KEY</code> do <code>.streamlit/secrets.toml</code>
            (nebo do Secrets v nastavení aplikace). Aplikace funguje dál bez omezení.
        </div>
        """
    )
else:
    tab_radar, tab_detail = st.tabs(
        [f"📡 Rychlý radar ({len(WATCHLIST)})", "🔎 Detailní fundament"]
    )

    with tab_radar:
        render_html(
            """
            <div class="ai-hint">
                Kalendář Earnings (upozornění do 14 dní), srovnávací tabulka tvrdých metrik (yfinance)
                a živý RSS radar se semafory pro všech 19 firem. Bez technické analýzy a bez rad kup/prodej.
            </div>
            """
        )
        if st.button(
            f"📡 Spustit rychlý radar ({len(WATCHLIST)} firem)",
            key="btn_run_quick_radar",
            use_container_width=True,
        ):
            with st.spinner("Načítám tvrdá data (yfinance), živé RSS zprávy a sestavuji radar pro 19 firem…"):
                try:
                    hard_metrics = cached_watchlist_hard_metrics()
                    st.session_state["ai_watchlist_metrics"] = hard_metrics
                    st.session_state["ai_quick_radar"] = run_quick_radar(
                        gemini_api_key,
                        metrics_map=hard_metrics,
                    )
                    st.session_state.pop("ai_quick_radar_err", None)
                except Exception as exc:
                    st.session_state["ai_quick_radar_err"] = sanitize_err(str(exc))

        if st.session_state.get("ai_quick_radar_err"):
            st.error(st.session_state["ai_quick_radar_err"])

        saved_radar = st.session_state.get("ai_quick_radar")
        saved_metrics_map = (
            (saved_radar or {}).get("metrics_map")
            or st.session_state.get("ai_watchlist_metrics")
        )
        if saved_metrics_map:
            render_upcoming_earnings_banner(saved_metrics_map)
            render_watchlist_metrics_table(saved_metrics_map)

        if saved_radar:
            render_html('<div class="ai-subhead">Živý RSS radar se semafory (Gemini)</div>')
            render_ai_result(saved_radar)
        elif not st.session_state.get("ai_quick_radar_err"):
            render_html(
                """
                <div class="empty-box">
                    Data z yfinance ani AI radar se nespouští při otevření stránky.<br/>
                    Klikni na tlačítko výše pro tvrdé metriky, kalendář earnings a přehled všech 19 firem.
                </div>
                """
            )

    with tab_detail:
        render_html(
            """
            <div class="ai-hint">
                Tvrdé metriky (yfinance), historie posledních 6 Earnings vs. reálná reakce ceny (PEAD + průměrný skok v Den +1)
                a hloubkový RSS rozbor jedné vybrané akcie (u SPCX a ANT včetně lockup expirací a ředění).
            </div>
            """
        )
        held_for_ai = [s["ticker"] for s in live_stocks] if api_connected else []
        selectable_options = build_selectable_tickers(held_for_ai)
        option_labels = {t: lbl for t, lbl in selectable_options}
        option_tickers = [t for t, _ in selectable_options]

        selected_ticker = st.selectbox(
            "Vyber akcii k detailnímu rozboru",
            options=option_tickers,
            format_func=lambda t: option_labels.get(t, t),
            key="ai_detail_ticker_select",
            label_visibility="collapsed",
        )

        if st.button(
            "🔎 Spustit detailní rozbor",
            key="btn_run_detail_fund",
            use_container_width=True,
        ):
            with st.spinner(f"Načítám tvrdá data, historii 6 Earnings (PEAD), kvartální výkazy a živé zprávy pro {selected_ticker}…"):
                try:
                    t_metrics = cached_ticker_hard_metrics(selected_ticker)
                    t_pead = cached_ticker_pead(selected_ticker)
                    t_quarterly = cached_ticker_quarterly(selected_ticker)
                    detail_res = run_detailed_fundamental(
                        gemini_api_key,
                        selected_ticker,
                        metrics=t_metrics,
                        pead=t_pead,
                        quarterly=t_quarterly,
                    )
                    cache_map = st.session_state.setdefault("ai_detail_results", {})
                    cache_map[selected_ticker] = detail_res
                    err_map = st.session_state.setdefault("ai_detail_errors", {})
                    err_map.pop(selected_ticker, None)
                except Exception as exc:
                    err_map = st.session_state.setdefault("ai_detail_errors", {})
                    err_map[selected_ticker] = sanitize_err(str(exc))

        detail_err = (st.session_state.get("ai_detail_errors") or {}).get(selected_ticker)
        if detail_err:
            st.error(detail_err)

        saved_detail = (st.session_state.get("ai_detail_results") or {}).get(selected_ticker)
        if saved_detail:
            render_detail_hard_metrics_and_pead(
                selected_ticker,
                saved_detail.get("metrics"),
                saved_detail.get("pead"),
                saved_detail.get("quarterly"),
            )
            render_html('<div class="ai-subhead">Detailní fundamentální rozbor (Gemini)</div>')
            render_ai_result(saved_detail)
        elif not detail_err:
            render_html(
                f"""
                <div class="empty-box">
                    Vybraná akcie: <b>{html_escape(option_labels.get(selected_ticker, selected_ticker))}</b><br/>
                    Klikni na <b>Spustit detailní rozbor</b> pro tvrdé metriky, 6× PEAD historii a živou analýzu.
                </div>
                """
            )

# ==============================================================================
# 6. TRADING PNL — UZAVŘENÉ POZICE (ODDĚLENĚ OD CELKOVÉHO PORTFOLIA)
# ==============================================================================
render_html(
    """
    <div class="sec-head">
        <div class="sec-title">Trading PnL • Uzavřené pozice</div>
        <div class="sec-meta">Od 1. 1. 2027 UTC</div>
    </div>
    """
)

if api_connected and trading_pnl_data is not None:
    tpnl_usd = trading_pnl_data["total_usd"]
    tpnl_czk = tpnl_usd * usd_czk
    tpnl_cls = cls_sign(tpnl_usd)
    tpnl_pill = pill_sign(tpnl_usd)
    closed_cnt = trading_pnl_data["closed_count"]
    offset_usd = trading_pnl_data["offset_usd"]
    offset_part = (
        f" • Offset {fmt_usd(offset_usd, 2, signed=True)}"
        if abs(offset_usd) > 1e-9
        else ""
    )

    render_html(
        f"""
        <div class="card">
            <div class="tpnl-top">
                <div>
                    <div class="kpi-lbl" style="margin-bottom:0.2rem;">Čisté realizované PnL</div>
                    <div class="tpnl-main {tpnl_cls}">{fmt_czk(tpnl_czk, signed=True)}</div>
                </div>
                <div class="{tpnl_pill}">{fmt_usd(tpnl_usd, 2, signed=True)}</div>
            </div>
            <div class="tpnl-foot">
                <span>{plural_cs(closed_cnt, 'uzavřená pozice', 'uzavřené pozice', 'uzavřených pozic')}{offset_part}</span>
                <span>Mimo Celkové PnL</span>
            </div>
        </div>
        """
    )
elif trading_pnl_error:
    render_html(
        f"""
        <div class="empty-box">
            <b>Nepodařilo se načíst historii uzavřených pozic</b><br/>
            {html_escape(trading_pnl_error)}
        </div>
        """
    )
else:
    render_html(
        """
        <div class="empty-box">
            <b>Trading PnL čeká na API připojení</b><br/>
            Po připojení se zde zobrazí čisté realizované PnL uzavřených pozic od 1. 1. 2027 UTC v Kč i USD.
        </div>
        """
    )
