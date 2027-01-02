"""Pondělní nákupní rozkaz do Telegramu (GitHub Actions — čistý Python bez Gemini a bez OKX Trade API).

Každé pondělí v 16:15 CET (15:15 UTC) načte monthly_plan.json, vybere akcii pro aktuální
týden v měsíci (1.–5. pondělí; při menším počtu položek točí cyklicky), stáhne z yfinance
živou cenu, propad od 52T High, kontrolu Earnings do 4 dnů i klíčový fundament
(Fwd P/E, FCF, Hotovost/Dluh, Růst tržeb YoY, Hrubá a Provozní marže) a odešle krátký
akční rozkaz se sekcí '📊 PROČ DNES KUPUJI (TA + FUNDAMENT)' pro ruční Rychlý nákup na OKX.

Pokud monthly_plan.json neexistuje nebo je ze staršího měsíce, pošle do Telegramu upozornění
a jako orientační zálohu ukáže Top 3 nejhlubší propady od 52T High z yfinance.

Použití:
    python weekly_order_bot.py
    python weekly_order_bot.py --dry-run

Proměnné prostředí (nebo .streamlit/secrets.toml):
  - TELEGRAM_BOT_TOKEN
  - TELEGRAM_CHAT_ID
"""

from __future__ import annotations

import argparse
from datetime import date, datetime, timezone
from html import escape as html_escape
import json
import math
import os
from pathlib import Path
import re
import sys
import time
from typing import Any
import requests

try:
    import tomllib
except ImportError:  # pragma: no cover
    tomllib = None  # type: ignore[assignment]

from fundamental_agent import (
    WATCHLIST_MAP,
    WATCHLIST_SPECS,
    fetch_ticker_hard_metrics,
    fetch_watchlist_hard_metrics,
    fmt_cash_vs_debt_cs,
    fmt_pct_cs,
    fmt_pe_cs,
    fmt_usd_billions_cs,
    fmt_usd_price_cs,
    normalize_stock_ticker,
    split_telegram_messages,
    ticker_to_okx_symbol,
)

MONTHLY_PLAN_FILE = Path(__file__).resolve().parent / "monthly_plan.json"
DEFAULT_WEEKLY_BUDGET_EUR = 20
EARNINGS_WARN_DAYS = 4
TELEGRAM_SAFE_LIMIT = 3850

GENERIC_PLAN_REASONS: set[str] = {
    "vybráno dle měsíčního 12m/monthly akumulačního plánu.",
    "vybráno dle měsíčního akumulačního plánu.",
    "vybrano dle mesicniho 12m/monthly akumulacniho planu.",
    "vybrano dle mesicniho akumulacniho planu.",
}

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


def _now_prague() -> datetime:
    try:
        from zoneinfo import ZoneInfo

        return datetime.now(ZoneInfo("Europe/Prague"))
    except Exception:
        return datetime.now(timezone.utc)


def _safe_opt_float(val: Any) -> float | None:
    if val is None or val == "" or isinstance(val, bool):
        return None
    try:
        num = float(val)
        return num if math.isfinite(num) else None
    except (TypeError, ValueError):
        return None


def _days_phrase_cs(days: int) -> str:
    if days == 0:
        return "dnes"
    if days == 1:
        return "zítra (za 1 den)"
    if 2 <= days <= 4:
        return f"za {days} dny"
    return f"za {days} dní"


def _format_earnings_check(metrics: dict[str, Any]) -> str:
    days = metrics.get("days_to_earnings")
    ern_dt = metrics.get("next_earnings_date")
    if isinstance(days, int) and 0 <= days <= EARNINGS_WARN_DAYS:
        date_part = f" ({ern_dt.day}. {ern_dt.month}.)" if isinstance(ern_dt, date) else ""
        if days == 0:
            when_s = "dnes"
        elif days == 1:
            when_s = "za 1 den"
        else:
            when_s = f"za {days} dny"
        return (
            f"🔴 <b>Pozor, {when_s}{date_part} jsou Earnings — zvaž počkat po výsledcích!</b>"
        )
    if isinstance(days, int) and days > EARNINGS_WARN_DAYS:
        date_part = f", {ern_dt.day}. {ern_dt.month}." if isinstance(ern_dt, date) else ""
        return f"✅ Bezpečno ({_days_phrase_cs(days)}{date_part})"
    return "✅ Bezpečno (bez plánovaného termínu v nejbližších dnech)"


def _format_budget_eur(val: Any) -> str:
    num = _safe_opt_float(val)
    if num is None or num <= 0:
        num = float(DEFAULT_WEEKLY_BUDGET_EUR)
    if abs(num - round(num)) < 1e-6:
        return f"{int(round(num))} EUR"
    return f"{num:.2f}".replace(".", ",") + " EUR"


def _format_cash_debt_with_ratio(cash: Any, debt: Any) -> str:
    base = fmt_cash_vs_debt_cs(cash, debt)
    c_num = _safe_opt_float(cash)
    d_num = _safe_opt_float(debt)
    if c_num is not None and d_num is not None:
        if d_num > 1e-6:
            ratio = c_num / d_num
            ratio_s = f"{ratio:.2f}".replace(".", ",")
            return f"{base} (poměr {ratio_s}×)"
        if abs(d_num) <= 1e-6:
            return f"{base} (bez dluhu)"
    return base


def _resolve_ta_reason(
    raw_reason: str,
    status_s: str,
    metrics: dict[str, Any],
) -> str:
    """Vrátí konkrétní důvod z plánu; pokud chybí nebo je jen obecná šablona, sestaví faktický popis."""
    cleaned = str(raw_reason or "").strip()
    if cleaned and cleaned.lower() not in GENERIC_PLAN_REASONS:
        return cleaned

    dd = _safe_opt_float(metrics.get("pct_from_52w_high"))
    status_part = f" ({status_s})" if status_s else ""
    if dd is not None:
        dd_s = fmt_pct_cs(dd, decimals=1, signed=True)
        if dd <= -25.0:
            return f"Hluboký bear-market drawdown {dd_s} od 52T High{status_part} — silná akumulační sleva."
        if dd <= -12.0:
            return f"Korekce {dd_s} od 52T High{status_part} — akumulace pod maximy bez honby za breakoutem."
        return f"Pozice {dd_s} od 52T High{status_part} dle pořadí měsíčního 12M/Monthly plánu."
    return f"Zařazeno do měsíčního 12M/Monthly akumulačního plánu{status_part} pro dlouhodobé budování pozice."


def _evaluate_value_trap_survival(metrics: dict[str, Any]) -> str:
    """Deterministický test kvality bilance proti Value Trapu (bez Gemini API, bezpečný pro None/NaN)."""
    fcf = _safe_opt_float(metrics.get("free_cash_flow"))
    cash = _safe_opt_float(metrics.get("total_cash"))
    debt = _safe_opt_float(metrics.get("total_debt"))
    rev_yoy = _safe_opt_float(metrics.get("revenue_growth_yoy"))
    op_m = _safe_opt_float(metrics.get("operating_margin"))
    gross_m = _safe_opt_float(metrics.get("gross_margin"))

    positives: list[str] = []
    warnings: list[str] = []
    observed = 0

    if fcf is not None:
        observed += 1
        if fcf > 0:
            positives.append("kladné FCF")
        elif fcf < 0:
            warnings.append("záporné FCF")

    if cash is not None and debt is not None:
        observed += 1
        if debt <= 1e-6 or cash >= debt:
            positives.append("čistá hotovost (Cash ≥ Dluh)")
        elif cash / debt < 0.35:
            warnings.append("vyšší dluh vůči hotovosti")

    if rev_yoy is not None:
        observed += 1
        if rev_yoy >= 10.0:
            positives.append("silný růst tržeb")
        elif rev_yoy > 0.0:
            positives.append("rostoucí tržby")
        elif rev_yoy <= -5.0:
            warnings.append("pokles tržeb YoY")

    if op_m is not None:
        observed += 1
        if op_m >= 15.0:
            positives.append("vysoká provozní marže")
        elif op_m < 0.0:
            warnings.append("záporná provozní marže")
    elif gross_m is not None:
        observed += 1
        if gross_m >= 45.0:
            positives.append("silná hrubá marže")

    if observed == 0:
        return "ℹ️ Omezená historie finančních výkazů (např. nové IPO) — bilanci ověř v aplikaci."

    if not warnings and len(positives) >= 2:
        return f"✅ Silný test přežití ({', '.join(positives[:3])}) — nízké riziko Value Trapu."
    if len(warnings) >= 2:
        return f"⚠️ Zvýšené riziko Value Trapu ({', '.join(warnings[:2])}) — drž disciplinovaně malou pozici."
    if warnings and positives:
        return f"🟡 Smíšená bilance (plus: {', '.join(positives[:2]}; pozor: {warnings[0]})."
    if warnings:
        return f"🟡 Zvýšená opatrnost ({warnings[0]}) — sleduj vývoj cashflow a marží."
    if positives:
        return f"✅ Zdravý fundamentální základ ({', '.join(positives[:2])})."
    return "🟡 Stabilní neutrální bilance bez výrazných varovných signálů."


def load_monthly_plan() -> tuple[dict[str, Any] | None, str]:
    """Načte monthly_plan.json z kořene repozitáře. Vrátí (plan_dict | None, reason_if_missing)."""
    if not MONTHLY_PLAN_FILE.is_file():
        return None, "soubor monthly_plan.json zatím neexistuje"
    try:
        with MONTHLY_PLAN_FILE.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            return None, "monthly_plan.json nemá platnou strukturu"
        picks = data.get("picks")
        if not isinstance(picks, list) or not picks:
            return None, "monthly_plan.json neobsahuje žádné vybrané akcie (picks)"
        return data, ""
    except Exception as exc:
        return None, f"chyba čtení monthly_plan.json ({type(exc).__name__})"


def build_planned_order_html(
    *,
    now_local: datetime,
    week_num: int,
    plan: dict[str, Any],
    pick: dict[str, Any],
    metrics: dict[str, Any],
) -> str:
    month_label = f"{MONTH_NAMES_CS.get(now_local.month, str(now_local.month))} {now_local.year}"
    ticker = normalize_stock_ticker(str(pick.get("ticker", "")))
    name = WATCHLIST_MAP[ticker][0] if ticker in WATCHLIST_MAP else ticker
    okx_sym = str(pick.get("okx_symbol") or ticker_to_okx_symbol(ticker)).strip()
    budget_s = _format_budget_eur(plan.get("weekly_budget_eur", DEFAULT_WEEKLY_BUDGET_EUR))
    status_s = str(pick.get("status", "") or "").strip()
    ta_reason_s = _resolve_ta_reason(str(pick.get("reason", "") or ""), status_s, metrics)

    price_s = fmt_usd_price_cs(metrics.get("price"))
    from_high_s = fmt_pct_cs(metrics.get("pct_from_52w_high"), decimals=1, signed=True)
    ern_line = _format_earnings_check(metrics)

    fwd_pe_s = fmt_pe_cs(metrics.get("forward_pe"))
    rev_yoy_s = fmt_pct_cs(metrics.get("revenue_growth_yoy"), decimals=1, signed=True)
    gross_m_s = fmt_pct_cs(metrics.get("gross_margin"), decimals=1, signed=False)
    oper_m_s = fmt_pct_cs(metrics.get("operating_margin"), decimals=1, signed=False)
    fcf_s = fmt_usd_billions_cs(metrics.get("free_cash_flow"))
    cash_debt_s = _format_cash_debt_with_ratio(metrics.get("total_cash"), metrics.get("total_debt"))
    survival_line = _evaluate_value_trap_survival(metrics)

    status_tag = f" • {html_escape(status_s, quote=False)}" if status_s else ""

    lines = [
        f"<b>🛒 PONDĚLNÍ NÁKUPNÍ ROZKAZ ({week_num}. týden / {html_escape(month_label, quote=False)})</b>",
        "",
        f"• <b>Akcie:</b> <b>{html_escape(ticker, quote=False)}</b> ({html_escape(name, quote=False)}) "
        f"— OKX Rychlý nákup: <code>{html_escape(okx_sym, quote=False)}</code>{status_tag}",
        f"• <b>Částka:</b> <b>{html_escape(budget_s, quote=False)}</b> (EUR zůstatek nebo ZEN CZK)",
        f"• <b>Cena:</b> <b>{html_escape(price_s, quote=False)}</b> ({html_escape(from_high_s, quote=False)} od 52T High)",
        f"• <b>Earnings kontrola:</b> {ern_line}",
        "",
        "<b>📊 PROČ DNES KUPUJI (TA + FUNDAMENT)</b>",
        f"• <b>TA / Akumulace:</b> {html_escape(ta_reason_s, quote=False)}",
        f"• <b>Valuace &amp; Růst:</b> Fwd P/E <b>{html_escape(fwd_pe_s, quote=False)}</b> | "
        f"Tržby YoY <b>{html_escape(rev_yoy_s, quote=False)}</b>",
        f"• <b>Marže:</b> Hrubá <b>{html_escape(gross_m_s, quote=False)}</b> | "
        f"Provozní <b>{html_escape(oper_m_s, quote=False)}</b>",
        f"• <b>Cashflow &amp; Bilance:</b> FCF <b>{html_escape(fcf_s, quote=False)}</b> | "
        f"Hotovost/Dluh <b>{html_escape(cash_debt_s, quote=False)}</b>",
        f"• <b>Test přežití:</b> {html_escape(survival_line, quote=False)}",
    ]
    return "\n".join(lines)


def build_missing_plan_fallback_html(
    *,
    now_local: datetime,
    week_num: int,
    missing_reason: str,
    metrics_map: dict[str, dict[str, Any]],
) -> str:
    month_label = f"{MONTH_NAMES_CS.get(now_local.month, str(now_local.month))} {now_local.year}"

    candidates: list[dict[str, Any]] = []
    for ticker, name, _, _, ysym in WATCHLIST_SPECS:
        if ysym is None:
            continue
        m = metrics_map.get(ticker) or {}
        dd = _safe_opt_float(m.get("pct_from_52w_high"))
        if dd is None:
            continue
        candidates.append(
            {
                "ticker": ticker,
                "name": name,
                "okx_symbol": ticker_to_okx_symbol(ticker),
                "price": m.get("price"),
                "from_high": dd,
                "fwd_pe": m.get("forward_pe"),
                "metrics": m,
            }
        )

    candidates.sort(key=lambda x: x["from_high"])
    top3 = candidates[:3]

    lines = [
        f"<b>⚠️ PONDĚLNÍ ROZKAZ — CHYBÍ MĚSÍČNÍ PLÁN ({week_num}. týden / {html_escape(month_label, quote=False)})</b>",
        "",
        f"Pro měsíc <b>{html_escape(month_label, quote=False)}</b> ještě nebyl nahrán plán z 12M/Monthly grafů "
        f"({html_escape(missing_reason, quote=False)}).",
        "Otevři aplikaci → <b>🗓️ Měsíční akumulační plán</b>, nahraj grafy a klikni na <b>Uložit měsíční plán</b>.",
        "",
        "<b>🎯 Orientační záloha — Top 3 nejhlubší propady od 52T High (yfinance):</b>",
    ]

    if top3:
        for idx, item in enumerate(top3, start=1):
            t_s = html_escape(item["ticker"], quote=False)
            n_s = html_escape(item["name"], quote=False)
            okx_s = html_escape(item["okx_symbol"], quote=False)
            px_s = html_escape(fmt_usd_price_cs(item["price"]), quote=False)
            dd_s = html_escape(fmt_pct_cs(item["from_high"], decimals=1, signed=True), quote=False)
            pe_s = html_escape(fmt_pe_cs(item["fwd_pe"]), quote=False)
            days = item["metrics"].get("days_to_earnings")
            ern_warn = (
                f" | 🔴 Earnings za {days} d."
                if isinstance(days, int) and 0 <= days <= EARNINGS_WARN_DAYS
                else ""
            )
            lines.append(
                f"{idx}. <b>{t_s} ({n_s})</b> [<code>{okx_s}</code>]: "
                f"<b>{dd_s}</b> od 52T High | Cena {px_s} | Fwd P/E {pe_s}{ern_warn}"
            )
    else:
        lines.append("• Data z yfinance nebyla dočasně dostupná.")

    return "\n".join(lines)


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
        description="Pondělní nákupní rozkaz do Telegramu podle monthly_plan.json + yfinance."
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
    current_month = f"{now_local.year:04d}-{now_local.month:02d}"
    week_num = ((now_local.day - 1) // 7) + 1  # 1. až 5. týden (pondělí) v měsíci

    print(
        f"[INFO] Spouštím Pondělní nákupní rozkaz "
        f"({now_local.strftime('%d. %m. %Y %H:%M')}, měsíc={current_month}, týden={week_num})..."
    )

    plan, missing_reason = load_monthly_plan()
    valid_plan = False
    if plan is not None:
        plan_month = str(plan.get("month", "") or "").strip()
        if plan_month == current_month:
            valid_plan = True
        else:
            missing_reason = f"uložený plán je pro měsíc {plan_month or 'neznámý'}, nikoli pro {current_month}"

    if valid_plan and plan is not None:
        picks = [p for p in (plan.get("picks") or []) if isinstance(p, dict) and p.get("ticker")]
        if not picks:
            valid_plan = False
            missing_reason = "plán neobsahuje žádnou platnou akcii"

    if valid_plan and plan is not None:
        picks = [p for p in (plan.get("picks") or []) if isinstance(p, dict) and p.get("ticker")]
        selected_pick = picks[(week_num - 1) % len(picks)]
        ticker = normalize_stock_ticker(str(selected_pick.get("ticker", "")))
        print(f"[INFO] Vybrána akcie pro {week_num}. týden: {ticker}")
        metrics = fetch_ticker_hard_metrics(ticker, cache_ttl=0)
        html_msg = build_planned_order_html(
            now_local=now_local,
            week_num=week_num,
            plan=plan,
            pick=selected_pick,
            metrics=metrics,
        )
    else:
        print(f"[VAROVÁNÍ] Platný plán nenalezen ({missing_reason}) — stahuji Top 3 propady z yfinance.")
        metrics_map = fetch_watchlist_hard_metrics()
        html_msg = build_missing_plan_fallback_html(
            now_local=now_local,
            week_num=week_num,
            missing_reason=missing_reason,
            metrics_map=metrics_map,
        )

    if args.dry_run:
        print("\n" + _strip_html_tags(html_msg))
        return 0

    try:
        send_telegram_message(tg_token, tg_chat, html_msg)
    except Exception as exc:
        print(f"[CHYBA TELEGRAM] {exc}", file=sys.stderr)
        return 1

    print("[OK] Pondělní nákupní rozkaz úspěšně odeslán na Telegram.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
