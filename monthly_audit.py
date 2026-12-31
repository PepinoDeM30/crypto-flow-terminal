"""Měsíční audit portfolia do Telegramu (GitHub Actions — čistě OKX Read-Only API + yfinance).

Běží zcela bez Gemini API. Odesílá jednu stručnou českou zprávu se 4 sekcemi:
  1. CELKOVÁ BILANCE (Kč i USD, vloženo, celkové PnL — včetně BTC z Trezoru)
  2. SLOŽENÍ PORTFOLIA (podle váhy: množství, hodnota Kč, váha %, PnL %, u akcií od 52T High)
  3. AKUMULAČNÍ RADAR (Top 6 veřejných akcií z watchlistu s největším propadem od 52T High + Fwd P/E)
  4. KALENDÁŘ EARNINGS NA TENTO MĚSÍC (všechny firmy z watchlistu s reportem v aktuálním měsíci)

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
from datetime import date, datetime, timezone
import hashlib
import hmac
from html import escape as html_escape
import math
import os
from pathlib import Path
import re
import sys
import time
from typing import Any
from urllib.parse import urlencode
import requests

try:
    import tomllib
except ImportError:  # pragma: no cover
    tomllib = None  # type: ignore[assignment]

from fundamental_agent import (
    WATCHLIST,
    WATCHLIST_SPECS,
    fetch_ticker_hard_metrics,
    fetch_watchlist_hard_metrics,
    fmt_pct_cs,
    fmt_pe_cs,
    is_private_ticker,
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


def _okx_bases() -> list[str]:
    custom = get_config_str("OKX_BASE_URL")
    if custom:
        clean = custom.rstrip("/")
        return [clean] + [b for b in OKX_BASES if b != clean]
    return list(OKX_BASES)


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

    # Záložní zdroj přes yfinance (BTC-USD), kdyby OKX ticker dočasně selhal
    m = fetch_ticker_hard_metrics("BTC-USD", cache_ttl=0)
    px_yf = safe_float(m.get("price"), 0.0)
    if px_yf > 0:
        return px_yf
    raise RuntimeError("Nepodařilo se načíst aktuální cenu BTC.")


def fetch_okx_stock_positions(usd_czk: float) -> tuple[list[dict[str, Any]], str | None]:
    """Načte držené akcie z OKX účtu (/api/v5/account/balance), shodně s app.py."""
    api_key = get_config_str("OKX_API_KEY")
    secret_key = get_config_str("OKX_SECRET_KEY")
    passphrase = get_config_str("OKX_PASSPHRASE")
    if not (api_key and secret_key and passphrase):
        return [], "OKX API klíče nejsou nastaveny (zobrazen pouze BTC z Trezoru)."

    try:
        data = _okx_private_get("/api/v5/account/balance", (api_key, secret_key, passphrase), timeout=12)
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
                "qty": qty,
                "value_czk": value_czk,
                "invested_czk": invested_czk,
                "pnl_czk": pnl_czk,
                "pnl_pct": pnl_pct,
                "has_avg": has_avg,
            }
        )

    out.sort(key=lambda x: x["value_czk"], reverse=True)
    return out, None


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


def fmt_qty_cs(val: float, is_btc: bool = False) -> str:
    if is_btc:
        return f"{val:.4f}".replace(".", ",") + " BTC"
    dec = 4 if val < 0.01 else (3 if val < 10 else 2)
    return f"{val:.{dec}f}".replace(".", ",") + " ks"


def _resolve_stock_52w_pct(
    raw_ticker: str,
    metrics_map: dict[str, dict[str, Any]],
) -> float | None:
    norm = normalize_stock_ticker(raw_ticker)
    if not norm or is_private_ticker(norm):
        return None
    # GOOGL -> GOOG ve watchlistu
    lookup_keys = [norm]
    if norm == "GOOGL" and "GOOG" in metrics_map:
        lookup_keys.append("GOOG")
    for k in lookup_keys:
        if k in metrics_map:
            return safe_opt_float(metrics_map[k].get("pct_from_52w_high"))
    # Držená akcie mimo 19členný watchlist -> dotáhni přímo z yfinance
    extra = fetch_ticker_hard_metrics(norm, cache_ttl=0)
    return safe_opt_float(extra.get("pct_from_52w_high"))


def build_monthly_audit_html(
    *,
    now_local: datetime,
    btc_price_usd: float,
    usd_czk: float,
    stock_positions: list[dict[str, Any]],
    okx_note: str | None,
    metrics_map: dict[str, dict[str, Any]],
) -> str:
    """Sestaví stručnou českou Telegram HTML zprávu přesně se 4 sekcemi."""
    month_label = f"{MONTH_NAMES_CS.get(now_local.month, str(now_local.month))} {now_local.year}"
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
    # 1. CELKOVÁ BILANCE
    # ------------------------------------------------------------------
    sec1_lines = [
        "<b>1. CELKOVÁ BILANCE</b>",
        f"• Celková hodnota: <b>{fmt_czk(total_value_czk)}</b> ({fmt_usd(total_value_usd)})",
        f"• Vloženo: <b>{fmt_czk(total_invested_czk)}</b>",
        f"• Celkové PnL: {pnl_icon} <b>{fmt_czk(total_pnl_czk, signed=True)}</b> "
        f"({fmt_usd(total_pnl_usd, signed=True)} | <b>{fmt_pct_cs(total_pnl_pct, decimals=1, signed=True)}</b>)",
    ]
    if okx_note:
        sec1_lines.append(f"<i>⚠️ {html_escape(okx_note, quote=False)}</i>")

    # ------------------------------------------------------------------
    # 2. SLOŽENÍ PORTFOLIA (podle váhy)
    # ------------------------------------------------------------------
    combined_positions: list[dict[str, Any]] = [
        {
            "label": "Bitcoin (Trezor)",
            "is_btc": True,
            "qty": FIXED_BTC,
            "value_czk": btc_value_czk,
            "pnl_pct": btc_pnl_pct,
            "has_avg": True,
            "from_52w": None,
        }
    ]
    for s in stock_positions:
        from_52w = _resolve_stock_52w_pct(s["ticker"], metrics_map)
        combined_positions.append(
            {
                "label": s["ticker"],
                "is_btc": False,
                "qty": s["qty"],
                "value_czk": s["value_czk"],
                "pnl_pct": s["pnl_pct"],
                "has_avg": bool(s.get("has_avg", True)),
                "from_52w": from_52w,
            }
        )

    combined_positions.sort(key=lambda x: x["value_czk"], reverse=True)

    sec2_lines = ["<b>2. SLOŽENÍ PORTFOLIA (podle váhy)</b>"]
    for pos in combined_positions:
        weight_pct = (pos["value_czk"] / total_value_czk * 100.0) if total_value_czk > 0 else 0.0
        lbl = html_escape(str(pos["label"]), quote=False)
        qty_s = fmt_qty_cs(pos["qty"], is_btc=pos["is_btc"])
        val_s = fmt_czk(pos["value_czk"])
        w_s = fmt_pct_cs(weight_pct, decimals=1, signed=False)
        pnl_s = fmt_pct_cs(pos["pnl_pct"], decimals=1, signed=True) if pos["has_avg"] else "—"
        if pos["is_btc"]:
            sec2_lines.append(
                f"• <b>{lbl}</b>: {qty_s} | <b>{val_s}</b> ({w_s}) | PnL {pnl_s}"
            )
        else:
            h52_s = fmt_pct_cs(pos["from_52w"], decimals=1, signed=True)
            sec2_lines.append(
                f"• <b>{lbl}</b>: {qty_s} | <b>{val_s}</b> ({w_s}) | PnL {pnl_s} | od 52T High {h52_s}"
            )

    # ------------------------------------------------------------------
    # 3. AKUMULAČNÍ RADAR (Top 6 nejhlubších slev z watchlistu)
    # ------------------------------------------------------------------
    radar_candidates: list[dict[str, Any]] = []
    for ticker, name, _, _, ysym in WATCHLIST_SPECS:
        if ysym is None or is_private_ticker(ticker):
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

    sec3_lines = ["<b>3. AKUMULAČNÍ RADAR (nejhlubší slevy z watchlistu)</b>"]
    if top6:
        for idx, item in enumerate(top6, start=1):
            t_s = html_escape(item["ticker"], quote=False)
            n_s = html_escape(item["name"], quote=False)
            dd_s = fmt_pct_cs(item["from_high"], decimals=1, signed=True)
            pe_s = fmt_pe_cs(item["fwd_pe"])
            sec3_lines.append(
                f"{idx}. <b>{t_s} ({n_s})</b>: <b>{dd_s}</b> od 52T High | Fwd P/E <b>{pe_s}</b>"
            )
    else:
        sec3_lines.append("• Data pro 52T High nebyla dočasně dostupná.")

    # ------------------------------------------------------------------
    # 4. KALENDÁŘ EARNINGS NA TENTO MĚSÍC
    # ------------------------------------------------------------------
    cur_year = now_local.year
    cur_month = now_local.month
    month_earnings: list[tuple[date, str, str]] = []
    for ticker, name, _ in WATCHLIST:
        if is_private_ticker(ticker):
            continue
        m = metrics_map.get(ticker) or {}
        ern_dt = m.get("next_earnings_date")
        if isinstance(ern_dt, date) and ern_dt.year == cur_year and ern_dt.month == cur_month:
            month_earnings.append((ern_dt, ticker, name))

    month_earnings.sort(key=lambda x: (x[0], x[1]))

    sec4_lines = [f"<b>4. KALENDÁŘ EARNINGS NA TENTO MĚSÍC ({html_escape(month_label, quote=False)})</b>"]
    if month_earnings:
        for ern_dt, ticker, name in month_earnings:
            d_s = f"{ern_dt.day}. {ern_dt.month}."
            t_s = html_escape(ticker, quote=False)
            n_s = html_escape(name, quote=False)
            sec4_lines.append(f"• <b>{d_s}</b> — <b>{t_s}</b> ({n_s})")
    else:
        sec4_lines.append("• Žádná ze sledovaných firem nemá v tomto měsíci plánované Earnings.")

    header = (
        f"<b>📋 MĚSÍČNÍ AUDIT PORTFOLIA — {html_escape(month_label, quote=False)}</b>\n"
        f"<i>{html_escape(ts_label, quote=False)} • Kurz USD/CZK {usd_czk:.2f} • BTC {fmt_usd(btc_price_usd)}</i>"
    )
    return "\n\n".join(
        [
            header,
            "\n".join(sec1_lines),
            "\n".join(sec2_lines),
            "\n".join(sec3_lines),
            "\n".join(sec4_lines),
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
        description="Měsíční audit portfolia (OKX Read-Only API + yfinance -> Telegram)."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Vypíše výslednou zprávu jen do konzole a neodešle ji na Telegram.",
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
    print(f"[INFO] Spouštím Měsíční audit portfolia ({now_local.strftime('%d. %m. %Y %H:%M')})...")

    try:
        usd_czk = fetch_usd_czk_rate()
        btc_price_usd = fetch_btc_price_usd()
        stock_positions, okx_note = fetch_okx_stock_positions(usd_czk)
        metrics_map = fetch_watchlist_hard_metrics()
    except Exception as exc:
        print(f"[CHYBA DAT] {exc}", file=sys.stderr)
        return 1

    print(
        f"[INFO] Načteno: USD/CZK={usd_czk:.2f}, BTC=${btc_price_usd:,.0f}, "
        f"držené akcie={len(stock_positions)}, watchlist metrik={len(metrics_map)}."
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
    )

    if args.dry_run:
        print("\n" + _strip_html_tags(audit_html))
        return 0

    try:
        send_telegram_message(tg_token, tg_chat, audit_html)
    except Exception as exc:
        print(f"[CHYBA TELEGRAM] {exc}", file=sys.stderr)
        return 1

    print("[OK] Měsíční audit portfolia úspěšně odeslán na Telegram.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
