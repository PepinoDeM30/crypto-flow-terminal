"""Automatický denní fundamentální radar pro Telegram (GitHub Actions).

Spouští stejný 'Rychlý radar' pro všech 19 sledovaných firem jako app.py
a odesílá výsledek na Telegram s bezpečným HTML escapováním a dělením
zpráv pod limit 3900 znaků (Telegram limit je 4096 znaků).

Všechny klíče se čtou výhradně z proměnných prostředí (os.environ):
  - GEMINI_API_KEY
  - TELEGRAM_BOT_TOKEN
  - TELEGRAM_CHAT_ID
"""

from __future__ import annotations

from datetime import datetime, timezone
from html import escape as html_escape
import os
import re
import sys
import time
import requests

from fundamental_agent import (
    WATCHLIST,
    markdown_to_telegram_html,
    run_quick_radar,
    split_telegram_messages,
)

TELEGRAM_SAFE_LIMIT = 3900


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

    # Pojistka: pokud by Telegram odmítl HTML formátování (HTTP 400), odešli čistý text
    if resp.status_code == 400:
        plain_payload = {
            "chat_id": chat_id,
            "text": _strip_html_tags(html_text)[:4000],
            "disable_web_page_preview": True,
        }
        try:
            fallback_resp = requests.post(url, json=plain_payload, timeout=timeout)
        except requests.RequestException as exc:
            raise RuntimeError(
                f"Chyba připojení k Telegram API při fallbacku ({type(exc).__name__})."
            ) from None
        if fallback_resp.status_code == 200 and fallback_resp.json().get("ok"):
            return
        try:
            desc = fallback_resp.json().get("description", fallback_resp.text[:200])
        except Exception:
            desc = fallback_resp.text[:200]
        raise RuntimeError(f"Telegram API odmítlo i prostý text (HTTP {fallback_resp.status_code}): {desc}")

    try:
        desc = resp.json().get("description", resp.text[:200])
    except Exception:
        desc = resp.text[:200]
    raise RuntimeError(f"Telegram API vrátilo HTTP {resp.status_code}: {desc}")


def build_telegram_messages(radar_result: dict) -> list[str]:
    """Sestaví finální HTML zprávy pro Telegram rozdělené pod TELEGRAM_SAFE_LIMIT."""
    ts_label = html_escape(_now_prague_label(), quote=False)
    model_name = html_escape(str(radar_result.get("model", "gemini-3.5-flash-lite")), quote=False)
    rss_cnt = int(radar_result.get("rss_count") or len(radar_result.get("sources") or []))
    src_note = f" • {rss_cnt} živých RSS zpráv" if rss_cnt else ""

    header = (
        f"<b>📡 DENNÍ FUNDAMENTÁLNÍ RADAR ({len(WATCHLIST)} firem)</b>\n"
        f"<i>{ts_label} • {model_name}{src_note}</i>\n"
    )
    body_html = markdown_to_telegram_html(radar_result.get("text", ""))
    footer = "\n<i>Pouze fundamentální přehled z živých RSS zpráv — bez TA a bez investičních rad.</i>"

    full_html = f"{header}\n{body_html}\n{footer}".strip()
    chunks = split_telegram_messages(full_html, max_len=TELEGRAM_SAFE_LIMIT)

    if len(chunks) > 1:
        total = len(chunks)
        return [f"<i>({idx}/{total})</i>\n{chunk}" for idx, chunk in enumerate(chunks, start=1)]

    return chunks


def main() -> int:
    try:
        gemini_api_key = _get_required_env("GEMINI_API_KEY")
        telegram_token = _get_required_env("TELEGRAM_BOT_TOKEN")
        telegram_chat_id = _get_required_env("TELEGRAM_CHAT_ID")
    except RuntimeError as exc:
        print(f"[CHYBA KONFIGURACE] {exc}", file=sys.stderr)
        return 1

    print(f"[INFO] Spouštím Rychlý radar pro {len(WATCHLIST)} firem...")
    try:
        result = run_quick_radar(gemini_api_key)
    except Exception as exc:
        print(f"[CHYBA GEMINI] {exc}", file=sys.stderr)
        return 1

    messages = build_telegram_messages(result)
    if not messages:
        print("[CHYBA] Prázdný výstup k odeslání na Telegram.", file=sys.stderr)
        return 1

    print(
        f"[INFO] Radar vygenerován (model={result.get('model')}, "
        f"rss_zprav={result.get('rss_count', 0)}, částí pro Telegram={len(messages)})."
    )

    for idx, msg in enumerate(messages, start=1):
        try:
            send_telegram_chunk(telegram_token, telegram_chat_id, msg)
            print(f"[INFO] Odeslána Telegram zpráva {idx}/{len(messages)} ({len(msg)} znaků).")
        except Exception as exc:
            print(f"[CHYBA TELEGRAM] Část {idx}/{len(messages)}: {exc}", file=sys.stderr)
            return 1
        if idx < len(messages):
            time.sleep(0.6)

    print("[OK] Denní fundamentální radar úspěšně odeslán na Telegram.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
