"""Měsíční audit portfolia do Telegramu (GitHub Actions — čistě OKX Read-Only API + yfinance).

K 1. dni v měsíci zpětně hodnotí uzavřený předchozí měsíc (např. 1. února = Leden 2027,
1. ledna = Prosinec 2026) a ukládá lehký referenční snímek do audit_history.json.

Běží zcela bez Gemini API. Odesílá jednu stručnou českou zprávu obsahující:
  1. CELKOVÁ BILANCE (Kč i USD, vloženo, celkové PnL + meziměsíční změna z audit_history.json)
  2. NOVÉ NÁKUPY A PŘÍRŮSTKY (změna počtu kusů oproti minulému snímku + OKX 31D historie)
  3. SLOŽENÍ PORTFOLIA (podle váhy: množství, hodnota Kč, váha %, PnL %, 30D změna z yfinance, u akcií od 52T High)
  4. AKUMULAČNÍ RADAR (Top 6 veřejných akcií z watchlistu s největším propadem od 52T High + Fwd P/E)
  5. KALENDÁŘ EARNINGS (pro nově začínající kalendářní měsíc)

Použití:
    python monthly_audit.py
    python monthly_audit.py --dry-run

Proměnné prostředí (nebo .streamlit/secrets.toml):
  - OKX_API_KEY
  - OKX_SECRET_KEY
  - OKX_PASSPHRASE
  - TELEGRAM_BOT_TOKEN
  - TELEGRAM_CHAT_ID
"""

from __future__ import annotations

import argparse
import base64
from datetime import date, datetime, timedelta, timezone
import hashlib
import hmac
from html import escape as html_escape
import json
import math
import os
from pathlib import Path
import re
import sys
import time
from typing import Any
from urllib.parse import urlencode
import pandas as pd
import requests

try:
    import tomllib
except ImportError:  # pragma: no cover
    tomllib = None  # type: ignore[assignment]

try:
    import yfinance as yf
except Exception:  # pragma: no cover
    yf = None  # type: ignore[assignment]

from fundamental_agent import (
    WATCHLIST,
    WATCHLIST_SPECS,
    fetch_ticker_hard_metrics,
    fetch_watchlist_hard_metrics,
    fmt_pct_cs,
    fmt_pe_cs,
    normalize_stock_ticker,
    split_telegram_messages,
)

# Konfigurace portfolia shodná s app.py
OKX_BASES: list[str] = [
    "https://eea.okx.com",
    "https://www.okx.com",
    "https://aws.okx.com",
]
FIXED_BTC = 0.0395
FIXED_BTC_INVESTED_CZK = 53000.0
IGNORED_CCYS = {"USDC", "USDT", "USDG", "EUR", "USD", "CZK", "DAI", "FDUSD"}
DUST_THRESHOLD_CZK = 20.0
TELEGRAM_SAFE_LIMIT = 3850
AUDIT_HISTORY_FILE = Path(__file__).resolve().parent / "audit_history.json"
MAX_HISTORY_SNAPSHOTS = 36

MONTH_NAMES_CS: dict[int, str] = {
    1: "Leden",
    2: "Únor",
    3: "Březen",
    4: "Duben",
    5: "Květen",
    6: "Červen",
    7: "Červenec",
    8: "Srpen",
    9: "Září",
    10: "Říjen",
    11: "Listopad",
    12: "Prosinec",
}


def _load_local_secrets() -> dict[str, Any]:
    if tomllib is None:
        return {}
    secrets_path = Path(__file__).resolve().parent / ".streamlit" / "secrets.toml"
    if not secrets_path.is_file():
        return {}
    try:
        with secrets_path.open("rb") as fh:
            data = tomllib.load(fh)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


_LOCAL_SECRETS = _load_local_secrets()


def get_config_str(key: str, default: str = "") -> str:
    env_val = str(os.environ.get(key, "") or "").strip()
    if env_val:
        return env_val
    sec_val = _LOCAL_SECRETS.get(key, default)
    return str(sec_val).strip() if sec_val is not None else default


def safe_float(val: Any, default: float = 0.0) -> float:
    if val is None or val == "":
        return default
    try:
        num = float(val)
        return num if math.isfinite(num) else default
    except (TypeError, ValueError):
        return default


def safe_opt_float(val: Any) -> float | None:
    if val is None or val == "" or isinstance(val, bool):
        return None
    try:
        if pd.isna(val):
            return None
    except Exception:
        pass
    try:
        num = float(val)
        return num if math.isfinite(num) else None
    except (TypeError, ValueError):
        return None


def _now_prague() -> datetime:
    try:
        from zoneinfo import ZoneInfo

        return datetime.now(ZoneInfo("Europe/Prague"))
    except Exception:
        return datetime.now(timezone.utc)


def _previous_month(now_local: datetime) -> tuple[int, int]:
    """Vrátí (rok, měsíc) uzavřeného předchozího kalendářního měsíce."""
    if now_local.month == 1:
        return now_local.year - 1, 12
    return now_local.year, now_local.month - 1


def _month_label_cs(year: int, month: int) -> str:
    return f"{MONTH_NAMES_CS.get(month, str(month))} {year}"


def _okx_bases() -> list[str]:
    custom = get_config_str("OKX_BASE_URL")
    if custom:
        clean = custom.rstrip("/")
        return [clean] + [b for b in OKX_BASES if b != clean]
    return list(OKX_BASES)


def _get_okx_creds() -> tuple[str, str, str] | None:
    api_key = get_config_str("OKX_API_KEY")
    secret_key = get_config_str("OKX_SECRET_KEY")
    passphrase = get_config_str("OKX_PASSPHRASE")
    if api_key and secret_key and passphrase:
        return api_key, secret_key, passphrase
    return None


def _okx_public_get(path: str, params: dict[str, str] | None = None, timeout: int = 10) -> list[dict[str, Any]]:
    last_err = "Neznámá chyba"
    for base in _okx_bases():
        try:
            r = requests.get(f"{base}{path}", params=params or {}, timeout=timeout)
            r.raise_for_status()
            payload = r.json()
            if str(payload.get("code")) == "0":
                return payload.get("data", []) or []
            last_err = f"code {payload.get('code')}: {payload.get('msg', '')}"
        except Exception as exc:
            last_err = type(exc).__name__
    raise RuntimeError(f"Chyba OKX public GET {path} ({last_err})")


def _okx_private_get(
    path: str,
    creds: tuple[str, str, str],
    params: dict[str, str] | None = None,
    timeout: int = 12,
) -> list[dict[str, Any]]:
    api_key, secret_key, passphrase = creds
    query = urlencode(params) if params else ""
    request_path = f"{path}?{query}" if query else path

    last_err = "Neznámá chyba"
    for base in _okx_bases():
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
                    return payload.get("data", []) or []
                last_err = f"code {payload.get('code')}: {payload.get('msg', '')}"
            else:
                try:
                    payload = r.json()
                    last_err = f"HTTP {r.status_code} ({payload.get('code', '')}: {payload.get('msg', '')})"
                except Exception:
                    last_err = f"HTTP {r.status_code}"
        except Exception as exc:
            last_err = type(exc).__name__
    raise RuntimeError(f"Chyba OKX private GET {path} ({last_err})")


def fetch_usd_czk_rate() -> float:
    for url in (
        "https://open.er-api.com/v6/latest/USD",
        "https://api.frankfurter.app/latest?from=USD&to=CZK",
    ):
        try:
            r = requests.get(url, timeout=8)
            r.raise_for_status()
            rate = safe_float(r.json().get("rates", {}).get("CZK"), 0.0)
            if rate > 10.0:
                return round(rate, 2)
        except Exception:
            continue
    return 22.92


def fetch_btc_price_usd() -> float:
    for inst_id in ("BTC-USDT", "BTC-USDC"):
        try:
            rows = _okx_public_get("/api/v5/market/ticker", {"instId": inst_id}, timeout=8)
            if rows:
                px = safe_float(rows[0].get("last"), 0.0)
                if px > 0:
                    return px
        except Exception:
            continue

    m = fetch_ticker_hard_metrics("BTC-USD", cache_ttl=0)
    px_yf = safe_float(m.get("price"), 0.0)
    if px_yf > 0:
        return px_yf
    raise RuntimeError("Nepodařilo se načíst aktuální cenu BTC.")


def fetch_okx_stock_positions(usd_czk: float) -> tuple[list[dict[str, Any]], str | None]:
    """Načte držené akcie z OKX účtu (/api/v5/account/balance), shodně s app.py."""
    creds = _get_okx_creds()
    if creds is None:
        return [], "OKX API klíče nejsou nastaveny (zobrazen pouze BTC z Trezoru)."

    try:
        data = _okx_private_get("/api/v5/account/balance", creds, timeout=12)
    except Exception as exc:
        return [], f"Nepodařilo se načíst OKX účet ({exc})."

    if not data:
        return [], None

    details = data[0].get("details", []) or []
    out: list[dict[str, Any]] = []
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
                "norm_ticker": normalize_stock_ticker(ticker) or ticker.upper(),
                "qty": qty,
                "price_usd": price_usd,
                "value_czk": value_czk,
                "invested_czk": invested_czk,
                "pnl_czk": pnl_czk,
                "pnl_pct": pnl_pct,
                "has_avg": has_avg,
            }
        )

    out.sort(key=lambda x: x["value_czk"], reverse=True)
    return out, None


def fetch_okx_recent_buys_31d() -> dict[str, dict[str, Any]]:
    """Doplňkově načte nákupy za posledních 31 dní z OKX Read-Only API (Convert + Spot fills)."""
    creds = _get_okx_creds()
    if creds is None:
        return {}

    cutoff_ms = int((datetime.now(timezone.utc) - timedelta(days=31)).timestamp() * 1000)
    buys: dict[str, dict[str, Any]] = {}

    def _add_buy(raw_ccy: str, qty: float, spent: float, quote_ccy: str) -> None:
        if qty <= 0:
            return
        ccy_clean = str(raw_ccy or "").strip()
        if not ccy_clean or ccy_clean.upper() in IGNORED_CCYS:
            return
        norm = normalize_stock_ticker(ccy_clean) or ccy_clean.upper()
        slot = buys.setdefault(
            norm,
            {"label": ccy_clean, "qty": 0.0, "spent": 0.0, "quote_ccy": quote_ccy.upper(), "count": 0},
        )
        slot["qty"] += qty
        if spent > 0 and slot["quote_ccy"] == quote_ccy.upper():
            slot["spent"] += spent
        slot["count"] += 1

    # 1) Convert / Rychlý nákup historie (/api/v5/asset/convert/history)
    try:
        rows = _okx_private_get("/api/v5/asset/convert/history", creds, params={"limit": "100"}, timeout=10)
        for r in rows:
            ts_ms = int(safe_float(r.get("ts"), 0.0))
            if ts_ms < cutoff_ms:
                continue
            state = str(r.get("state", "") or "").lower()
            if state and state not in ("fullyfilled", "filled", "success", "2"):
                continue
            base_ccy = str(r.get("baseCcy", "") or "").strip()
            quote_ccy = str(r.get("quoteCcy", "") or "").strip()
            side = str(r.get("side", "") or "").lower()
            fill_base = safe_float(r.get("fillBaseSz"), 0.0)
            fill_quote = safe_float(r.get("fillQuoteSz"), 0.0)
            if side == "buy" and base_ccy.upper() not in IGNORED_CCYS:
                _add_buy(base_ccy, fill_base, fill_quote, quote_ccy)
            elif side == "sell" and quote_ccy.upper() not in IGNORED_CCYS:
                _add_buy(quote_ccy, fill_quote, fill_base, base_ccy)
    except Exception:
        pass

    # 2) Spot fills historie (/api/v5/trade/fills-history?instType=SPOT)
    try:
        rows = _okx_private_get(
            "/api/v5/trade/fills-history",
            creds,
            params={"instType": "SPOT", "limit": "100"},
            timeout=10,
        )
        for r in rows:
            ts_ms = int(safe_float(r.get("ts"), 0.0))
            if ts_ms < cutoff_ms:
                continue
            if str(r.get("side", "") or "").lower() != "buy":
                continue
            inst_id = str(r.get("instId", "") or "")
            if "-" not in inst_id:
                continue
            base_ccy, quote_ccy = inst_id.split("-", 1)
            fill_sz = safe_float(r.get("fillSz"), 0.0)
            fill_px = safe_float(r.get("fillPx"), 0.0)
            _add_buy(base_ccy, fill_sz, fill_sz * fill_px, quote_ccy)
    except Exception:
        pass

    return buys


def fetch_30d_price_change_pct(yf_symbol: str) -> float | None:
    """Stáhne 30denní změnu ceny (%) pro akcii nebo BTC-USD z yfinance."""
    if yf is None or not yf_symbol:
        return None
    try:
        t = yf.Ticker(yf_symbol)
        hist = t.history(period="2mo", interval="1d", auto_adjust=True)
        if not isinstance(hist, pd.DataFrame) or hist.empty or "Close" not in hist.columns:
            return None
        close_col = hist["Close"].iloc[:, 0] if isinstance(hist["Close"], pd.DataFrame) else hist["Close"]

        bars: list[tuple[date, float]] = []
        for idx_val, raw_c in close_col.items():
            c_num = safe_opt_float(raw_c)
            if c_num is None or c_num <= 0:
                continue
            try:
                d_val = idx_val.date() if hasattr(idx_val, "date") else pd.to_datetime(idx_val).date()
            except Exception:
                continue
            if bars and bars[-1][0] == d_val:
                bars[-1] = (d_val, c_num)
            else:
                bars.append((d_val, c_num))

        if len(bars) < 2:
            return None

        last_date, last_close = bars[-1]
        target_date = last_date - timedelta(days=30)

        # Najdi poslední obchodní den <= target_date (příp. nejstarší dostupný pro krátkou historii)
        ref_close: float | None = None
        for d_val, c_val in bars[:-1]:
            if d_val <= target_date:
                ref_close = c_val
            else:
                break
        if ref_close is None:
            ref_close = bars[0][1]

        if ref_close is None or ref_close <= 0:
            return None
        return ((last_close - ref_close) / ref_close) * 100.0
    except Exception:
        return None


def load_audit_history() -> dict[str, Any]:
    if not AUDIT_HISTORY_FILE.is_file():
        return {"snapshots": []}
    try:
        with AUDIT_HISTORY_FILE.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict) and isinstance(data.get("snapshots"), list):
            return data
    except Exception:
        pass
    return {"snapshots": []}


def find_previous_snapshot(
    history: dict[str, Any],
    current_eval_month: str,
) -> dict[str, Any] | None:
    """Najde poslední referenční snímek z jiného (předchozího) měsíce."""
    snaps = history.get("snapshots") or []
    for snap in reversed(snaps):
        if isinstance(snap, dict) and str(snap.get("evaluated_month", "") or "") != current_eval_month:
            return snap
    return None


def save_audit_snapshot(history: dict[str, Any], snapshot: dict[str, Any]) -> None:
    """Uloží aktuální měsíční snímek do audit_history.json (idempotentní při opakovaném běhu ve stejném měsíci)."""
    snaps = [s for s in (history.get("snapshots") or []) if isinstance(s, dict)]
    eval_m = str(snapshot.get("evaluated_month", "") or "")
    if snaps and str(snaps[-1].get("evaluated_month", "") or "") == eval_m:
        snaps[-1] = snapshot
    else:
        snaps.append(snapshot)
    snaps = snaps[-MAX_HISTORY_SNAPSHOTS:]
    payload = {"snapshots": snaps}
    with AUDIT_HISTORY_FILE.open("w", encoding="utf-8") as fh:
        fh.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def fmt_czk(val: float, signed: bool = False) -> str:
    if abs(val) < 0.5:
        val = 0.0
    sign = "+" if (signed and val > 0) else ""
    return f"{sign}{val:,.0f} Kč".replace(",", " ")


def fmt_usd(val: float, signed: bool = False) -> str:
    if abs(val) < 0.5:
        val = 0.0
    sign = "-" if val < 0 else ("+" if (signed and val > 0) else "")
    return f"{sign}${abs(val):,.0f}".replace(",", " ")


def fmt_qty_cs(val: float, is_btc: bool = False, signed: bool = False) -> str:
    sign = "+" if (signed and val > 0) else ("-" if val < 0 else "")
    a = abs(val)
    if is_btc:
        return f"{sign}{a:.4f}".replace(".", ",") + " BTC"
    dec = 4 if a < 0.01 else (3 if a < 10 else 2)
    return f"{sign}{a:.{dec}f}".replace(".", ",") + " ks"


def _resolve_stock_52w_pct(
    raw_ticker: str,
    metrics_map: dict[str, dict[str, Any]],
) -> float | None:
    norm = normalize_stock_ticker(raw_ticker)
    if not norm:
        return None
    lookup_keys = [norm]
    if norm == "GOOGL" and "GOOG" in metrics_map:
        lookup_keys.append("GOOG")
    for k in lookup_keys:
        if k in metrics_map:
            return safe_opt_float(metrics_map[k].get("pct_from_52w_high"))
    extra = fetch_ticker_hard_metrics(norm, cache_ttl=0)
    return safe_opt_float(extra.get("pct_from_52w_high"))


def build_current_snapshot(
    *,
    now_local: datetime,
    eval_month_key: str,
    btc_price_usd: float,
    usd_czk: float,
    stock_positions: list[dict[str, Any]],
) -> dict[str, Any]:
    btc_value_czk = FIXED_BTC * btc_price_usd * usd_czk
    stocks_value_czk = sum(s["value_czk"] for s in stock_positions)
    stocks_invested_czk = sum(s["invested_czk"] for s in stock_positions)
    total_value_czk = btc_value_czk + stocks_value_czk
    total_value_usd = (total_value_czk / usd_czk) if usd_czk > 0 else 0.0
    total_invested_czk = FIXED_BTC_INVESTED_CZK + stocks_invested_czk

    positions_map: dict[str, dict[str, Any]] = {
        "BTC": {
            "label": "Bitcoin (Trezor)",
            "qty": round(FIXED_BTC, 8),
            "price_usd": round(btc_price_usd, 2),
            "value_czk": round(btc_value_czk, 2),
        }
    }
    for s in stock_positions:
        key = str(s.get("norm_ticker") or normalize_stock_ticker(s["ticker"]) or s["ticker"].upper())
        positions_map[key] = {
            "label": s["ticker"],
            "qty": round(float(s["qty"]), 8),
            "price_usd": round(float(s.get("price_usd", 0.0)), 4),
            "value_czk": round(float(s["value_czk"]), 2),
        }

    return {
        "date": now_local.strftime("%Y-%m-%d"),
        "evaluated_month": eval_month_key,
        "saved_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "usd_czk": round(usd_czk, 4),
        "btc_price_usd": round(btc_price_usd, 2),
        "total_value_czk": round(total_value_czk, 2),
        "total_value_usd": round(total_value_usd, 2),
        "total_invested_czk": round(total_invested_czk, 2),
        "positions": positions_map,
    }


def _build_purchases_section(
    *,
    eval_month_label: str,
    current_positions_map: dict[str, dict[str, Any]],
    prev_snapshot: dict[str, Any] | None,
    okx_buys_31d: dict[str, dict[str, Any]],
) -> list[str]:
    lines = [f"<b>2. NOVÉ NÁKUPY A PŘÍRŮSTKY ({html_escape(eval_month_label, quote=False)})</b>"]

    delta_lines: list[str] = []
    if prev_snapshot and isinstance(prev_snapshot.get("positions"), dict):
        prev_pos = prev_snapshot["positions"]
        all_keys = sorted(set(current_positions_map.keys()) | set(prev_pos.keys()))
        for key in all_keys:
            cur_item = current_positions_map.get(key) or {}
            prev_item = prev_pos.get(key) or {}
            cur_qty = safe_float(cur_item.get("qty"), 0.0)
            prev_qty = safe_float(prev_item.get("qty"), 0.0)
            diff = cur_qty - prev_qty
            if abs(diff) <= 1e-6:
                continue
            is_btc = key == "BTC"
            lbl = html_escape(str(cur_item.get("label") or prev_item.get("label") or key), quote=False)
            if prev_qty <= 1e-8 and diff > 0:
                tag = "🆕 nová pozice"
            elif cur_qty <= 1e-8 and diff < 0:
                tag = "uzavřeno"
            else:
                tag = "přikup" if diff > 0 else "redukce"
            delta_lines.append(
                f"• <b>{lbl}</b>: <b>{fmt_qty_cs(diff, is_btc=is_btc, signed=True)}</b> ({tag})"
            )

    if delta_lines:
        lines.extend(delta_lines)
    elif okx_buys_31d:
        for norm_k, info in sorted(okx_buys_31d.items()):
            lbl = html_escape(str(info.get("label") or norm_k), quote=False)
            qty_s = fmt_qty_cs(safe_float(info.get("qty"), 0.0), is_btc=(norm_k == "BTC"), signed=True)
            spent = safe_float(info.get("spent"), 0.0)
            q_ccy = html_escape(str(info.get("quote_ccy", "") or ""), quote=False)
            spent_part = f" (~{spent:.1f} {q_ccy})" if (spent > 0 and q_ccy) else ""
            lines.append(f"• <b>{lbl}</b>: <b>{qty_s}</b>{spent_part} (OKX 31D)")
    elif prev_snapshot is not None:
        lines.append("• Bez nových nákupů či změn počtu kusů oproti minulému snímku.")
    else:
        lines.append("• Žádné nové nákupy v OKX 31D historii (srovnání kusů mezi snímky od příštího měsíce).")

    return lines


def build_monthly_audit_html(
    *,
    now_local: datetime,
    btc_price_usd: float,
    usd_czk: float,
    stock_positions: list[dict[str, Any]],
    okx_note: str | None,
    metrics_map: dict[str, dict[str, Any]],
    prev_snapshot: dict[str, Any] | None,
    current_snapshot: dict[str, Any],
    okx_buys_31d: dict[str, dict[str, Any]],
    chg_30d_map: dict[str, float | None],
) -> str:
    """Sestaví zpětný měsíční audit uplynulého měsíce do Telegramu."""
    prev_year, prev_month = _previous_month(now_local)
    eval_month_label = _month_label_cs(prev_year, prev_month)
    starting_month_label = _month_label_cs(now_local.year, now_local.month)
    ts_label = now_local.strftime("%d. %m. %Y %H:%M")

    # Výpočet BTC (Trezor) + celkové bilance
    btc_value_czk = FIXED_BTC * btc_price_usd * usd_czk
    btc_pnl_czk = btc_value_czk - FIXED_BTC_INVESTED_CZK
    btc_pnl_pct = (btc_pnl_czk / FIXED_BTC_INVESTED_CZK * 100.0) if FIXED_BTC_INVESTED_CZK > 0 else 0.0

    stocks_value_czk = sum(s["value_czk"] for s in stock_positions)
    stocks_invested_czk = sum(s["invested_czk"] for s in stock_positions)

    total_value_czk = btc_value_czk + stocks_value_czk
    total_value_usd = (total_value_czk / usd_czk) if usd_czk > 0 else 0.0
    total_invested_czk = FIXED_BTC_INVESTED_CZK + stocks_invested_czk
    total_pnl_czk = total_value_czk - total_invested_czk
    total_pnl_usd = (total_pnl_czk / usd_czk) if usd_czk > 0 else 0.0
    total_pnl_pct = (total_pnl_czk / total_invested_czk * 100.0) if total_invested_czk > 0 else 0.0
    pnl_icon = "🟢" if total_pnl_czk >= 0 else "🔴"

    # ------------------------------------------------------------------
    # 1. CELKOVÁ BILANCE + MEZIMĚSÍČNÍ VÝVOJ
    # ------------------------------------------------------------------
    sec1_lines = [
        "<b>1. CELKOVÁ BILANCE</b>",
        f"• Celková hodnota: <b>{fmt_czk(total_value_czk)}</b> ({fmt_usd(total_value_usd)})",
        f"• Vloženo: <b>{fmt_czk(total_invested_czk)}</b>",
        f"• Celkové PnL: {pnl_icon} <b>{fmt_czk(total_pnl_czk, signed=True)}</b> "
        f"({fmt_usd(total_pnl_usd, signed=True)} | <b>{fmt_pct_cs(total_pnl_pct, decimals=1, signed=True)}</b>)",
    ]

    if prev_snapshot is not None:
        prev_val_czk = safe_float(prev_snapshot.get("total_value_czk"), 0.0)
        prev_date = str(prev_snapshot.get("date", "") or "minulý snímek")
        if prev_val_czk > 0:
            mom_czk = total_value_czk - prev_val_czk
            mom_pct = (mom_czk / prev_val_czk) * 100.0
            mom_icon = "📈" if mom_czk >= 0 else "📉"
            sec1_lines.append(
                f"• Meziměsíčně (vs. {html_escape(prev_date, quote=False)}): {mom_icon} "
                f"<b>{fmt_czk(mom_czk, signed=True)}</b> (<b>{fmt_pct_cs(mom_pct, decimals=1, signed=True)}</b>)"
            )
    else:
        sec1_lines.append(
            "• Meziměsíčně: <i>První referenční snímek uložen — meziměsíční srovnání od příštího měsíce.</i>"
        )

    if okx_note:
        sec1_lines.append(f"<i>⚠️ {html_escape(okx_note, quote=False)}</i>")

    # ------------------------------------------------------------------
    # 2. NOVÉ NÁKUPY A PŘÍRŮSTKY
    # ------------------------------------------------------------------
    sec2_lines = _build_purchases_section(
        eval_month_label=eval_month_label,
        current_positions_map=current_snapshot["positions"],
        prev_snapshot=prev_snapshot,
        okx_buys_31d=okx_buys_31d,
    )

    # ------------------------------------------------------------------
    # 3. SLOŽENÍ PORTFOLIA (podle váhy + 30D vývoj z yfinance)
    # ------------------------------------------------------------------
    combined_positions: list[dict[str, Any]] = [
        {
            "label": "Bitcoin (Trezor)",
            "key": "BTC",
            "is_btc": True,
            "qty": FIXED_BTC,
            "value_czk": btc_value_czk,
            "pnl_pct": btc_pnl_pct,
            "has_avg": True,
            "from_52w": None,
            "chg_30d": chg_30d_map.get("BTC"),
        }
    ]
    for s in stock_positions:
        norm_k = str(s.get("norm_ticker") or normalize_stock_ticker(s["ticker"]) or s["ticker"].upper())
        from_52w = _resolve_stock_52w_pct(s["ticker"], metrics_map)
        combined_positions.append(
            {
                "label": s["ticker"],
                "key": norm_k,
                "is_btc": False,
                "qty": s["qty"],
                "value_czk": s["value_czk"],
                "pnl_pct": s["pnl_pct"],
                "has_avg": bool(s.get("has_avg", True)),
                "from_52w": from_52w,
                "chg_30d": chg_30d_map.get(norm_k),
            }
        )

    combined_positions.sort(key=lambda x: x["value_czk"], reverse=True)

    sec3_lines = ["<b>3. SLOŽENÍ PORTFOLIA (podle váhy)</b>"]
    for pos in combined_positions:
        weight_pct = (pos["value_czk"] / total_value_czk * 100.0) if total_value_czk > 0 else 0.0
        lbl = html_escape(str(pos["label"]), quote=False)
        qty_s = fmt_qty_cs(pos["qty"], is_btc=pos["is_btc"])
        val_s = fmt_czk(pos["value_czk"])
        w_s = fmt_pct_cs(weight_pct, decimals=1, signed=False)
        pnl_s = fmt_pct_cs(pos["pnl_pct"], decimals=1, signed=True) if pos["has_avg"] else "—"
        c30_s = fmt_pct_cs(pos["chg_30d"], decimals=1, signed=True)
        if pos["is_btc"]:
            sec3_lines.append(
                f"• <b>{lbl}</b>: {qty_s} | <b>{val_s}</b> ({w_s}) | PnL {pnl_s} | 30D: {c30_s}"
            )
        else:
            h52_s = fmt_pct_cs(pos["from_52w"], decimals=1, signed=True)
            sec3_lines.append(
                f"• <b>{lbl}</b>: {qty_s} | <b>{val_s}</b> ({w_s}) | PnL {pnl_s} | 30D: {c30_s} | od 52T High {h52_s}"
            )

    # ------------------------------------------------------------------
    # 4. AKUMULAČNÍ RADAR (Top 6 nejhlubších slev z watchlistu — všech 19 firem)
    # ------------------------------------------------------------------
    radar_candidates: list[dict[str, Any]] = []
    for ticker, name, _, _, ysym in WATCHLIST_SPECS:
        if ysym is None:
            continue
        m = metrics_map.get(ticker) or {}
        from_high = safe_opt_float(m.get("pct_from_52w_high"))
        if from_high is None:
            continue
        radar_candidates.append(
            {
                "ticker": ticker,
                "name": name,
                "from_high": from_high,
                "fwd_pe": safe_opt_float(m.get("forward_pe")),
            }
        )

    radar_candidates.sort(key=lambda x: x["from_high"])
    top6 = radar_candidates[:6]

    sec4_lines = ["<b>4. AKUMULAČNÍ RADAR (nejhlubší slevy z watchlistu)</b>"]
    if top6:
        for idx, item in enumerate(top6, start=1):
            t_s = html_escape(item["ticker"], quote=False)
            n_s = html_escape(item["name"], quote=False)
            dd_s = fmt_pct_cs(item["from_high"], decimals=1, signed=True)
            pe_s = fmt_pe_cs(item["fwd_pe"])
            sec4_lines.append(
                f"{idx}. <b>{t_s} ({n_s})</b>: <b>{dd_s}</b> od 52T High | Fwd P/E <b>{pe_s}</b>"
            )
    else:
        sec4_lines.append("• Data pro 52T High nebyla dočasně dostupná.")

    # ------------------------------------------------------------------
    # 5. KALENDÁŘ EARNINGS (nově začínající kalendářní měsíc)
    # ------------------------------------------------------------------
    cur_year = now_local.year
    cur_month = now_local.month
    month_earnings: list[tuple[date, str, str]] = []
    for ticker, name, _ in WATCHLIST:
        m = metrics_map.get(ticker) or {}
        ern_dt = m.get("next_earnings_date")
        if isinstance(ern_dt, date) and ern_dt.year == cur_year and ern_dt.month == cur_month:
            month_earnings.append((ern_dt, ticker, name))

    month_earnings.sort(key=lambda x: (x[0], x[1]))

    sec5_lines = [f"<b>5. KALENDÁŘ EARNINGS ({html_escape(starting_month_label, quote=False)})</b>"]
    if month_earnings:
        for ern_dt, ticker, name in month_earnings:
            d_s = f"{ern_dt.day}. {ern_dt.month}."
            t_s = html_escape(ticker, quote=False)
            n_s = html_escape(name, quote=False)
            sec5_lines.append(f"• <b>{d_s}</b> — <b>{t_s}</b> ({n_s})")
    else:
        sec5_lines.append(f"• Žádná ze sledovaných firem nemá v měsíci {html_escape(starting_month_label, quote=False)} plánované Earnings.")

    header = (
        f"<b>📋 MĚSÍČNÍ AUDIT — {html_escape(eval_month_label, quote=False)}</b>\n"
        f"<i>{html_escape(ts_label, quote=False)} • Kurz USD/CZK {usd_czk:.2f} • BTC {fmt_usd(btc_price_usd)}</i>"
    )
    return "\n\n".join(
        [
            header,
            "\n".join(sec1_lines),
            "\n".join(sec2_lines),
            "\n".join(sec3_lines),
            "\n".join(sec4_lines),
            "\n".join(sec5_lines),
        ]
    )


def _strip_html_tags(text: str) -> str:
    return re.sub(r"</?(?:b|i|u|s|code|pre|a(?:\s+[^>]*)?)>", "", text)


def send_telegram_message(bot_token: str, chat_id: str, html_text: str) -> None:
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    chunks = split_telegram_messages(html_text, max_len=TELEGRAM_SAFE_LIMIT)
    for idx, chunk in enumerate(chunks, start=1):
        body = f"<i>({idx}/{len(chunks)})</i>\n{chunk}" if len(chunks) > 1 else chunk
        payload = {
            "chat_id": chat_id,
            "text": body,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        try:
            resp = requests.post(url, json=payload, timeout=20)
        except requests.RequestException as exc:
            raise RuntimeError(f"Chyba připojení k Telegram API ({type(exc).__name__}).") from None

        if resp.status_code == 200 and resp.json().get("ok"):
            pass
        elif resp.status_code == 400:
            plain_payload = {
                "chat_id": chat_id,
                "text": _strip_html_tags(body),
                "disable_web_page_preview": True,
            }
            fb = requests.post(url, json=plain_payload, timeout=20)
            if fb.status_code != 200 or not fb.json().get("ok"):
                raise RuntimeError(f"Telegram API odmítlo zprávu (HTTP {fb.status_code}): {fb.text[:180]}")
        else:
            raise RuntimeError(f"Telegram API vrátilo HTTP {resp.status_code}: {resp.text[:180]}")

        if idx < len(chunks):
            time.sleep(0.5)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Měsíční audit portfolia (OKX Read-Only API + yfinance -> Telegram + audit_history.json)."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Vypíše výslednou zprávu jen do konzole (neodešle na Telegram a neuloží audit_history.json).",
    )
    args = parser.parse_args()

    tg_token = get_config_str("TELEGRAM_BOT_TOKEN")
    tg_chat = get_config_str("TELEGRAM_CHAT_ID")
    if not args.dry_run and (not tg_token or not tg_chat):
        print(
            "[CHYBA KONFIGURACE] Chybí TELEGRAM_BOT_TOKEN nebo TELEGRAM_CHAT_ID.",
            file=sys.stderr,
        )
        return 1

    now_local = _now_prague()
    prev_y, prev_m = _previous_month(now_local)
    eval_month_key = f"{prev_y:04d}-{prev_m:02d}"
    print(
        f"[INFO] Spouštím Měsíční audit za uzavřený měsíc {eval_month_key} "
        f"({now_local.strftime('%d. %m. %Y %H:%M')})..."
    )

    try:
        usd_czk = fetch_usd_czk_rate()
        btc_price_usd = fetch_btc_price_usd()
        stock_positions, okx_note = fetch_okx_stock_positions(usd_czk)
        okx_buys_31d = fetch_okx_recent_buys_31d()
        metrics_map = fetch_watchlist_hard_metrics()
    except Exception as exc:
        print(f"[CHYBA DAT] {exc}", file=sys.stderr)
        return 1

    # 30denní změna ceny z yfinance pro BTC + všechny držené akcie
    chg_30d_map: dict[str, float | None] = {"BTC": fetch_30d_price_change_pct("BTC-USD")}
    for s in stock_positions:
        norm_k = str(s.get("norm_ticker") or normalize_stock_ticker(s["ticker"]) or s["ticker"].upper())
        if norm_k not in chg_30d_map:
            chg_30d_map[norm_k] = fetch_30d_price_change_pct(norm_k)

    history = load_audit_history()
    prev_snapshot = find_previous_snapshot(history, eval_month_key)
    current_snapshot = build_current_snapshot(
        now_local=now_local,
        eval_month_key=eval_month_key,
        btc_price_usd=btc_price_usd,
        usd_czk=usd_czk,
        stock_positions=stock_positions,
    )

    print(
        f"[INFO] Načteno: USD/CZK={usd_czk:.2f}, BTC=${btc_price_usd:,.0f}, "
        f"držené akcie={len(stock_positions)}, OKX 31D nákupy={len(okx_buys_31d)}, "
        f"předchozí snímek={'ANO' if prev_snapshot else 'NE'}."
    )
    if okx_note:
        print(f"[VAROVÁNÍ OKX] {okx_note}", file=sys.stderr)

    audit_html = build_monthly_audit_html(
        now_local=now_local,
        btc_price_usd=btc_price_usd,
        usd_czk=usd_czk,
        stock_positions=stock_positions,
        okx_note=okx_note,
        metrics_map=metrics_map,
        prev_snapshot=prev_snapshot,
        current_snapshot=current_snapshot,
        okx_buys_31d=okx_buys_31d,
        chg_30d_map=chg_30d_map,
    )

    if args.dry_run:
        print("\n" + _strip_html_tags(audit_html))
        return 0

    try:
        send_telegram_message(tg_token, tg_chat, audit_html)
    except Exception as exc:
        print(f"[CHYBA TELEGRAM] {exc}", file=sys.stderr)
        return 1

    try:
        save_audit_snapshot(history, current_snapshot)
        print(f"[OK] Referenční snímek uložen do {AUDIT_HISTORY_FILE.name} ({eval_month_key}).")
    except Exception as exc:
        print(f"[VAROVÁNÍ HISTORIE] Nepodařilo se uložit audit_history.json: {exc}", file=sys.stderr)

    print("[OK] Měsíční audit portfolia úspěšně odeslán na Telegram.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
