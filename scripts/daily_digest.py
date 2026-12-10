# -*- coding: utf-8 -*-
"""PAXG/USDT Daily Crypto Digest — fetches live Binance Portfolio Margin (PAPI) data."""

import hashlib
import hmac
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

SYMBOL = "PAXGUSDT"
# 2026-08-27 00:00:00 TRT (UTC+3) = 2026-08-26 21:00:00 UTC
AUG27_TRT_MS = int(datetime(2026, 8, 26, 21, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)


def signed_get(base_url: str, endpoint: str, api_key: str, api_secret: str, params=None):
    """Execute an HMAC-SHA256 signed GET request against Binance PAPI or relay."""
    req_params = dict(params or {})
    req_params["timestamp"] = int(time.time() * 1000)
    req_params["recvWindow"] = 10000
    query_string = urllib.parse.urlencode(req_params)
    signature = hmac.new(
        api_secret.encode("utf-8"),
        query_string.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    url = f"{base_url.rstrip('/')}{endpoint}?{query_string}&signature={signature}"
    req = urllib.request.Request(
        url,
        headers={
            "X-MBX-APIKEY": api_key,
            "User-Agent": "paxg-cockpit-digest/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            if resp.status != 200:
                raise RuntimeError(f"{endpoint} returned HTTP {resp.status}")
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"{endpoint} HTTP {exc.code}: {body}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"{endpoint} URL error: {exc.reason}") from exc


def fetch_cumulative_income(base_url: str, api_key: str, api_secret: str):
    """Sum FUNDING_FEE, COMMISSION, and REALIZED_PNL since 27 Aug 2026 00:00 TRT."""
    cur_ts = AUG27_TRT_MS
    end_ts = int(time.time() * 1000)
    tot_funding = 0.0
    tot_comm = 0.0
    tot_realized = 0.0

    while cur_ts <= end_ts:
        records = signed_get(
            base_url,
            "/papi/v1/um/income",
            api_key,
            api_secret,
            {"symbol": SYMBOL, "startTime": cur_ts, "limit": 1000},
        )
        if not isinstance(records, list):
            raise RuntimeError(f"Unexpected /papi/v1/um/income response: {records}")
        if not records:
            break
        for rec in records:
            inc_type = rec.get("incomeType")
            val = float(rec.get("income", 0.0))
            if inc_type == "FUNDING_FEE":
                tot_funding += val
            elif inc_type == "COMMISSION":
                tot_comm += val
            elif inc_type == "REALIZED_PNL":
                tot_realized += val
        if len(records) < 1000:
            break
        cur_ts = int(records[-1]["time"]) + 1

    return tot_funding, tot_comm, tot_realized


def build_message(base_url: str, api_key: str, api_secret: str) -> str:
    """Fetch live PAPI metrics and format the Telegram HTML summary."""
    pos_list = signed_get(
        base_url,
        "/papi/v1/um/positionRisk",
        api_key,
        api_secret,
        {"symbol": SYMBOL},
    )
    if not isinstance(pos_list, list) or not pos_list:
        raise RuntimeError(f"Empty or invalid positionRisk response for {SYMBOL}: {pos_list}")

    pos = pos_list[0]
    size = float(pos["positionAmt"])
    entry = float(pos["entryPrice"])
    mark = float(pos["markPrice"])
    unrealized_pnl = float(pos["unRealizedProfit"])
    liq = float(pos["liquidationPrice"])

    acc = signed_get(base_url, "/papi/v1/account", api_key, api_secret)
    if not isinstance(acc, dict) or "uniMMR" not in acc:
        raise RuntimeError(f"Invalid /papi/v1/account response: {acc}")
    unimmr = float(acc["uniMMR"])

    orders = signed_get(
        base_url,
        "/papi/v1/um/openOrders",
        api_key,
        api_secret,
        {"symbol": SYMBOL},
    )
    if not isinstance(orders, list):
        raise RuntimeError(f"Invalid /papi/v1/um/openOrders response: {orders}")

    tot_funding, tot_comm, tot_realized = fetch_cumulative_income(base_url, api_key, api_secret)

    fees_total = tot_funding + tot_comm
    net_extra_cost = -(tot_funding + tot_comm + tot_realized)
    real_cash_be = entry + (net_extra_cost / abs(size)) if size != 0 else 0.0
    net_pnl = unrealized_pnl + tot_funding + tot_comm + tot_realized
    liq_dist_pct = ((mark - liq) / mark) * 100.0 if mark > 0 and liq > 0 else 0.0

    status_emoji = "🟢" if net_pnl >= 0 else "🟠"
    realized_part = f" | Realize: {tot_realized:+,.2f} $" if abs(tot_realized) >= 0.01 else ""

    sorted_orders = sorted(orders, key=lambda o: float(o.get("price", 0.0)))
    if sorted_orders:
        order_lines = []
        for idx, order in enumerate(sorted_orders, start=1):
            oprice = float(order["price"])
            qty = float(order["origQty"])
            dist = ((oprice - mark) / mark) * 100.0 if mark > 0 else 0.0
            order_lines.append(
                f"• {idx}. Hedef ({qty:.3f} PAXG): <code>{oprice:,.2f} $</code> (%{dist:+.2f})"
            )
        orders_block = "\n".join(order_lines)
    else:
        orders_block = "• <i>Bekleyen açık emir yok.</i>"

    lines = [
        "📊 <b>PAXG / USDT Günlük Kapanış Karnesi</b>",
        "━━━━━━━━━━━━━━━━━━━━",
        f"🪙 <b>Canlı Fiyat (Mark):</b> <code>{mark:,.2f} $</code>",
        f"💼 <b>Toplam Pozisyon:</b> <code>{size:.3f} PAXG</code>",
        f"📍 <b>Ortalama Giriş:</b> <code>{entry:,.2f} $</code>",
        f"🏁 <b>Gerçek Başabaş (Funding Dahil):</b> <code>{real_cash_be:,.2f} $</code>",
        f"{status_emoji} <b>Net Kasa PnL:</b> <code>{net_pnl:+,.2f} $</code>",
        f"   <i>(Açık PnL: {unrealized_pnl:+,.2f} $ | Funding+Komisyon: {fees_total:+,.2f} ${realized_part})</i>",
        "",
        "🎯 <b>Hedef Limit Emirler:</b>",
        orders_block,
        "",
        f"🛡️ <b>Likidasyon:</b> <code>{liq:,.2f} $</code> (Mesafe: %{liq_dist_pct:.1f} | uniMMR: {unimmr:.2f})",
        "🌐 <b>Canlı Kokpit:</b> https://ceygon.github.io/paxg-cockpit/",
    ]
    return "\n".join(lines)


def send_telegram(bot_token: str, chat_id: str, text: str):
    """Send HTML-formatted message to Telegram Bot API; fail loudly on non-200."""
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    payload = json.dumps(
        {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            if resp.status != 200:
                raise RuntimeError(f"Telegram HTTP {resp.status}: {body}")
            parsed = json.loads(body)
            if not parsed.get("ok"):
                raise RuntimeError(f"Telegram API error: {body}")
            print("Telegram response:", resp.status, body)
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Telegram HTTP {exc.code}: {body}") from exc


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    dry_run = "--dry-run" in sys.argv
    api_key = os.environ.get("BINANCE_API_KEY", "").strip()
    api_secret = os.environ.get("BINANCE_API_SECRET", "").strip()
    base_url = os.environ.get("BINANCE_BASE_URL", "https://binancerelay.vercel.app").strip() or "https://binancerelay.vercel.app"

    if not api_key or not api_secret:
        print("ERROR: BINANCE_API_KEY or BINANCE_API_SECRET is missing.", file=sys.stderr)
        sys.exit(1)

    msg = build_message(base_url, api_key, api_secret)

    if dry_run:
        print(msg)
        return

    bot_token = os.environ.get("TG_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TG_CHAT_ID", "").strip()
    if not bot_token or not chat_id:
        print("ERROR: TG_BOT_TOKEN or TG_CHAT_ID is missing.", file=sys.stderr)
        sys.exit(1)

    send_telegram(bot_token, chat_id, msg)


if __name__ == "__main__":
    main()
