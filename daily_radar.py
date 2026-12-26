"""Chytré událostní alerty na Telegram (GitHub Actions — tichý režim).

Neposílá každodenní obecné přehledy ani makro shrnutí.
Odesílá zprávu POUZE pokud u některé z 19 sledovaných firem nastane alespoň 1 ze 3 spouštěčů:
  1. 📅 EARNINGS ALERT — přesně za 7 dní (s ošetřením víkendu) nebo za 1 obchodní den (+ průměrný skok Den +1)
  2. ⚡ SILNÝ DENNÍ POHYB — poslední uzavřený Daily Close >= +5,0 % (🟢) nebo <= -5,0 % (🔴) + relativní objem
  3. 🚨 ZÁSADNÍ ZPRÁVA — přísně vyfiltrovaná cenotvorná korporátní událost z RSS za posledních 24 hodin

Pokud se nespustí žádný alert (a není zapnutý FORCE_TEST), script zaloguje
'Žádný alert — Telegram zůstává tichý' a na Telegram nic neposílá.

Všechny klíče se čtou výhradně z proměnných prostředí (os.environ):
  - GEMINI_API_KEY
  - TELEGRAM_BOT_TOKEN
  - TELEGRAM_CHAT_ID
  - FORCE_TEST (volitelné: 'true' pro ruční testovací ping z workflow_dispatch)
"""

from __future__ import annotations

from datetime import datetime, timezone
from html import escape as html_escape
import os
import re
import sys
import time
from typing import Any
import requests

from fundamental_agent import (
    WATCHLIST,
    markdown_to_telegram_html,
    run_smart_alerts,
    split_telegram_messages,
)

TELEGRAM_SAFE_LIMIT = 3850


def _now_prague_label() -> str:
    try:
        from zoneinfo import ZoneInfo

        now = datetime.now(ZoneInfo("Europe/Prague"))
        return now.strftime("%d. %m. %Y %H:%M %Z")
    except Exception:
        return datetime.now(timezone.utc).strftime("%d. %m. %Y %H:%M UTC")


def _get_required_env(name: str) -> str:
    val = str(os.environ.get(name, "") or "").strip()
    if not val:
        raise RuntimeError(f"Chybí povinná proměnná prostředí: {name}")
    return val


def _is_force_test() -> bool:
    return str(os.environ.get("FORCE_TEST", "false") or "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def _strip_html_tags(text: str) -> str:
    return re.sub(r"</?(?:b|i|u|s|code|pre|a(?:\s+[^>]*)?)>", "", text)


def send_telegram_chunk(
    bot_token: str,
    chat_id: str,
    html_text: str,
    timeout: int = 20,
) -> None:
    """Odešle jednu zprávu na Telegram s bezpečným fallbackem na prostý text."""
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": html_text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    try:
        resp = requests.post(url, json=payload, timeout=timeout)
    except requests.RequestException as exc:
        raise RuntimeError(f"Chyba připojení k Telegram API ({type(exc).__name__}).") from None

    if resp.status_code == 200:
        data = resp.json()
        if data.get("ok"):
            return
        raise RuntimeError(f"Telegram API vrátilo chybu: {data.get('description', 'neznámá chyba')}")

    if resp.status_code == 400:
        plain_chunks = split_telegram_messages(_strip_html_tags(html_text), max_len=3950)
        for p_chunk in plain_chunks:
            plain_payload = {
                "chat_id": chat_id,
                "text": p_chunk,
                "disable_web_page_preview": True,
            }
            try:
                fallback_resp = requests.post(url, json=plain_payload, timeout=timeout)
            except requests.RequestException as exc:
                raise RuntimeError(
                    f"Chyba připojení k Telegram API při fallbacku ({type(exc).__name__})."
                ) from None
            if fallback_resp.status_code != 200 or not fallback_resp.json().get("ok"):
                try:
                    desc = fallback_resp.json().get("description", fallback_resp.text[:200])
                except Exception:
                    desc = fallback_resp.text[:200]
                raise RuntimeError(
                    f"Telegram API odmítlo i prostý text (HTTP {fallback_resp.status_code}): {desc}"
                )
        return

    try:
        desc = resp.json().get("description", resp.text[:200])
    except Exception:
        desc = resp.text[:200]
    raise RuntimeError(f"Telegram API vrátilo HTTP {resp.status_code}: {desc}")


def build_alert_messages(alerts_data: dict[str, Any]) -> list[str]:
    """Sestaví přehlednou českou zprávu na Telegram pouze ze sekcí, které skutečně nastaly."""
    ts_label = html_escape(_now_prague_label(), quote=False)
    sections: list[str] = []

    # 1) 📅 EARNINGS ALERT
    earnings_alerts = alerts_data.get("earnings_alerts") or []
    if earnings_alerts:
        e_lines = ["<b>📅 EARNINGS ALERT</b>"]
        for item in earnings_alerts:
            t_s = html_escape(str(item["ticker"]), quote=False)
            n_s = html_escape(str(item["name"]), quote=False)
            d_s = html_escape(str(item["date_str"]), quote=False)
            cd_s = html_escape(str(item["countdown_str"]), quote=False)
            jump_s = html_escape(str(item.get("avg_jump_display", "—")), quote=False)
            badge = "🔴" if item.get("window_type") == "1d" else "🟡"
            e_lines.append(
                f"• {badge} <b>{t_s} ({n_s})</b> — {d_s} ({cd_s}) | "
                f"Prům. skok Den +1: <b>{jump_s}</b>"
            )
        sections.append("\n".join(e_lines))

    # 2) ⚡ SILNÝ DENNÍ POHYB
    move_alerts = alerts_data.get("move_alerts") or []
    if move_alerts:
        m_lines = ["<b>⚡ SILNÝ DENNÍ POHYB</b>"]
        for item in move_alerts:
            icon = "🟢" if item.get("direction") == "up" else "🔴"
            t_s = html_escape(str(item["ticker"]), quote=False)
            n_s = html_escape(str(item["name"]), quote=False)
            chg_s = html_escape(str(item["chg_display"]), quote=False)
            px_s = html_escape(str(item["close_display"]), quote=False)
            vol_s = html_escape(str(item["rel_volume_display"]), quote=False)
            m_lines.append(
                f"• {icon} <b>{t_s} ({n_s})</b> <b>{chg_s}</b> | Close {px_s} | Objem {vol_s}"
            )
        sections.append("\n".join(m_lines))

    # 3) 🚨 ZÁSADNÍ ZPRÁVA (24 h)
    news_alerts = alerts_data.get("news_alerts") or []
    if news_alerts:
        n_lines = ["<b>🚨 ZÁSADNÍ ZPRÁVA (24 h)</b>"]
        for raw_alert in news_alerts:
            formatted = markdown_to_telegram_html(f"- {raw_alert}")
            if formatted:
                n_lines.append(formatted)
        if len(n_lines) > 1:
            sections.append("\n".join(n_lines))

    if not sections:
        return []

    header = (
        f"<b>🔔 CHYTRÉ ALERTY WATCHLISTU ({len(WATCHLIST)} firem)</b>\n"
        f"<i>{ts_label}</i>"
    )
    footer = "<i>Pouze událostní fakta — bez technické analýzy a bez investičních rad.</i>"
    full_html = f"{header}\n\n" + "\n\n".join(sections) + f"\n\n{footer}"

    chunks = split_telegram_messages(full_html, max_len=TELEGRAM_SAFE_LIMIT)
    if len(chunks) > 1:
        total = len(chunks)
        return [f"<i>({idx}/{total})</i>\n{chunk}" for idx, chunk in enumerate(chunks, start=1)]
    return chunks


def build_force_test_message() -> str:
    ts_label = html_escape(_now_prague_label(), quote=False)
    return (
        f"<b>✅ Test chytrých alertů OK</b>\n"
        f"<i>{ts_label}</i>\n\n"
        f"Zkontrolováno všech {len(WATCHLIST)} firem watchlistu — aktuálně se nespustil žádný ze 3 alertů "
        f"(tichý režim funguje správně)."
    )


def main() -> int:
    try:
        gemini_api_key = _get_required_env("GEMINI_API_KEY")
        telegram_token = _get_required_env("TELEGRAM_BOT_TOKEN")
        telegram_chat_id = _get_required_env("TELEGRAM_CHAT_ID")
    except RuntimeError as exc:
        print(f"[CHYBA KONFIGURACE] {exc}", file=sys.stderr)
        return 1

    force_test = _is_force_test()
    print(
        f"[INFO] Spouštím kontrolu chytrých alertů pro {len(WATCHLIST)} firem "
        f"(force_test={force_test})..."
    )

    try:
        alerts_data = run_smart_alerts(gemini_api_key)
    except Exception as exc:
        print(f"[CHYBA ALERTŮ] {exc}", file=sys.stderr)
        return 1

    e_cnt = len(alerts_data.get("earnings_alerts") or [])
    m_cnt = len(alerts_data.get("move_alerts") or [])
    n_cnt = len(alerts_data.get("news_alerts") or [])
    print(
        f"[INFO] Výsledek kontroly: earnings_alerty={e_cnt}, "
        f"silne_pohyby={m_cnt}, zasadni_zpravy_24h={n_cnt}."
    )

    if alerts_data.get("news_error"):
        print(f"[VAROVÁNÍ RSS/GEMINI] {alerts_data['news_error']}", file=sys.stderr)

    messages = build_alert_messages(alerts_data)
    if not messages:
        if force_test:
            print("[INFO] Žádný reálný alert, ale force_test=true — odesílám testovací ping.")
            try:
                send_telegram_chunk(telegram_token, telegram_chat_id, build_force_test_message())
                print("[OK] Testovací ping úspěšně odeslán na Telegram.")
                return 0
            except Exception as exc:
                print(f"[CHYBA TELEGRAM] Testovací ping selhal: {exc}", file=sys.stderr)
                return 1

        print("Žádný alert — Telegram zůstává tichý")
        return 0

    for idx, msg in enumerate(messages, start=1):
        try:
            send_telegram_chunk(telegram_token, telegram_chat_id, msg)
            print(f"[INFO] Odeslána Telegram zpráva {idx}/{len(messages)} ({len(msg)} znaků).")
        except Exception as exc:
            print(f"[CHYBA TELEGRAM] Část {idx}/{len(messages)}: {exc}", file=sys.stderr)
            return 1
        if idx < len(messages):
            time.sleep(0.6)

    print("[OK] Chytré alerty úspěšně odeslány na Telegram.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
