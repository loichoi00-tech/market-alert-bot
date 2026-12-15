#!/usr/bin/env python3
"""Bot theo dõi crypto futures + chứng khoán VN, cảnh báo qua Telegram.

Cách chạy:
  python scanner.py test          # gửi tin thử
  python scanner.py alerts        # cảnh báo biến động crypto + tin nóng (chạy mỗi 15 phút)
  python scanner.py crypto-daily  # tổng kết crypto futures (sáng)
  python scanner.py stock-daily   # tổng kết cổ phiếu VN (sau giờ đóng cửa)

Đây là bộ lọc kỹ thuật để bạn chú ý, KHÔNG phải lời khuyên đầu tư.
"""
import json
import os
import re
import sys
import time
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).parent
CFG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
STATE_PATH = ROOT / "state.json"
ICT = timezone(timedelta(hours=7))
OKX = "https://www.okx.com"
UA = {"User-Agent": "Mozilla/5.0 (market-alert-bot)"}

TG_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TG_CHAT = os.environ.get("TELEGRAM_CHAT_ID", "")
GEMINI_KEY = os.environ.get("GEMINI_API_KEY", "")
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")

DISCLAIMER = (
    "⚠️ Đây là bộ lọc kỹ thuật tự động, không phải lời khuyên đầu tư. "
    "Hãy tự kiểm tra tin tức và quản lý rủi ro."
)


# ----------------------------------------------------------------- tiện ích
def now_ict():
    return datetime.now(ICT)


def mean(x):
    x = list(x)
    return sum(x) / len(x) if x else 0.0


def fmt_price(p):
    if p >= 100:
        return f"{p:,.2f}"
    if p >= 1:
        return f"{p:,.3f}"
    if p >= 0.01:
        return f"{p:,.4f}"
    return f"{p:.6f}"


def short(inst):
    return inst.replace("-USDT-SWAP", "")


def load_state():
    try:
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_state(state):
    cutoff = time.time() - 2 * 86400
    alerts = state.get("alerts", {})
    state["alerts"] = {k: v for k, v in alerts.items() if v > cutoff}
    state["seen_news"] = state.get("seen_news", [])[-600:]
    STATE_PATH.write_text(
        json.dumps(state, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8"
    )


def cooled(state, key):
    t = state.setdefault("alerts", {}).get(key)
    return t is not None and time.time() - t < CFG["cooldown_hours"] * 3600


def mark(state, key):
    state.setdefault("alerts", {})[key] = int(time.time())


def send(text):
    """Gửi Telegram (tự cắt tin dài). Không có token thì in ra màn hình."""
    if not TG_TOKEN or not TG_CHAT:
        print(text)
        print("--- LỖI: thiếu TELEGRAM_BOT_TOKEN hoặc TELEGRAM_CHAT_ID (kiểm tra Secrets)")
        return False
    chunks, cur = [], ""
    for line in text.split("\n"):
        if len(cur) + len(line) + 1 > 3900:
            chunks.append(cur)
            cur = ""
        cur += line + "\n"
    if cur.strip():
        chunks.append(cur)
    ok = True
    for ch in chunks:
        r = requests.post(
            f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
            json={"chat_id": TG_CHAT, "text": ch, "disable_web_page_preview": True},
            timeout=20,
        )
        if not r.ok:
            ok = False
            print("LỖI Telegram:", r.status_code, r.text)
        time.sleep(0.5)
    return ok


def ai(prompt, json_mode=False):
    """Gọi Gemini (free tier). Không có key hoặc lỗi thì trả về chuỗi rỗng."""
    if not GEMINI_KEY:
        return ""
    body = {"contents": [{"parts": [{"text": prompt}]}]}
    if json_mode:
        body["generationConfig"] = {"responseMimeType": "application/json", "temperature": 0.2}
    try:
        r = requests.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent",
            headers={"x-goog-api-key": GEMINI_KEY},
            json=body,
            timeout=90,
        )
        return r.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
    except Exception as e:  # noqa: BLE001
        print("AI lỗi:", e)
        return ""


# ----------------------------------------------------------------- chỉ báo
def ema(values, n):
    k = 2 / (n + 1)
    e = values[0]
    out = [e]
    for v in values[1:]:
        e = v * k + e * (1 - k)
        out.append(e)
    return out


def sma(values, n):
    return mean(values[-n:]) if len(values) >= n else None


def rsi(closes, n=14):
    if len(closes) < n + 1:
        return None
    gains = losses = 0.0
    for i in range(1, n + 1):
        d = closes[i] - closes[i - 1]
        gains += max(d, 0)
        losses += max(-d, 0)
    ag, al = gains / n, losses / n
    for i in range(n + 1, len(closes)):
        d = closes[i] - closes[i - 1]
        ag = (ag * (n - 1) + max(d, 0)) / n
        al = (al * (n - 1) + max(-d, 0)) / n
    if al == 0:
        return 100.0
    return 100 - 100 / (1 + ag / al)


def atr(highs, lows, closes, n=14):
    trs = []
    for i in range(len(closes)):
        if i == 0:
            trs.append(highs[i] - lows[i])
        else:
            trs.append(
                max(
                    highs[i] - lows[i],
                    abs(highs[i] - closes[i - 1]),
                    abs(lows[i] - closes[i - 1]),
                )
            )
    if len(trs) < n:
        return None
    a = mean(trs[:n])
    for t in trs[n:]:
        a = (a * (n - 1) + t) / n
    return a


def trend_text(price, fast, slow):
    if price > fast > slow:
        return "tăng"
    if price < fast < slow:
        return "giảm"
    return "đi ngang/lẫn lộn"


# ----------------------------------------------------------------- OKX (crypto futures)
def okx(path, params=None):
    for _ in range(3):
        try:
            r = requests.get(OKX + path, params=params, headers=UA, timeout=20)
            if r.status_code == 200:
                j = r.json()
                if j.get("code") == "0":
                    return j["data"]
            time.sleep(1.5)
        except requests.RequestException:
            time.sleep(1.5)
    return None


def top_swaps(n):
    """Top n hợp đồng perpetual USDT theo thanh khoản 24h."""
    data = okx("/api/v5/market/tickers", {"instType": "SWAP"}) or []
    excl = set(CFG["crypto"]["exclude"])
    rows = []
    for t in data:
        inst = t["instId"]
        if not inst.endswith("-USDT-SWAP") or short(inst) in excl:
            continue
        try:
            last = float(t["last"])
            open24 = float(t["open24h"])
            vol_usd = float(t["volCcy24h"]) * last
        except (ValueError, TypeError):
            continue
        if open24 <= 0:
            continue
        rows.append((inst, last, (last / open24 - 1) * 100, vol_usd))
    rows.sort(key=lambda x: x[3], reverse=True)
    return rows[:n]


def candles(inst, bar, limit):
    d = okx("/api/v5/market/candles", {"instId": inst, "bar": bar, "limit": limit})
    if not d:
        return None
    d = d[::-1]  # cũ -> mới
    try:
        return {
            "o": [float(x[1]) for x in d],
            "h": [float(x[2]) for x in d],
            "l": [float(x[3]) for x in d],
            "c": [float(x[4]) for x in d],
            "v": [float(x[6]) for x in d],
        }
    except (ValueError, IndexError):
        return None


def funding(inst):
    d = okx("/api/v5/public/funding-rate", {"instId": inst})
    try:
        return float(d[0]["fundingRate"]) * 100  # %/8h
    except Exception:  # noqa: BLE001
        return None


# ----------------------------------------------------------------- cảnh báo crypto (15 phút)
def crypto_alerts(state):
    cfg = CFG["crypto"]
    th, spike_th = cfg["move_pct_1h"], cfg["volume_spike"]
    lines = []
    for inst, last, chg24, _vol in top_swaps(cfg["top_n"]):
        c = candles(inst, "15m", 100)
        time.sleep(0.15)
        if not c or len(c["c"]) < 60:
            continue
        cl = c["c"]
        price = cl[-1]
        ch1h = (price / cl[-5] - 1) * 100
        ch4h = (price / cl[-17] - 1) * 100
        base = mean(c["v"][-52:-4])
        spike = mean(c["v"][-4:]) / base if base else 0
        if abs(ch1h) >= th:
            move, label = ch1h, f"{ch1h:+.1f}% trong 1h"
        elif abs(ch4h) >= th * 2:
            move, label = ch4h, f"{ch4h:+.1f}% trong 4h"
        else:
            continue
        key = f"c:{inst}:{'up' if move > 0 else 'down'}"
        if cooled(state, key):
            continue
        mark(state, key)
        r = rsi(cl)
        fr = funding(inst)
        txt = f"🚨 {short(inst)}: {label}"
        if spike >= spike_th:
            txt += f", volume gấp {spike:.1f} lần bình thường"
        txt += f"\n   Giá {fmt_price(price)} | 24h {chg24:+.1f}%"
        if r is not None:
            txt += f" | RSI(15m) {r:.0f}"
        if fr is not None:
            txt += f" | funding {fr:+.3f}%/8h"
        if move > 0 and fr is not None and fr > 0.05:
            txt += "\n   → Tăng nóng, funding cao: dễ bị quét ngược, tránh đuổi giá."
        elif move < 0 and spike >= spike_th:
            txt += "\n   → Giảm kèm volume lớn: chờ giá ổn định, kiểm tra tin trước khi bắt đáy."
        else:
            txt += "\n   → Biến động mạnh: kiểm tra tin tức trước khi hành động."
        lines.append(txt)
        if len(lines) >= 8:
            break
    if lines:
        send(f"⏰ {now_ict():%H:%M %d/%m} | CẢNH BÁO CRYPTO FUTURES\n\n" + "\n\n".join(lines))
    print(f"crypto_alerts: {len(lines)} cảnh báo")


# ----------------------------------------------------------------- tin tức (AI chấm điểm)
def fetch_new_items(state):
    """Đọc các RSS, trả về danh sách tin CHƯA thấy và đánh dấu đã thấy."""
    import feedparser

    first_run = "seen_news" not in state
    seen = set(state.get("seen_news", []))
    state.setdefault("seen_news", [])
    items = []
    for feed in CFG["news"]["feeds"]:
        try:
            resp = requests.get(feed["url"], headers=UA, timeout=20)
            parsed = feedparser.parse(resp.content)
        except Exception as e:  # noqa: BLE001
            print(f"Feed {feed['name']} lỗi: {e}")
            continue
        for e in parsed.entries[:30]:
            uid = e.get("id") or e.get("link") or e.get("title", "")
            if not uid or uid in seen:
                continue
            seen.add(uid)
            state["seen_news"].append(uid)
            summ = re.sub(r"<[^>]+>", " ", e.get("summary", ""))
            summ = re.sub(r"\s+", " ", summ).strip()[:350]
            items.append(
                {"src": feed["name"], "title": e.get("title", "").strip(),
                 "summary": summ, "link": e.get("link", "")}
            )
    return [] if first_run else items  # lần đầu chỉ ghi nhớ, không báo


def ai_rate_news(items):
    """Nhờ AI chấm mức độ ảnh hưởng. Trả về list dict hoặc None nếu AI lỗi."""
    listing = "\n".join(
        f"[{i}] ({it['src']}) {it['title']} | {it['summary']}" for i, it in enumerate(items)
    )
    prompt = (
        "Bạn là biên tập viên tin tài chính. Dưới đây là các tin mới (tiêu đề + tóm tắt RSS). "
        "Đánh giá từng tin về khả năng tác động tới thị trường crypto hoặc chứng khoán Việt Nam.\n"
        "QUY TẮC: chỉ dựa trên nội dung được cung cấp, TUYỆT ĐỐI không bịa thêm sự kiện hay số liệu; "
        "tin quảng cáo, bình luận chung chung, hướng dẫn, tin cũ hoặc ít liên quan thì impact = 1. "
        "Không khuyên mua hay bán.\n"
        "Trả về JSON là một mảng, mỗi phần tử ứng với một tin:\n"
        '{"i": <số thứ tự>, "impact": <1-5, 5 = rất lớn>, '
        '"assets": [<mã coin hoặc mã cổ phiếu bị ảnh hưởng, vd "BTC","VCB"; để rỗng nếu là thị trường chung>], '
        '"direction": "tăng"|"giảm"|"trung lập"|"không rõ", '
        '"confidence": "thấp"|"vừa"|"cao", '
        '"reason": "<1 câu tiếng Việt, nói vì sao>"}\n\nCác tin:\n' + listing
    )
    txt = ai(prompt, json_mode=True)
    if not txt:
        return None
    try:
        data = json.loads(txt)
        return [d for d in data if isinstance(d, dict) and isinstance(d.get("i"), int)]
    except Exception as e:  # noqa: BLE001
        print("AI trả về JSON lỗi:", e)
        return None


def news_alerts(state):
    try:
        import feedparser  # noqa: F401
    except ImportError:
        print("Thiếu feedparser, bỏ qua tin tức")
        return
    ncfg = CFG["news"]
    items = fetch_new_items(state)
    if not items:
        print("news_alerts: không có tin mới")
        return
    items = items[: ncfg.get("ai_batch", 30)]
    min_impact = ncfg.get("min_impact", 4)
    hits = []
    rated = ai_rate_news(items) if GEMINI_KEY else None
    if rated is not None:
        for d in rated:
            if 0 <= d["i"] < len(items) and int(d.get("impact", 1)) >= min_impact:
                hits.append((items[d["i"]], d))
        hits.sort(key=lambda x: -int(x[1].get("impact", 0)))
        mode_txt = "AI chấm điểm"
    else:  # không có AI hoặc AI lỗi: quay về lọc từ khóa
        pat = re.compile("|".join(ncfg["keywords"]), re.IGNORECASE)
        for it in items:
            if pat.search(it["title"] + " " + it["summary"]):
                hits.append((it, None))
        mode_txt = "lọc từ khóa"
    hits = hits[: ncfg["max_alerts_per_run"]]
    print(f"news_alerts: {len(items)} tin mới, {len(hits)} tin báo ({mode_txt})")
    if not hits:
        return
    blocks = []
    for it, d in hits:
        b = f"📰 [{it['src']}] {it['title']}"
        if d:
            imp = max(1, min(5, int(d.get("impact", 1))))
            assets = ", ".join(d.get("assets") or []) or "thị trường chung"
            b += (
                f"\n   Mức ảnh hưởng: {'●' * imp}{'○' * (5 - imp)} ({imp}/5) | Liên quan: {assets}"
                f"\n   Hướng có thể: {d.get('direction', 'không rõ')} | Độ chắc chắn: {d.get('confidence', '?')}"
                f"\n   Lý do: {d.get('reason', '')}"
            )
        b += f"\n   {it['link']}"
        blocks.append(b)
    msg = f"⏰ {now_ict():%H:%M %d/%m} | TIN QUAN TRỌNG ({mode_txt})\n\n" + "\n\n".join(blocks)
    if rated is not None:
        msg += "\n\n🤖 Đánh giá do AI dựa trên tiêu đề/tóm tắt, có thể sai. Hãy đọc tin gốc trước khi hành động."
    send(msg)


# ----------------------------------------------------------------- tổng kết crypto futures
def score_long(r):
    s = 0
    if r["price"] > r["e20"] > r["e50"]:
        s += 2
    elif r["price"] > r["e50"]:
        s += 1
    if 50 <= r["rsi"] <= 68:
        s += 1
    if r["rsi"] > 75:
        s -= 2
    if r["vr"] >= 1.3 and r["chg24"] > 0:
        s += 1
    if r["chg24"] > 12:
        s -= 1  # đã chạy quá mạnh, dễ đuổi đỉnh
    return s


def score_short(r):
    s = 0
    if r["price"] < r["e20"] < r["e50"]:
        s += 2
    elif r["price"] < r["e50"]:
        s += 1
    if 32 <= r["rsi"] <= 50:
        s += 1
    if r["rsi"] < 25:
        s -= 2
    if r["vr"] >= 1.3 and r["chg24"] < 0:
        s += 1
    if r["chg24"] < -12:
        s -= 1  # đã rơi quá mạnh, dễ bị hồi kỹ thuật
    return s


def crypto_pick_line(r, side):
    sym = short(r["inst"])
    icon = "🟢 LONG" if side == "long" else "🔴 SHORT"
    fr = funding(r["inst"])
    time.sleep(0.15)
    fr_txt = f" | funding {fr:+.3f}%" if fr is not None else ""
    risk = 2 * r["atr_pct"]
    inval = r["price"] - 2 * r["atr"] if side == "long" else r["price"] + 2 * r["atr"]
    word = "thủng" if side == "long" else "vượt"
    warn = ""
    if fr is not None and ((side == "long" and fr > 0.05) or (side == "short" and fr < -0.05)):
        warn = "\n   ⚠️ Funding đang bất lợi cho phe này (đông người cùng chiều)."
    return (
        f"{icon} {sym} | {fmt_price(r['price'])} | 24h {r['chg24']:+.1f}% | "
        f"RSI(4H) {r['rsi']:.0f} | vol x{r['vr']:.1f}{fr_txt}\n"
        f"   Kịch bản vô hiệu nếu {word} ~{fmt_price(inval)} (≈{risk:.1f}% giá; "
        f"đòn bẩy 5x ≈ mất {risk * 5:.0f}% vốn){warn}"
    )


def crypto_daily(state):
    cfg = CFG["crypto"]
    rows = []
    for inst, _last, chg24, vol in top_swaps(cfg["top_n"]):
        c = candles(inst, "4H", 100)
        time.sleep(0.15)
        if not c or len(c["c"]) < 60:
            continue
        cl = c["c"]
        a = atr(c["h"], c["l"], cl)
        r = rsi(cl)
        if not a or r is None:
            continue
        base = sum(c["v"][-48:-6]) / 42 * 6
        rows.append(
            {
                "inst": inst,
                "price": cl[-1],
                "chg24": chg24,
                "e20": ema(cl, 20)[-1],
                "e50": ema(cl, 50)[-1],
                "rsi": r,
                "atr": a,
                "atr_pct": a / cl[-1] * 100,
                "vr": sum(c["v"][-6:]) / base if base else 0,
                "vol": vol,
            }
        )
    if not rows:
        send("Không lấy được dữ liệu crypto (OKX). Sẽ thử lại lần sau.")
        return
    n = cfg["digest_picks"]
    longs = sorted((r for r in rows if score_long(r) >= 3), key=score_long, reverse=True)[:n]
    shorts = sorted((r for r in rows if score_short(r) >= 3), key=score_short, reverse=True)[:n]
    btc = next((r for r in rows if short(r["inst"]) == "BTC"), None)

    out = [f"🌅 {now_ict():%d/%m/%Y} | TỔNG KẾT CRYPTO FUTURES (khung 4H)"]
    btc_line = ""
    if btc:
        btc_line = (
            f"BTC {fmt_price(btc['price'])} | 24h {btc['chg24']:+.1f}% | "
            f"xu hướng {trend_text(btc['price'], btc['e20'], btc['e50'])} | RSI {btc['rsi']:.0f}"
        )
        out.append(btc_line)
    out.append("\nỨng viên thiên hướng LONG:")
    out += [crypto_pick_line(r, "long") for r in longs] or ["   (không có tín hiệu đủ mạnh)"]
    out.append("\nỨng viên thiên hướng SHORT:")
    out += [crypto_pick_line(r, "short") for r in shorts] or ["   (không có tín hiệu đủ mạnh)"]

    summary = "\n".join(
        [btc_line]
        + [f"LONG {short(r['inst'])} 24h {r['chg24']:+.1f}% RSI {r['rsi']:.0f}" for r in longs]
        + [f"SHORT {short(r['inst'])} 24h {r['chg24']:+.1f}% RSI {r['rsi']:.0f}" for r in shorts]
    )
    comment = ai(
        "Dựa trên dữ liệu kỹ thuật dưới đây, viết 3-4 câu tiếng Việt nhận định tổng quan thị "
        "trường crypto futures hôm nay và rủi ro chính cần lưu ý. Không khuyên mua/bán cụ thể, "
        "không bịa tin tức.\n\n" + summary
    )
    if comment:
        out.append(f"\n🤖 Nhận định (AI, có thể sai):\n{comment}")
    out.append(
        "\nLưu ý: futures dùng đòn bẩy rất dễ cháy tài khoản; chỉ nên coi đây là danh sách "
        "để nghiên cứu thêm, đặt cắt lỗ trước khi vào lệnh."
    )
    out.append(DISCLAIMER)
    send("\n".join(out))


# ----------------------------------------------------------------- cổ phiếu VN
def _ohlcv(c, h, l, v):
    rows = [(x, y, z, w) for x, y, z, w in zip(c, h, l, v) if None not in (x, y, z, w)]
    if len(rows) < 60:
        return None
    return {k: [float(r[i]) for r in rows] for i, k in enumerate(("c", "h", "l", "v"))}


def _hist_vndirect(sym, days):
    to = int(time.time())
    r = requests.get(
        "https://dchart-api.vndirect.com.vn/dchart/history",
        params={"resolution": "D", "symbol": sym, "from": to - days * 86400, "to": to},
        headers=UA, timeout=25,
    )
    j = r.json()
    if j.get("s") != "ok":
        return None
    return _ohlcv(j["c"], j["h"], j["l"], j["v"])


def _hist_tcbs(sym, days):
    to = int(time.time())
    r = requests.get(
        "https://apipubaws.tcbs.com.vn/stock-insight/v1/stock/bars-long-term",
        params={"ticker": sym, "type": "index" if sym == "VNINDEX" else "stock",
                "resolution": "D", "from": to - days * 86400, "to": to},
        headers=UA, timeout=25,
    )
    d = r.json().get("data") or []
    return _ohlcv([x["close"] for x in d], [x["high"] for x in d],
                  [x["low"] for x in d], [x["volume"] for x in d])


def _hist_yahoo(sym, days):
    ysym = "^VNINDEX" if sym == "VNINDEX" else sym + ".VN"
    r = requests.get(
        f"https://query1.finance.yahoo.com/v8/finance/chart/{ysym}",
        params={"range": "1y", "interval": "1d"}, headers=UA, timeout=25,
    )
    q = r.json()["chart"]["result"][0]["indicators"]["quote"][0]
    return _ohlcv(q["close"], q["high"], q["low"], q["volume"])


HIST_SOURCES = {"VNDIRECT": _hist_vndirect, "TCBS": _hist_tcbs, "YAHOO": _hist_yahoo}


def vn_history(symbol, days=330):
    """Lấy giá ngày của cổ phiếu VN; thử lần lượt các nguồn trong config."""
    for src in CFG["stocks"]["sources"]:
        fn = HIST_SOURCES.get(src.upper())
        if not fn:
            continue
        try:
            d = fn(symbol, days)
            if d:
                return d
        except Exception as e:  # noqa: BLE001
            print(f"{symbol}/{src} lỗi: {type(e).__name__}: {e}")
    return None


def vnd(p):
    """vnstock thường trả giá theo nghìn đồng."""
    return f"{p * 1000:,.0f}đ" if p < 1000 else f"{p:,.0f}đ"


def analyze_stock(sym, d):
    cl, hi, vo = d["c"], d["h"], d["v"]
    price = cl[-1]
    ma20, ma50 = sma(cl, 20), sma(cl, 50)
    r = rsi(cl)
    a = atr(hi, d["l"], cl)
    if None in (ma20, ma50, r, a):
        return None
    avgv = mean(vo[-21:-1])
    vr = vo[-1] / avgv if avgv else 0
    chg1 = (price / cl[-2] - 1) * 100
    breakout = price > max(hi[-21:-1]) and vr >= 1.3
    s = 0
    if price > ma20 > ma50:
        s += 2
    elif price > ma50:
        s += 1
    else:
        s -= 1
    if breakout:
        s += 2
    if 50 <= r <= 70:
        s += 1
    if r > 75:
        s -= 1
    if vr >= 1.3 and chg1 > 0:
        s += 1
    return {
        "sym": sym, "price": price, "ma20": ma20, "ma50": ma50, "rsi": r, "atr": a,
        "vr": vr, "chg1": chg1, "breakout": breakout, "score": s,
    }


def stock_daily(state):
    scfg = CFG["stocks"]
    results, failed = [], []
    for sym in scfg["watchlist"]:
        d = vn_history(sym)
        time.sleep(scfg["sleep_sec"])
        if not d:
            failed.append(sym)
            continue
        a = analyze_stock(sym, d)
        if a:
            results.append(a)
    out = [f"📊 {now_ict():%d/%m/%Y} | TỔNG KẾT CHỨNG KHOÁN VN (khung ngày)"]
    try:
        idx = vn_history("VNINDEX")
        if idx:
            p, m20, m50 = idx["c"][-1], sma(idx["c"], 20), sma(idx["c"], 50)
            out.append(
                f"VN-Index {p:,.2f} ({(p / idx['c'][-2] - 1) * 100:+.2f}%) | "
                f"xu hướng {trend_text(p, m20, m50)} | RSI {rsi(idx['c']):.0f}"
            )
    except Exception as e:  # noqa: BLE001
        print("VN-Index lỗi:", e)
    if not results:
        out.append("Không lấy được dữ liệu cổ phiếu (nguồn có thể đang chặn hoặc lỗi).")
        send("\n".join(out))
        return
    picks = sorted((r for r in results if r["score"] >= 3), key=lambda r: r["score"], reverse=True)
    picks = picks[: scfg["picks"]]
    weak = [r for r in results if r["price"] < r["ma20"] < r["ma50"] and (r["chg1"] <= -2 or r["rsi"] < 30)]
    out.append("\nĐáng theo dõi (xu hướng tăng, ưu tiên mã có tín hiệu rõ):")
    for r in picks:
        tag = " | BREAKOUT kèm volume" if r["breakout"] else ""
        out.append(
            f"🟢 {r['sym']} | {vnd(r['price'])} ({r['chg1']:+.1f}%) | RSI {r['rsi']:.0f} | "
            f"vol x{r['vr']:.1f}{tag}\n"
            f"   Kịch bản vô hiệu nếu đóng cửa dưới ~{vnd(r['price'] - 2 * r['atr'])} "
            f"(≈{2 * r['atr'] / r['price'] * 100:.1f}%)"
        )
    if not picks:
        out.append("   (hôm nay không có mã đủ tín hiệu mạnh)")
    out.append("\nYếu / cần thận trọng:")
    for r in weak[:5]:
        out.append(f"🔴 {r['sym']} | {vnd(r['price'])} ({r['chg1']:+.1f}%) | dưới MA20 & MA50 | RSI {r['rsi']:.0f}")
    if not weak:
        out.append("   (không có)")
    comment = ai(
        "Dựa trên dữ liệu kỹ thuật dưới đây, viết 3-4 câu tiếng Việt nhận định thị trường "
        "chứng khoán Việt Nam hôm nay và rủi ro cần lưu ý. Không khuyên mua/bán cụ thể, "
        "không bịa tin tức.\n\n"
        + "\n".join(f"{r['sym']}: {r['chg1']:+.1f}% RSI {r['rsi']:.0f} điểm {r['score']}" for r in results)
    )
    if comment:
        out.append(f"\n🤖 Nhận định (AI, có thể sai):\n{comment}")
    if failed:
        out.append(f"\n(Không lấy được dữ liệu: {', '.join(failed)})")
    out.append("\nLưu ý: cổ phiếu VN T+2, biên độ ±7% (HOSE); nên kiểm tra tin doanh nghiệp trước khi mua.")
    out.append(DISCLAIMER)
    send("\n".join(out))


# ----------------------------------------------------------------- main
def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "alerts"
    state = load_state()
    jobs = {
        "alerts": [crypto_alerts, news_alerts],
        "crypto-daily": [crypto_daily],
        "stock-daily": [stock_daily],
    }
    errors = 0
    if mode == "test":
        print(f"Token: {'có' if TG_TOKEN else 'THIẾU'} | Chat ID: {'có' if TG_CHAT else 'THIẾU'}")
        ok = send(
            "✅ Bot hoạt động! Kết nối Telegram thành công.\n"
            f"Giờ máy chủ (VN): {now_ict():%H:%M %d/%m/%Y}\n"
            f"AI (Gemini): {'đã bật' if GEMINI_KEY else 'chưa bật (không bắt buộc)'}"
        )
        if not ok:
            errors += 1
    elif mode in jobs:
        for job in jobs[mode]:
            try:
                job(state)
            except BaseException:  # noqa: BLE001
                errors += 1
                traceback.print_exc()
    else:
        print("Chế độ không hợp lệ:", mode)
        sys.exit(2)
    save_state(state)
    if errors:
        sys.exit(1)


if __name__ == "__main__":
    main()
