import json
import os
from datetime import datetime, date, timezone
import numpy as np
import pandas as pd
import requests
import streamlit as st

# ==============================================================================
# KONFIGURACE APLIKACE (MOBILE-FIRST | OKX ORDERFLOW + BTC PORTFOLIO)
# ==============================================================================
APP_TITLE = "BTC Orderflow & Portfolio"
OKX_BASES = ["https://www.okx.com", "https://aws.okx.com"]
PORTFOLIO_FILE = "btc_portfolio.json"

DEFAULT_PORTFOLIO = {
    "entries": [
        {
            "id": 1,
            "date": "2026-12-07",
            "btc": 0.07331,
            "invested_czk": 100000.0,
            "note": "Základní stav",
        }
    ]
}

st.set_page_config(
    page_title=APP_TITLE,
    page_icon="₿",
    layout="centered",
    initial_sidebar_state="collapsed",
)


def render_html(html: str) -> None:
    """Odstraní odsazení a prázdné řádky, aby Streamlit nikdy nevykreslil HTML jako kód."""
    clean = "\n".join(line.strip() for line in html.splitlines() if line.strip())
    st.markdown(clean, unsafe_allow_html=True)


# Kompaktní mobilní stylování
render_html(
    """
    <style>
    .block-container {
        padding-top: 0.9rem;
        padding-bottom: 2.2rem;
        padding-left: 0.85rem;
        padding-right: 0.85rem;
        max-width: 680px;
    }
    .sec-title {
        font-size: 0.82rem;
        font-weight: 700;
        letter-spacing: 0.06em;
        text-transform: uppercase;
        color: #94a3b8;
        margin: 1.1rem 0 0.45rem 0;
    }
    .card {
        background: #141923;
        border: 1px solid #242c3d;
        border-radius: 12px;
        padding: 0.85rem 1rem;
        margin-bottom: 0.65rem;
    }
    .price-main {
        font-size: 2rem;
        font-weight: 800;
        line-height: 1.1;
        color: #f8fafc;
    }
    .pos { color: #22c55e; font-weight: 700; }
    .neg { color: #ef4444; font-weight: 700; }
    .neu { color: #cbd5e1; font-weight: 600; }
    .muted { color: #94a3b8; font-size: 0.82rem; }
    .grid-2 {
        display: grid;
        grid-template-columns: 1fr 1fr;
        gap: 0.55rem;
        margin-bottom: 0.55rem;
    }
    .kpi {
        background: #141923;
        border: 1px solid #242c3d;
        border-radius: 10px;
        padding: 0.7rem 0.85rem;
    }
    .kpi-lbl {
        font-size: 0.75rem;
        color: #94a3b8;
        margin-bottom: 0.2rem;
    }
    .kpi-val {
        font-size: 1.15rem;
        font-weight: 700;
        color: #f8fafc;
        line-height: 1.2;
    }
    .kpi-sub {
        font-size: 0.78rem;
        margin-top: 0.18rem;
    }
    .of-table {
        width: 100%;
        border-collapse: collapse;
        font-size: 0.84rem;
    }
    .of-table th {
        text-align: right;
        color: #94a3b8;
        font-weight: 600;
        font-size: 0.74rem;
        padding: 0.35rem 0.25rem;
        border-bottom: 1px solid #242c3d;
    }
    .of-table th:first-child, .of-table td:first-child {
        text-align: left;
    }
    .of-table td {
        text-align: right;
        padding: 0.48rem 0.25rem;
        border-bottom: 1px solid #1c2331;
        white-space: nowrap;
    }
    .of-table tr:last-child td {
        border-bottom: none;
    }
    </style>
    """
)


# ==============================================================================
# OKX API VRSTVA (VEŘEJNÁ DATA — BEZ NUTNOSTI API KLÍČŮ)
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
def fetch_live_overview() -> dict:
    spot_t = okx_get("/api/v5/market/ticker", {"instId": "BTC-USDT"})
    perp_t = okx_get("/api/v5/market/ticker", {"instId": "BTC-USDT-SWAP"})
    oi_now = okx_get("/api/v5/public/open-interest", {"instType": "SWAP", "instId": "BTC-USDT-SWAP"})

    s = spot_t[0] if spot_t else {}
    p = perp_t[0] if perp_t else {}
    o = oi_now[0] if oi_now else {}

    spot_last = float(s.get("last", 0) or 0)
    spot_open24 = float(s.get("open24h", spot_last) or spot_last)
    chg_24h_usd = spot_last - spot_open24
    chg_24h_pct = (chg_24h_usd / spot_open24 * 100.0) if spot_open24 > 0 else 0.0

    perp_last = float(p.get("last", spot_last) or spot_last)
    oi_btc = float(o.get("oiCcy", 0) or 0)

    return {
        "spot_price": spot_last,
        "perp_price": perp_last,
        "chg_24h_usd": chg_24h_usd,
        "chg_24h_pct": chg_24h_pct,
        "high_24h": float(s.get("high24h", 0) or 0),
        "low_24h": float(s.get("low24h", 0) or 0),
        "oi_btc": oi_btc,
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
    return 23.50


def _paginate_candles(inst_id: str, bar: str, target_rows: int) -> pd.DataFrame:
    rows = []
    after = None
    for _ in range(3):
        params = {"instId": inst_id, "bar": bar, "limit": "100"}
        if after:
            params["after"] = str(after)
        chunk = okx_get("/api/v5/market/candles", params)
        if not chunk:
            break
        rows.extend(chunk)
        after = chunk[-1][0]
        if len(rows) >= target_rows or len(chunk) < 100:
            break

    if not rows:
        return pd.DataFrame()

    df = pd.DataFrame(rows).iloc[:, :6]
    df.columns = ["ts", "open", "high", "low", "close", "vol"]
    df["ts"] = df["ts"].astype(np.int64)
    for c in ["open", "high", "low", "close", "vol"]:
        df[c] = df[c].astype(float)
    df = df.drop_duplicates("ts").sort_values("ts").tail(target_rows).reset_index(drop=True)
    df["dt"] = pd.to_datetime(df["ts"], unit="ms", utc=True)
    return df


def _paginate_taker_volume(inst_type: str, period: str, target_rows: int) -> pd.DataFrame:
    """
    OKX /api/v5/rubik/stat/taker-volume vrací [ts, sellVol, buyVol].
    CONTRACTS vrací objem v USD, SPOT vrací objem přímo v BTC.
    """
    rows = []
    end = None
    for _ in range(3):
        params = {"ccy": "BTC", "instType": inst_type, "period": period}
        if end:
            params["end"] = str(end)
        chunk = okx_get("/api/v5/rubik/stat/taker-volume", params)
        if not chunk:
            break
        rows.extend(chunk)
        oldest_ts = int(chunk[-1][0])
        if end is not None and oldest_ts >= int(end):
            break
        end = oldest_ts - 1
        if len(rows) >= target_rows or len(chunk) < 50:
            break

    if not rows:
        return pd.DataFrame(columns=["key_dt", "delta_raw"])

    df = pd.DataFrame(rows).iloc[:, :3]
    df.columns = ["ts", "sell_vol", "buy_vol"]
    df["ts"] = df["ts"].astype(np.int64)
    df["delta_raw"] = df["buy_vol"].astype(float) - df["sell_vol"].astype(float)
    df = df.drop_duplicates("ts").sort_values("ts").reset_index(drop=True)
    dt_utc = pd.to_datetime(df["ts"], unit="ms", utc=True)

    if period == "1D":
        df["key_dt"] = (dt_utc + pd.Timedelta(hours=8)).dt.floor("D")
    else:
        df["key_dt"] = dt_utc.dt.floor("h")

    return df.groupby("key_dt", as_index=False)["delta_raw"].sum()


def _paginate_oi_history(period: str, target_rows: int) -> pd.DataFrame:
    """OKX /api/v5/rubik/stat/contracts/open-interest-history vrací [ts, oi, oiCcy, oiUsd]."""
    rows = []
    end = None
    for _ in range(3):
        params = {"instId": "BTC-USDT-SWAP", "period": period, "limit": "100"}
        if end:
            params["end"] = str(end)
        chunk = okx_get("/api/v5/rubik/stat/contracts/open-interest-history", params)
        if not chunk:
            break
        rows.extend(chunk)
        oldest_ts = int(chunk[-1][0])
        if end is not None and oldest_ts >= int(end):
            break
        end = oldest_ts - 1
        if len(rows) >= target_rows or len(chunk) < 100:
            break

    if not rows:
        return pd.DataFrame(columns=["key_dt", "oi_btc"])

    df = pd.DataFrame(rows).iloc[:, :4]
    df.columns = ["ts", "oi_ct", "oi_btc", "oi_usd"]
    df["ts"] = df["ts"].astype(np.int64)
    df["oi_btc"] = df["oi_btc"].astype(float)
    df = df.drop_duplicates("ts").sort_values("ts").reset_index(drop=True)
    dt_utc = pd.to_datetime(df["ts"], unit="ms", utc=True)
    df["key_dt"] = dt_utc.dt.floor("D") if "1D" in period else dt_utc.dt.floor("h")
    return df.drop_duplicates("key_dt", keep="last")[["key_dt", "oi_btc"]]


@st.cache_data(ttl=60)
def load_orderflow_datasets(live_oi_btc: float) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    # 1H data (48 hodin pro 1H, 24H a doplnění dnešního neuzavřeného dne)
    c_1h = _paginate_candles("BTC-USDT-SWAP", "1H", 48)
    c_1h["key_dt"] = c_1h["dt"].dt.floor("h")
    p_1h = _paginate_taker_volume("CONTRACTS", "1H", 72).rename(columns={"delta_raw": "perp_delta_usd"})
    s_1h = _paginate_taker_volume("SPOT", "1H", 72).rename(columns={"delta_raw": "spot_btc"})
    o_1h = _paginate_oi_history("1H", 72)

    df_1h = (
        c_1h.merge(p_1h, on="key_dt", how="left")
        .merge(s_1h, on="key_dt", how="left")
        .merge(o_1h, on="key_dt", how="left")
    )
    df_1h["perp_delta_usd"] = df_1h["perp_delta_usd"].fillna(0.0)
    df_1h["spot_btc"] = df_1h["spot_btc"].fillna(0.0)
    if live_oi_btc > 0 and not df_1h.empty:
        df_1h.loc[df_1h.index[-1], "oi_btc"] = live_oi_btc
    df_1h["oi_btc"] = df_1h["oi_btc"].ffill().bfill()
    # CONTRACTS je v USD -> přepočet na BTC; SPOT už je od OKX přímo v BTC
    df_1h["perp_btc"] = np.where(df_1h["close"] > 0, df_1h["perp_delta_usd"] / df_1h["close"], 0.0)
    df_1h["oi_chg_btc"] = df_1h["oi_btc"].diff().fillna(0.0)
    df_1h["chg_pct"] = (df_1h["close"] - df_1h["open"]) / df_1h["open"] * 100.0
    df_1h["dt_local"] = df_1h["key_dt"].dt.tz_convert("Europe/Prague")

    # 1D data (90 dní pro 1D, 7D, 30D a týdenní 1W agregaci)
    c_1d = _paginate_candles("BTC-USDT-SWAP", "1Dutc", 90)
    c_1d["key_dt"] = c_1d["dt"].dt.floor("D")
    p_1d = _paginate_taker_volume("CONTRACTS", "1D", 100).rename(columns={"delta_raw": "perp_delta_usd"})
    s_1d = _paginate_taker_volume("SPOT", "1D", 100).rename(columns={"delta_raw": "spot_btc"})
    o_1d = _paginate_oi_history("1Dutc", 100)

    df_1d = (
        c_1d.merge(p_1d, on="key_dt", how="left")
        .merge(s_1d, on="key_dt", how="left")
        .merge(o_1d, on="key_dt", how="left")
    )

    # Doplnění dnešního živého dne z 1H dat, pokud ještě není v 1D rubik statistikách
    if not df_1d.empty and not df_1h.empty:
        today_utc = df_1d["key_dt"].iloc[-1]
        today_1h = df_1h[df_1h["key_dt"] >= today_utc]
        if pd.isna(df_1d["perp_delta_usd"].iloc[-1]) and not today_1h.empty:
            df_1d.loc[df_1d.index[-1], "perp_delta_usd"] = today_1h["perp_delta_usd"].sum()
        if pd.isna(df_1d["spot_btc"].iloc[-1]) and not today_1h.empty:
            df_1d.loc[df_1d.index[-1], "spot_btc"] = today_1h["spot_btc"].sum()
        if live_oi_btc > 0:
            df_1d.loc[df_1d.index[-1], "oi_btc"] = live_oi_btc

    df_1d["perp_delta_usd"] = df_1d["perp_delta_usd"].fillna(0.0)
    df_1d["spot_btc"] = df_1d["spot_btc"].fillna(0.0)
    df_1d["oi_btc"] = df_1d["oi_btc"].ffill().bfill()
    df_1d["perp_btc"] = np.where(df_1d["close"] > 0, df_1d["perp_delta_usd"] / df_1d["close"], 0.0)
    df_1d["oi_chg_btc"] = df_1d["oi_btc"].diff().fillna(0.0)
    df_1d["chg_pct"] = (df_1d["close"] - df_1d["open"]) / df_1d["open"] * 100.0
    df_1d["dt_local"] = df_1d["key_dt"].dt.tz_convert("Europe/Prague")

    # 1W data (pondělní krypto týdny)
    w_tmp = df_1d.copy()
    w_tmp["week_start"] = w_tmp["key_dt"] - pd.to_timedelta(w_tmp["key_dt"].dt.weekday, unit="D")
    df_1w = (
        w_tmp.groupby("week_start", as_index=False)
        .agg(
            open=("open", "first"),
            high=("high", "max"),
            low=("low", "min"),
            close=("close", "last"),
            perp_btc=("perp_btc", "sum"),
            spot_btc=("spot_btc", "sum"),
            oi_btc=("oi_btc", "last"),
        )
        .rename(columns={"week_start": "key_dt"})
    )
    df_1w["oi_chg_btc"] = df_1w["oi_btc"].diff().fillna(0.0)
    df_1w["chg_pct"] = (df_1w["close"] - df_1w["open"]) / df_1w["open"] * 100.0
    df_1w["dt_local"] = df_1w["key_dt"].dt.tz_convert("Europe/Prague")

    return df_1h, df_1d, df_1w


def window_summary(df: pd.DataFrame, bars: int) -> dict:
    if df.empty:
        return {"px_pct": 0.0, "perp_btc": 0.0, "spot_btc": 0.0, "oi_chg": 0.0, "oi_pct": 0.0}
    sub = df.tail(bars)
    start_px = float(sub["open"].iloc[0])
    end_px = float(sub["close"].iloc[-1])
    px_pct = ((end_px - start_px) / start_px * 100.0) if start_px > 0 else 0.0

    idx_before = max(0, len(df) - bars - 1)
    oi_start = float(df["oi_btc"].iloc[idx_before])
    oi_end = float(sub["oi_btc"].iloc[-1])
    oi_chg = oi_end - oi_start
    oi_pct = (oi_chg / oi_start * 100.0) if oi_start > 0 else 0.0

    return {
        "px_pct": px_pct,
        "perp_btc": float(sub["perp_btc"].sum()),
        "spot_btc": float(sub["spot_btc"].sum()),
        "oi_chg": oi_chg,
        "oi_pct": oi_pct,
    }


# ==============================================================================
# PORTFOLIO — VLASTNICTVÍ BTC, INVESTICE V CZK, HODNOTA & PNL V CZK, AVG V USD
# ==============================================================================
def load_portfolio() -> dict:
    if os.path.exists(PORTFOLIO_FILE):
        try:
            with open(PORTFOLIO_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and data.get("entries"):
                return data
        except Exception:
            pass
    try:
        raw = st.secrets.get("PORTFOLIO_JSON", "")
        if raw:
            data = json.loads(raw) if isinstance(raw, str) else dict(raw)
            if isinstance(data, dict) and data.get("entries"):
                return data
    except Exception:
        pass
    return json.loads(json.dumps(DEFAULT_PORTFOLIO))


def save_portfolio(data: dict) -> None:
    st.session_state["portfolio"] = data
    try:
        with open(PORTFOLIO_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def compute_portfolio(port: dict, btc_usd: float, usd_czk: float) -> dict:
    entries = port.get("entries", [])
    total_btc = sum(float(e.get("btc", 0) or 0) for e in entries)
    total_czk = sum(float(e.get("invested_czk", 0) or 0) for e in entries)

    btc_czk = btc_usd * usd_czk
    value_czk = total_btc * btc_czk
    pnl_czk = value_czk - total_czk
    pnl_pct = (pnl_czk / total_czk * 100.0) if total_czk > 0 else 0.0

    avg_czk = (total_czk / total_btc) if total_btc > 0 else 0.0
    avg_usd = (avg_czk / usd_czk) if usd_czk > 0 else 0.0

    return {
        "total_btc": total_btc,
        "total_czk": total_czk,
        "value_czk": value_czk,
        "pnl_czk": pnl_czk,
        "pnl_pct": pnl_pct,
        "avg_usd": avg_usd,
    }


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


def fmt_btc_signed(val: float, dec: int = 0) -> str:
    if dec == 0 and abs(val) < 0.5:
        return "0"
    sign = "+" if val > 0 else ""
    return f"{sign}{val:,.{dec}f}".replace(",", " ")


def cls_sign(val: float) -> str:
    return "pos" if val > 0 else ("neg" if val < 0 else "neu")


# ==============================================================================
# HLAVNÍ ROZHRANÍ (MOBILE-FIRST)
# ==============================================================================
if "portfolio" not in st.session_state:
    st.session_state["portfolio"] = load_portfolio()

top_l, top_r = st.columns([3, 1])
with top_l:
    st.markdown("### ₿ BTC Dashboard")
with top_r:
    if st.button("🔄 Obnovit", use_container_width=True):
        st.cache_data.clear()
        st.rerun()

try:
    live = fetch_live_overview()
    df_1h, df_1d, df_1w = load_orderflow_datasets(live["oi_btc"])
except Exception as e:
    st.error(f"Chyba načítání OKX dat: {e}")
    st.stop()

usd_czk = fetch_usd_czk_rate()
pf = compute_portfolio(st.session_state["portfolio"], live["spot_price"], usd_czk)

# --- 1. CENA BTC (USD) ---
chg_cls = cls_sign(live["chg_24h_pct"])
render_html(
    f"""
    <div class="card">
        <div class="muted">BTC / USDT (OKX Spot) • {live['updated_at']}</div>
        <div style="display:flex; justify-content:space-between; align-items:baseline; margin-top:4px;">
            <div class="price-main">{fmt_usd(live['spot_price'], 1)}</div>
            <div class="{chg_cls}" style="font-size:1.05rem;">
                {live['chg_24h_pct']:+.2f}% ({fmt_usd(live['chg_24h_usd'], 0, signed=True)})
            </div>
        </div>
        <div class="muted" style="margin-top:6px;">
            24H High: <b>{fmt_usd(live['high_24h'], 0)}</b> &nbsp;|&nbsp;
            24H Low: <b>{fmt_usd(live['low_24h'], 0)}</b> &nbsp;|&nbsp;
            Perp: <b>{fmt_usd(live['perp_price'], 1)}</b>
        </div>
    </div>
    """
)

# --- 2. OKX ORDERFLOW (PERP CVD, SPOT CVD, OI V BTC) ---
render_html(
    f"""
    <div class="sec-title">
        OKX Orderflow (BTC) &nbsp;•&nbsp; Aktuální OI: {live['oi_btc']:,.0f} BTC
    </div>
    """.replace(",", " ")
)

windows = [
    ("1H", window_summary(df_1h, 1)),
    ("24H (1D)", window_summary(df_1h, 24)),
    ("7D (1W)", window_summary(df_1d, 7)),
    ("30D", window_summary(df_1d, 30)),
]

rows_html = []
for lbl, w in windows:
    rows_html.append(
        f'<tr><td><b>{lbl}</b></td>'
        f'<td class="{cls_sign(w["px_pct"])}">{w["px_pct"]:+.2f}%</td>'
        f'<td class="{cls_sign(w["perp_btc"])}">{fmt_btc_signed(w["perp_btc"], 0)}</td>'
        f'<td class="{cls_sign(w["spot_btc"])}">{fmt_btc_signed(w["spot_btc"], 0)}</td>'
        f'<td class="{cls_sign(w["oi_chg"])}">{fmt_btc_signed(w["oi_chg"], 0)}</td></tr>'
    )

render_html(
    f"""
    <div class="card" style="padding:0.65rem 0.8rem;">
        <table class="of-table">
            <thead>
                <tr>
                    <th>Okno</th>
                    <th>Cena</th>
                    <th>Perp CVD</th>
                    <th>Spot CVD</th>
                    <th>OI Δ</th>
                </tr>
            </thead>
            <tbody>
                {"".join(rows_html)}
            </tbody>
        </table>
    </div>
    """
)

with st.expander("📅 Daily (1D) — posledních 14 dní"):
    d_tail = df_1d.tail(14).iloc[::-1]
    d_table = pd.DataFrame(
        {
            "Den": d_tail["dt_local"].dt.strftime("%d.%m."),
            "Close ($)": d_tail["close"].map(lambda v: f"{v:,.0f}".replace(",", " ")),
            "Cena": d_tail["chg_pct"].map(lambda v: f"{v:+.2f}%"),
            "Perp (BTC)": d_tail["perp_btc"].map(lambda v: fmt_btc_signed(v, 0)),
            "Spot (BTC)": d_tail["spot_btc"].map(lambda v: fmt_btc_signed(v, 0)),
            "OI Δ (BTC)": d_tail["oi_chg_btc"].map(lambda v: fmt_btc_signed(v, 0)),
        }
    )
    st.dataframe(d_table, use_container_width=True, hide_index=True)

with st.expander("🗺️ Weekly (1W) — posledních 10 týdnů"):
    w_tail = df_1w.tail(10).iloc[::-1]
    w_table = pd.DataFrame(
        {
            "Týden od": w_tail["dt_local"].dt.strftime("%d.%m."),
            "Close ($)": w_tail["close"].map(lambda v: f"{v:,.0f}".replace(",", " ")),
            "Cena": w_tail["chg_pct"].map(lambda v: f"{v:+.2f}%"),
            "Perp (BTC)": w_tail["perp_btc"].map(lambda v: fmt_btc_signed(v, 0)),
            "Spot (BTC)": w_tail["spot_btc"].map(lambda v: fmt_btc_signed(v, 0)),
            "OI Δ (BTC)": w_tail["oi_chg_btc"].map(lambda v: fmt_btc_signed(v, 0)),
        }
    )
    st.dataframe(w_table, use_container_width=True, hide_index=True)

with st.expander("⏱️ Exekuční (1H) — posledních 12 hodin"):
    h_tail = df_1h.tail(12).iloc[::-1]
    h_table = pd.DataFrame(
        {
            "Čas": h_tail["dt_local"].dt.strftime("%H:%M"),
            "Close ($)": h_tail["close"].map(lambda v: f"{v:,.0f}".replace(",", " ")),
            "Cena": h_tail["chg_pct"].map(lambda v: f"{v:+.2f}%"),
            "Perp (BTC)": h_tail["perp_btc"].map(lambda v: fmt_btc_signed(v, 0)),
            "Spot (BTC)": h_tail["spot_btc"].map(lambda v: fmt_btc_signed(v, 0)),
            "OI Δ (BTC)": h_tail["oi_chg_btc"].map(lambda v: fmt_btc_signed(v, 0)),
        }
    )
    st.dataframe(h_table, use_container_width=True, hide_index=True)

# --- 3. MOJE BTC PORTFOLIO ---
render_html(f'<div class="sec-title">Moje BTC Portfolio &nbsp;•&nbsp; USD/CZK: {usd_czk:.2f} Kč</div>')

pnl_cls = cls_sign(pf["pnl_czk"])
render_html(
    f"""
    <div class="grid-2">
        <div class="kpi">
            <div class="kpi-lbl">Hodnota portfolia</div>
            <div class="kpi-val">{fmt_czk(pf['value_czk'])}</div>
            <div class="kpi-sub muted">{pf['total_btc']:.5f} BTC</div>
        </div>
        <div class="kpi">
            <div class="kpi-lbl">Zisk / Ztráta (PnL)</div>
            <div class="kpi-val {pnl_cls}">{fmt_czk(pf['pnl_czk'], signed=True)}</div>
            <div class="kpi-sub {pnl_cls}">{pf['pnl_pct']:+.2f}%</div>
        </div>
        <div class="kpi">
            <div class="kpi-lbl">Celkem nainvestováno</div>
            <div class="kpi-val">{fmt_czk(pf['total_czk'])}</div>
            <div class="kpi-sub muted">Počet nákupů: {len(st.session_state['portfolio']['entries'])}</div>
        </div>
        <div class="kpi">
            <div class="kpi-lbl">Průměrná cena (AVG)</div>
            <div class="kpi-val">{fmt_usd(pf['avg_usd'], 0)}</div>
            <div class="kpi-sub muted">vs. trh {fmt_usd(live['spot_price'] - pf['avg_usd'], 0, signed=True)}</div>
        </div>
    </div>
    """
)

# Přidání dokupu z mobilu
with st.expander("➕ Přidat dokup BTC"):
    with st.form("add_buy_form", clear_on_submit=True):
        c1, c2 = st.columns(2)
        with c1:
            add_btc = st.number_input("Přikoupeno BTC", min_value=0.0, step=0.001, format="%.5f")
        with c2:
            add_czk = st.number_input("Částka (Kč)", min_value=0.0, step=1000.0, format="%.0f")
        c3, c4 = st.columns(2)
        with c3:
            add_date = st.date_input("Datum", value=date.today())
        with c4:
            add_note = st.text_input("Poznámka", placeholder="Dokup")

        if st.form_submit_button("💾 Uložit dokup", use_container_width=True):
            if add_btc <= 0 or add_czk <= 0:
                st.warning("Zadej kladné množství BTC i částku v Kč.")
            else:
                port = st.session_state["portfolio"]
                port["entries"].append(
                    {
                        "id": int(datetime.now(timezone.utc).timestamp() * 1000),
                        "date": add_date.isoformat(),
                        "btc": round(float(add_btc), 8),
                        "invested_czk": round(float(add_czk), 2),
                        "note": add_note.strip() or "Dokup",
                    }
                )
                save_portfolio(port)
                st.success(f"Přidáno +{add_btc:.5f} BTC za {fmt_czk(add_czk)}")
                st.rerun()

# Historie nákupů + smazání + 1 řádek pro Streamlit Secrets
with st.expander("📜 Historie nákupů & záloha (Secrets)"):
    port = st.session_state["portfolio"]
    entries = port.get("entries", [])
    hist_rows = []
    for i, e in enumerate(entries, start=1):
        b = float(e["btc"])
        czk = float(e["invested_czk"])
        avg_row_usd = ((czk / b) / usd_czk) if (b > 0 and usd_czk > 0) else 0.0
        hist_rows.append(
            {
                "#": i,
                "Datum": e.get("date", ""),
                "BTC": f"{b:.5f}",
                "Kč": fmt_czk(czk),
                "Cena (USD)": fmt_usd(avg_row_usd, 0),
                "Pozn.": e.get("note", ""),
            }
        )
    st.dataframe(pd.DataFrame(hist_rows), use_container_width=True, hide_index=True)

    if len(entries) > 1:
        opts = {
            f"#{i + 1} | {e['date']} | {e['btc']:.5f} BTC | {fmt_czk(e['invested_czk'])}": i
            for i, e in enumerate(entries)
        }
        del_choice = st.selectbox("Smazat záznam", list(opts.keys()))
        if st.button("🗑️ Smazat vybraný záznam", use_container_width=True):
            port["entries"].pop(opts[del_choice])
            save_portfolio(port)
            st.rerun()

    st.caption(
        "Po přidání dokupu zkopíruj tento 1 řádek do Streamlit Cloud → Settings → Secrets, "
        "aby dokup zůstal uložený i po restartu serveru:"
    )
    compact = json.dumps(port, ensure_ascii=False, separators=(",", ":"))
    st.code(f"PORTFOLIO_JSON = '{compact}'", language="toml")
