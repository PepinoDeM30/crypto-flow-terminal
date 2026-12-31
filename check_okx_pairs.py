"""Diagnostika OKX EU API pro nákup akcií z watchlistu (čistě READ-ONLY).

Skript NIKDY nevytváří žádný obchodní příkaz ani převod. Pouze čte veřejné
instrumenty/ceny a provádí nezávazné čtecí dotazy na OKX Convert API
(currencies, currency-pair, estimate-quote).

Použití:
    python check_okx_pairs.py
    python check_okx_pairs.py --telegram

Přihlašovací údaje (čtou se z proměnných prostředí nebo z .streamlit/secrets.toml):
  - OKX_API_KEY
  - OKX_SECRET_KEY
  - OKX_PASSPHRASE
  - TELEGRAM_BOT_TOKEN (volitelné pro --telegram)
  - TELEGRAM_CHAT_ID   (volitelné pro --telegram)
"""

from __future__ import annotations

import argparse
import base64
from datetime import datetime, timezone
import hashlib
import hmac
from html import escape as html_escape
import json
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
    WATCHLIST_SPECS,
    is_private_ticker,
    split_telegram_messages,
)

# OKX EU (EEA) priorita + zálohy shodné se zbytkem projektu
DEFAULT_OKX_BASES: list[str] = [
    "https://eea.okx.com",
    "https://www.okx.com",
    "https://aws.okx.com",
]

TEST_CONVERT_EUR_AMOUNT = "20"
TELEGRAM_SAFE_LIMIT = 3850


def _load_local_secrets() -> dict[str, Any]:
    """Načte klíče z lokálního .streamlit/secrets.toml, pokud soubor existuje."""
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


def get_okx_bases() -> list[str]:
    custom = get_config_str("OKX_BASE_URL")
    if custom:
        clean = custom.rstrip("/")
        return [clean] + [b for b in DEFAULT_OKX_BASES if b != clean]
    return list(DEFAULT_OKX_BASES)


def get_okx_credentials() -> tuple[str, str, str] | None:
    api_key = get_config_str("OKX_API_KEY")
    secret_key = get_config_str("OKX_SECRET_KEY")
    passphrase = get_config_str("OKX_PASSPHRASE")
    if api_key and secret_key and passphrase:
        return api_key, secret_key, passphrase
    return None


def safe_float(val: Any) -> float | None:
    if val is None or val == "":
        return None
    try:
        num = float(val)
        return num if num == num else None
    except (TypeError, ValueError):
        return None


def _sign_okx(
    secret_key: str,
    timestamp: str,
    method: str,
    request_path: str,
    body_str: str = "",
) -> str:
    prehash = f"{timestamp}{method.upper()}{request_path}{body_str}"
    digest = hmac.new(
        secret_key.encode("utf-8"),
        prehash.encode("utf-8"),
        hashlib.sha256,
    ).digest()
    return base64.b64encode(digest).decode("utf-8")


def okx_public_get(
    path: str,
    params: dict[str, str] | None = None,
    *,
    bases: list[str] | None = None,
    timeout: int = 12,
) -> tuple[list[dict[str, Any]], str]:
    """Veřejný READ-ONLY GET na OKX v5 API. Vrátí (data, použitá_doména)."""
    last_err = "Neznámá chyba"
    for base in bases or get_okx_bases():
        try:
            r = requests.get(f"{base}{path}", params=params or {}, timeout=timeout)
            if r.status_code == 200:
                payload = r.json()
                if str(payload.get("code")) == "0":
                    return payload.get("data", []) or [], base
                last_err = f"{base} -> code {payload.get('code')}: {payload.get('msg', '')}"
            else:
                last_err = f"{base} -> HTTP {r.status_code}"
        except Exception as exc:
            last_err = f"{base} -> {type(exc).__name__}: {exc}"
    raise RuntimeError(f"OKX public GET {path} selhal: {last_err}")


def okx_private_request(
    method: str,
    path: str,
    creds: tuple[str, str, str],
    *,
    params: dict[str, str] | None = None,
    body: dict[str, Any] | None = None,
    base_url: str,
    timeout: int = 12,
) -> dict[str, Any]:
    """Provede autentizovaný READ-ONLY / QUOTE požadavek proti konkrétní OKX doméně.

    Vrací sjednocený slovník:
      {"ok": bool, "http_status": int | None, "code": str, "msg": str, "data": list, "base": str}
    """
    api_key, secret_key, passphrase = creds
    method_u = method.upper()
    query = urlencode(params) if params else ""
    request_path = f"{path}?{query}" if query else path
    body_str = json.dumps(body, separators=(",", ":")) if (method_u == "POST" and body is not None) else ""
    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    signature = _sign_okx(secret_key, timestamp, method_u, request_path, body_str)

    headers = {
        "OK-ACCESS-KEY": api_key,
        "OK-ACCESS-SIGN": signature,
        "OK-ACCESS-TIMESTAMP": timestamp,
        "OK-ACCESS-PASSPHRASE": passphrase,
        "Content-Type": "application/json",
    }

    url = f"{base_url}{request_path}"
    try:
        if method_u == "GET":
            r = requests.get(url, headers=headers, timeout=timeout)
        elif method_u == "POST":
            r = requests.post(url, headers=headers, data=body_str, timeout=timeout)
        else:
            raise ValueError(f"Nepodporovaná HTTP metoda: {method_u}")
    except Exception as exc:
        return {
            "ok": False,
            "http_status": None,
            "code": "NET_ERR",
            "msg": f"{type(exc).__name__}: {exc}",
            "data": [],
            "base": base_url,
        }

    try:
        payload = r.json()
    except Exception:
        return {
            "ok": False,
            "http_status": r.status_code,
            "code": f"HTTP_{r.status_code}",
            "msg": (r.text or "")[:180].strip(),
            "data": [],
            "base": base_url,
        }

    code_s = str(payload.get("code", ""))
    msg_s = str(payload.get("msg", "") or "").strip()
    data = payload.get("data", []) or []
    return {
        "ok": (r.status_code == 200 and code_s == "0"),
        "http_status": r.status_code,
        "code": code_s or f"HTTP_{r.status_code}",
        "msg": msg_s,
        "data": data,
        "base": base_url,
    }


def detect_working_private_base(creds: tuple[str, str, str]) -> tuple[str, dict[str, Any]]:
    """Zjistí funkční OKX EU/EEA doménu pomocí READ-ONLY dotazu na convert/currencies nebo balance."""
    bases = get_okx_bases()
    last_resp: dict[str, Any] = {}
    for base in bases:
        resp = okx_private_request("GET", "/api/v5/asset/convert/currencies", creds, base_url=base)
        if resp["ok"]:
            return base, resp
        last_resp = resp
        # Zkus alespoň /api/v5/account/balance pro ověření, jestli doména akceptuje klíč
        bal = okx_private_request("GET", "/api/v5/account/balance", creds, base_url=base)
        if bal["ok"]:
            return base, resp
    return bases[0], last_resp


def candidate_symbols_for_ticker(ticker: str) -> list[str]:
    """Vrátí seznam kandidátních symbolů (včetně x-prefixu a varianty GOOGL pro GOOG)."""
    t = ticker.upper()
    out = [f"x{t}", t, f"{t}x"]
    if t == "GOOG":
        out = ["xGOOGL", "xGOOG", "GOOGL", "GOOG", "GOOGLx", "GOOGx"]
    return out


def format_err_short(resp: dict[str, Any]) -> str:
    code = str(resp.get("code", "") or "")
    msg = str(resp.get("msg", "") or "").strip()
    if code and msg:
        return f"[{code}] {msg}"
    return code or msg or "Neznámá chyba"


def _fmt_min_amount(min_sz: float | None, px: float | None, quote_ccy: str) -> str:
    if min_sz is None:
        return "—"
    if px is None or px <= 0:
        return f"minSz={min_sz:g}"
    est = min_sz * px
    unit = "EUR" if quote_ccy == "EUR" else "USD"
    return f"{min_sz:g} (~{est:.2f} {unit})"


def _strip_html_tags(text: str) -> str:
    return re.sub(r"</?(?:b|i|u|s|code|pre|a(?:\s+[^>]*)?)>", "", text)


def send_telegram_summary(bot_token: str, chat_id: str, html_text: str) -> None:
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    chunks = split_telegram_messages(html_text, max_len=TELEGRAM_SAFE_LIMIT)
    for idx, chunk in enumerate(chunks, start=1):
        text_to_send = f"<i>({idx}/{len(chunks)})</i>\n{chunk}" if len(chunks) > 1 else chunk
        payload = {
            "chat_id": chat_id,
            "text": text_to_send,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        resp = requests.post(url, json=payload, timeout=20)
        if resp.status_code == 200 and resp.json().get("ok"):
            continue
        if resp.status_code == 400:
            plain_payload = {
                "chat_id": chat_id,
                "text": _strip_html_tags(text_to_send),
                "disable_web_page_preview": True,
            }
            fb = requests.post(url, json=plain_payload, timeout=20)
            if fb.status_code != 200 or not fb.json().get("ok"):
                raise RuntimeError(f"Telegram fallback selhal: HTTP {fb.status_code} {fb.text[:160]}")
        else:
            raise RuntimeError(f"Telegram API selhalo: HTTP {resp.status_code} {resp.text[:160]}")
        if idx < len(chunks):
            time.sleep(0.5)


def run_diagnostics(send_telegram: bool = False) -> int:
    public_watchlist: list[tuple[str, str]] = [
        (ticker, name)
        for ticker, name, _, _, ysym in WATCHLIST_SPECS
        if ysym is not None and not is_private_ticker(ticker)
    ]

    print("=" * 108)
    print(f"OKX EU API DIAGNOSTIKA (READ-ONLY) — {len(public_watchlist)} veřejných akcií z watchlistu")
    print("=" * 108)

    creds = get_okx_credentials()
    active_private_base: str | None = None
    conv_currencies_resp: dict[str, Any] | None = None

    if creds is None:
        print("[VAROVÁNÍ] OKX API klíče (OKX_API_KEY / OKX_SECRET_KEY / OKX_PASSPHRASE) nejsou nastaveny.")
        print("           Proběhne pouze veřejná kontrola Spot párů; Convert API vyžaduje Read-Only klíče.")
        spot_bases = get_okx_bases()
    else:
        active_private_base, conv_currencies_resp = detect_working_private_base(creds)
        print(f"[OKX DOMÉNA] Aktivní privátní doména: {active_private_base}")
        spot_bases = [active_private_base] + [b for b in get_okx_bases() if b != active_private_base]

    # ------------------------------------------------------------------
    # A) VEŘEJNÉ OKX SPOT PÁRY (/api/v5/public/instruments?instType=SPOT)
    # ------------------------------------------------------------------
    spot_instruments, spot_base_used = okx_public_get(
        "/api/v5/public/instruments",
        {"instType": "SPOT"},
        bases=spot_bases,
    )
    spot_tickers_raw, _ = okx_public_get(
        "/api/v5/market/tickers",
        {"instType": "SPOT"},
        bases=[spot_base_used] + spot_bases,
    )
    ticker_prices: dict[str, float] = {}
    for row in spot_tickers_raw:
        inst_id = str(row.get("instId", "") or "")
        last_px = safe_float(row.get("last"))
        if inst_id and last_px is not None and last_px > 0:
            ticker_prices[inst_id] = last_px

    print(
        f"[SPOT] Doména: {spot_base_used} | Načteno {len(spot_instruments)} SPOT instrumentů "
        f"a {len(ticker_prices)} cenových tickerů."
    )

    # Indexace SPOT párů proti EUR a USDC podle lower(baseCcy)
    spot_by_base_lower: dict[str, dict[str, dict[str, Any]]] = {}
    all_x_spot_pairs: list[str] = []
    for inst in spot_instruments:
        base_ccy = str(inst.get("baseCcy", "") or "").strip()
        quote_ccy = str(inst.get("quoteCcy", "") or "").strip().upper()
        inst_id = str(inst.get("instId", "") or "").strip()
        if not base_ccy or not inst_id:
            continue
        if base_ccy.lower().startswith("x") and quote_ccy in ("EUR", "USDC"):
            all_x_spot_pairs.append(inst_id)
        if quote_ccy not in ("EUR", "USDC"):
            continue
        spot_by_base_lower.setdefault(base_ccy.lower(), {})[quote_ccy] = {
            "instId": inst_id,
            "baseCcy": base_ccy,
            "quoteCcy": quote_ccy,
            "state": str(inst.get("state", "") or ""),
            "minSz": safe_float(inst.get("minSz")),
            "last": ticker_prices.get(inst_id),
        }

    # ------------------------------------------------------------------
    # B) OKX CONVERT API (/api/v5/asset/convert/currencies, currency-pair, estimate-quote)
    # ------------------------------------------------------------------
    convert_ccy_map: dict[str, dict[str, Any]] = {}
    eur_in_convert = False
    convert_currencies_err = ""

    if creds is not None and active_private_base is not None and conv_currencies_resp is not None:
        if conv_currencies_resp["ok"]:
            for item in conv_currencies_resp["data"]:
                ccy = str(item.get("ccy", "") or "").strip()
                if ccy:
                    convert_ccy_map[ccy.lower()] = item
            eur_in_convert = "eur" in convert_ccy_map
            x_convert_ccys = sorted(
                str(item.get("ccy", ""))
                for item in convert_ccy_map.values()
                if str(item.get("ccy", "")).lower().startswith("x")
            )
            print(
                f"[CONVERT] /asset/convert/currencies OK ({len(convert_ccy_map)} měn) | "
                f"EUR povoleno: {'ANO' if eur_in_convert else 'NE'}"
            )
            if eur_in_convert:
                eur_meta = convert_ccy_map["eur"]
                print(
                    f"          EUR limity v Convert API: min={eur_meta.get('min', '—')}, "
                    f"max={eur_meta.get('max', '—')}"
                )
            if x_convert_ccys:
                print(
                    f"          Nalezené x* měny v Convert API ({len(x_convert_ccys)}): "
                    f"{', '.join(x_convert_ccys[:30])}"
                )
        else:
            convert_currencies_err = format_err_short(conv_currencies_resp)
            print(f"[CONVERT] /asset/convert/currencies CHYBA: {convert_currencies_err}")

    # ------------------------------------------------------------------
    # KONTROLA KAŽDÉHO Z 17 VEŘEJNÝCH TICKERŮ
    # ------------------------------------------------------------------
    rows_report: list[dict[str, Any]] = []
    for ticker, name in public_watchlist:
        cands = candidate_symbols_for_ticker(ticker)

        # 1) Spot EUR / USDC
        spot_eur: dict[str, Any] | None = None
        spot_usdc: dict[str, Any] | None = None
        for cand in cands:
            bucket = spot_by_base_lower.get(cand.lower())
            if not bucket:
                continue
            if spot_eur is None and "EUR" in bucket:
                spot_eur = bucket["EUR"]
            if spot_usdc is None and "USDC" in bucket:
                spot_usdc = bucket["USDC"]

        # 2) Convert API (currencies + currency-pair + estimate-quote pro 20 EUR)
        conv_sym: str | None = None
        for cand in cands:
            if cand.lower() in convert_ccy_map:
                conv_sym = str(convert_ccy_map[cand.lower()].get("ccy") or cand)
                break

        pair_status = "Bez klíčů"
        quote_status = "Bez klíčů"
        quote_ok = False
        tested_sym = ""

        if creds is not None and active_private_base is not None:
            # Zvol symboly k otestování (přednostně nalezený z convert/currencies nebo spot, jinak xTICKER + TICKER)
            test_syms: list[str] = []
            if conv_sym:
                test_syms.append(conv_sym)
            if spot_eur and spot_eur["baseCcy"] not in test_syms:
                test_syms.append(spot_eur["baseCcy"])
            if spot_usdc and spot_usdc["baseCcy"] not in test_syms:
                test_syms.append(spot_usdc["baseCcy"])
            fallback_syms = (
                ("xGOOGL", "xGOOG", "GOOGL", "GOOG")
                if ticker == "GOOG"
                else (cands[0], ticker)
            )
            for fallback_sym in fallback_syms:
                if fallback_sym not in test_syms:
                    test_syms.append(fallback_sym)

            last_pair_err = ""
            last_quote_err = ""

            for sym in test_syms:
                tested_sym = sym
                pair_resp = okx_private_request(
                    "GET",
                    "/api/v5/asset/convert/currency-pair",
                    creds,
                    params={"fromCcy": "EUR", "toCcy": sym},
                    base_url=active_private_base,
                )
                time.sleep(0.08)

                base_for_quote = sym
                quote_for_quote = "EUR"
                side_for_quote = "buy"

                if pair_resp["ok"] and pair_resp["data"]:
                    p0 = pair_resp["data"][0]
                    p_base = str(p0.get("baseCcy", "") or sym)
                    p_quote = str(p0.get("quoteCcy", "") or "EUR")
                    base_for_quote = p_base
                    quote_for_quote = p_quote
                    side_for_quote = "sell" if p_base.upper() == "EUR" else "buy"
                    pair_status = (
                        f"OK ({p_base}/{p_quote}, minQ={p0.get('quoteCcyMin', '—')})"
                    )
                else:
                    last_pair_err = f"{sym}: {format_err_short(pair_resp)}"

                quote_resp = okx_private_request(
                    "POST",
                    "/api/v5/asset/convert/estimate-quote",
                    creds,
                    body={
                        "baseCcy": base_for_quote,
                        "quoteCcy": quote_for_quote,
                        "side": side_for_quote,
                        "rfqSz": TEST_CONVERT_EUR_AMOUNT,
                        "rfqSzCcy": "EUR",
                    },
                    base_url=active_private_base,
                )
                time.sleep(0.08)

                if quote_resp["ok"] and quote_resp["data"]:
                    q0 = quote_resp["data"][0]
                    cnvt_px = str(q0.get("cnvtPx", "—") or "—")
                    base_sz = str(q0.get("baseSz", "—") or "—")
                    quote_sz = str(q0.get("quoteSz", "—") or "—")
                    recv_sz = quote_sz if side_for_quote == "sell" else base_sz
                    quote_status = f"OK 20 EUR -> {recv_sz} {sym} (px={cnvt_px})"
                    quote_ok = True
                    if pair_status == "Bez klíčů" or not pair_resp["ok"]:
                        pair_status = f"Pair err ({last_pair_err}), ale quote OK"
                    break
                else:
                    last_quote_err = f"{sym}: {format_err_short(quote_resp)}"

            if not quote_ok:
                if pair_status == "Bez klíčů":
                    pair_status = last_pair_err or "Nedostupné"
                quote_status = last_quote_err or "Nedostupné"

        rows_report.append(
            {
                "ticker": ticker,
                "name": name,
                "spot_eur": spot_eur,
                "spot_usdc": spot_usdc,
                "conv_sym": conv_sym,
                "tested_sym": tested_sym,
                "pair_status": pair_status,
                "quote_status": quote_status,
                "quote_ok": quote_ok,
            }
        )

    # ------------------------------------------------------------------
    # VÝPIS PŘEHLEDNÉ TABULKY DO KONZOLE
    # ------------------------------------------------------------------
    print("\n" + "-" * 132)
    header_fmt = "{:<6} | {:<24} | {:<26} | {:<10} | {:<54}"
    print(
        header_fmt.format(
            "TICKER",
            "SPOT EUR (instId / min)",
            "SPOT USDC (instId / min)",
            "CONV CCY",
            f"CONVERT {TEST_CONVERT_EUR_AMOUNT} EUR -> AKCIE (estimate-quote)",
        )
    )
    print("-" * 132)

    spot_eur_cnt = 0
    spot_usdc_cnt = 0
    conv_ok_cnt = 0

    for r in rows_report:
        if r["spot_eur"]:
            spot_eur_cnt += 1
            se = r["spot_eur"]
            se_str = f"{se['instId']} {_fmt_min_amount(se['minSz'], se['last'], 'EUR')}"
        else:
            se_str = "—"

        if r["spot_usdc"]:
            spot_usdc_cnt += 1
            su = r["spot_usdc"]
            su_str = f"{su['instId']} {_fmt_min_amount(su['minSz'], su['last'], 'USDC')}"
        else:
            su_str = "—"

        if r["quote_ok"]:
            conv_ok_cnt += 1

        conv_ccy_str = r["conv_sym"] or "—"
        print(
            header_fmt.format(
                r["ticker"],
                se_str[:24],
                su_str[:26],
                conv_ccy_str[:10],
                r["quote_status"],
            )
        )

    print("-" * 132)
    print(
        f"SOUHRN: Spot EUR={spot_eur_cnt}/{len(rows_report)} | "
        f"Spot USDC={spot_usdc_cnt}/{len(rows_report)} | "
        f"Convert EUR povoleno={'ANO' if eur_in_convert else 'NE'} | "
        f"Convert 20 EUR quote OK={conv_ok_cnt}/{len(rows_report)}"
    )

    if all_x_spot_pairs:
        sample = ", ".join(sorted(set(all_x_spot_pairs))[:30])
        print(f"[INFO] Nalezené x* Spot páry proti EUR/USDC na OKX ({len(set(all_x_spot_pairs))}): {sample}")
    else:
        print("[INFO] Na OKX Spot nebyl nalezen žádný x* pár proti EUR ani USDC.")

    # Detailní výpis currency-pair statusů pro snazší ladění chyb OKX
    if creds is not None:
        print("\n[DETAIL currency-pair (fromCcy=EUR)]")
        for r in rows_report:
            print(f"  {r['ticker']:<6} -> {r['pair_status']}")

    # ------------------------------------------------------------------
    # VOLITELNÉ ODESLÁNÍ STRUČNÉHO SOUHRNU DO TELEGRAMU (--telegram)
    # ------------------------------------------------------------------
    if send_telegram:
        tg_token = get_config_str("TELEGRAM_BOT_TOKEN")
        tg_chat = get_config_str("TELEGRAM_CHAT_ID")
        if not tg_token or not tg_chat:
            print("[VAROVÁNÍ] --telegram zapnuto, ale chybí TELEGRAM_BOT_TOKEN nebo TELEGRAM_CHAT_ID.")
        else:
            lines: list[str] = [
                "<b>🔍 OKX EU API DIAGNOSTIKA (READ-ONLY)</b>",
                f"<i>Doména: {html_escape(active_private_base or spot_base_used, quote=False)}</i>",
                "",
                f"• Spot EUR páry: <b>{spot_eur_cnt}/{len(rows_report)}</b>",
                f"• Spot USDC páry: <b>{spot_usdc_cnt}/{len(rows_report)}</b>",
                f"• Convert API EUR povoleno: <b>{'ANO' if eur_in_convert else 'NE'}</b>",
                f"• Convert 20 EUR nabídka OK: <b>{conv_ok_cnt}/{len(rows_report)}</b>",
            ]
            if convert_currencies_err:
                lines.append(
                    f"• Convert currencies chyba: <code>{html_escape(convert_currencies_err, quote=False)}</code>"
                )
            lines.append("")
            for r in rows_report:
                t_s = html_escape(r["ticker"], quote=False)
                se_tag = html_escape(r["spot_eur"]["instId"], quote=False) if r["spot_eur"] else "—"
                su_tag = html_escape(r["spot_usdc"]["instId"], quote=False) if r["spot_usdc"] else "—"
                q_icon = "✅" if r["quote_ok"] else "❌"
                q_short = html_escape(r["quote_status"][:75], quote=False)
                lines.append(f"• <b>{t_s}</b> | EUR: {se_tag} | USDC: {su_tag} | Conv: {q_icon} {q_short}")

            send_telegram_summary(tg_token, tg_chat, "\n".join(lines))
            print("[OK] Souhrn diagnostiky odeslán na Telegram.")

    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="READ-ONLY diagnostika OKX EU Spot párů a Convert API pro watchlist akcií."
    )
    parser.add_argument(
        "--telegram",
        action="store_true",
        help="Pošle stručný souhrn výsledků také na Telegram (pokud jsou nastaveny TELEGRAM_BOT_TOKEN a TELEGRAM_CHAT_ID).",
    )
    args = parser.parse_args()
    try:
        return run_diagnostics(send_telegram=args.telegram)
    except Exception as exc:
        print(f"[CHYBA DIAGNOSTIKY] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
