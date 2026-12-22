"""KK Smart Trader — бот-сканер v2 (запуск кожні 30 хвилин; кожні 5 — якщо репозиторій публічний).

Для кожної монети зі списку і кожного ТФ (5хв, 15хв, 1г, 4г), щойно закривається свічка:
  • новий сигнал індикатора (режим Trade Soul: вхід, AVG, стоп, TP1–TP4) — ОКРЕМЕ повідомлення в стовпчик;
  • на 4г додатково сигнал «Тренд + цілі 4г» (вхід, стоп, TP 2/4/6R, 25% трейлінг) — найкраща стратегія за бектестом;
  • коли угода по сигналу закрилась — ВІДПОВІДЬ на те саме повідомлення з результатом (або «недійсний»).
Секрет: TG_TOKEN (чат бот знаходить сам). Дані: OKX (Bybit блокує сервери GitHub у США, ціни ті самі).
"""
import gzip, json, os, sys, time, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor

import kkstrat as K
import kkts

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, "cache")
STATE = os.path.join(CACHE, "state.json")
COINS = json.load(open(os.path.join(HERE, "coins.json")))
TFS = ["5m", "15m", "1H", "4H"]
TF_MS = {"5m": 300_000, "15m": 900_000, "1H": 3_600_000, "4H": 14_400_000}
TF_TXT = {"5m": "5хв", "15m": "15хв", "1H": "1г", "4H": "4г"}
TF_TV = {"5m": "5", "15m": "15", "1H": "60", "4H": "240"}
HTF_TXT = {"5m": "30хв", "15m": "1г", "1H": "4г", "4H": "1Д"}
BARS = 3000
UA = {"User-Agent": "Mozilla/5.0 (kk-smart-trader-bot)"}
RISK_PCT = 1.0
os.makedirs(CACHE, exist_ok=True)


def http_json(url, data=None, tries=4):
    for k in range(tries):
        try:
            req = urllib.request.Request(url, data=data, headers=UA)
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.load(r)
        except Exception:
            time.sleep(1 + k)
    return None


def okx(path):
    j = http_json("https://www.okx.com" + path)
    return j["data"] if j and j.get("code") == "0" else None


def load_series(coin, tf):
    """Кеш останніх 3000 закритих свічок; доповнюємо лише нові."""
    fn = os.path.join(CACHE, f"{coin}_{tf}.json.gz")
    rows = {}
    if os.path.exists(fn):
        try:
            rows = {r[0]: r for r in json.load(gzip.open(fn, "rt"))}
        except Exception:
            rows = {}
    inst = f"{coin}-USDT-SWAP"
    if len(rows) < BARS - 50:
        after = ""
        while len(rows) < BARS + 20:
            d = okx(f"/api/v5/market/history-candles?instId={inst}&bar={tf}&limit=100" + (f"&after={after}" if after else ""))
            if not d:
                break
            for r in d:
                if r[8] == "1":
                    rows[int(r[0])] = [int(r[0]), float(r[2]), float(r[3]), float(r[4])]
            after = d[-1][0]
            if len(d) < 100:
                break
            time.sleep(0.12)
    else:
        d = okx(f"/api/v5/market/candles?instId={inst}&bar={tf}&limit=100") or []
        for r in d:
            if r[8] == "1":
                rows[int(r[0])] = [int(r[0]), float(r[2]), float(r[3]), float(r[4])]
    ks = sorted(rows)[-BARS:]
    out = [rows[k] for k in ks]
    json.dump(out, gzip.open(fn, "wt"))
    return out


def fmt(x):
    if x >= 1000: return f"{x:,.1f}".replace(",", " ")
    if x >= 1: return f"{x:.3f}"
    return f"{x:.6g}"


def pct(a, b):
    return abs(a - b) / b * 100


def tv(coin, tf):
    return f"https://www.tradingview.com/chart/?symbol=BYBIT:{coin}USDT.P&interval={TF_TV[tf]}"


def status(st):
    if st["n"] < 30: return f"мало даних ({st['n']} угод)"
    return ("ПРАЦЮЄ" if st["Rf"] > 0 else "НЕ ТОРГУВАТИ") + f" — {st['n']} угод, {st['Rf']:+.2f}R після комісії"


CHAT = None


def tg(method, **params):
    tok = (os.environ.get("TG_TOKEN") or "").strip()
    if not tok:
        print(f"── [пробний режим] {method} ──\n{params.get('text', '')}\n")
        return {"ok": True, "result": {"message_id": 0}}
    data = urllib.parse.urlencode(params).encode()
    return http_json(f"https://api.telegram.org/bot{tok}/{method}", data=data) or {}


def send(text, reply_to=None):
    p = {"chat_id": CHAT, "text": text, "disable_web_page_preview": "true"}
    if reply_to:
        p["reply_to_message_id"] = reply_to
        p["allow_sending_without_reply"] = "true"
    r = tg("sendMessage", **p)
    time.sleep(0.4)
    return (r.get("result") or {}).get("message_id")


def find_chat():
    tok = (os.environ.get("TG_TOKEN") or "").strip()
    j = http_json(f"https://api.telegram.org/bot{tok}/getUpdates") or {}
    for u in reversed(j.get("result", [])):
        m = u.get("message") or u.get("my_chat_member") or {}
        if m.get("chat", {}).get("id"):
            return str(m["chat"]["id"])
    return None


def msg_ts(coin, tf, op, st, hs, last_c):
    d = op["d"]
    cap = op.get("cap", 4)
    lines = [("▲ LONG" if d == 1 else "▼ SHORT") + f" · {coin} · {TF_TXT[tf]}", "",
             f"Вхід: {fmt(op['e'])}  (зараз {fmt(last_c)})",
             f"AVG (добір 70%): {fmt(op['avg'])}",
             f"Стоп: {fmt(op['stp'])}  ({pct(op['stp'], op['e']):.2f}%)", ""]
    for k, p in enumerate(op["tps"][:cap]):
        lines.append(f"TP{k + 1}: {fmt(p)}  (+{pct(p, op['e']):.2f}%)")
    lines += ["", "Після TP1 стоп у беззбиток. На кожному TP — 25% позиції.",
              f"Старший ТФ {HTF_TXT[tf]}: " + ("▲ тренд" if hs == 1 else "▼ тренд" if hs == -1 else "нейтрально"),
              f"Цей графік: {status(st)}",
              f"Обсяг при ризику {RISK_PCT:g}%: ~{RISK_PCT / pct(op['stp'], op['e']) * 100:.0f}% депозиту",
              tv(coin, tf)]
    return "\n".join(lines)


def msg_trend(coin, p, last_c):
    d = p["d"]
    lines = [("▲ LONG" if d == 1 else "▼ SHORT") + f" · {coin} · 4г · ТРЕНД + ЦІЛІ", "",
             f"Вхід: {fmt(p['e'])}  (зараз {fmt(last_c)})  — 100%, без AVG",
             f"Стоп: {fmt(p['stp0'])}  ({pct(p['stp0'], p['e']):.2f}%)", ""]
    for k, x in enumerate(p["tps"]):
        lines.append(f"TP{k + 1}: {fmt(x)}  (+{pct(x, p['e']):.2f}%)  — 25%")
    lines += ["Решта 25% — трейлінг: стоп за лінією Supertrend", "",
              "Після TP1 стоп у беззбиток.",
              "Бектест: 40 монет, 3 роки, +0.21R на угоду після комісії",
              f"Обсяг при ризику {RISK_PCT:g}%: ~{RISK_PCT / pct(p['stp0'], p['e']) * 100:.0f}% депозиту",
              tv(coin, "4H")]
    return "\n".join(lines)


def msg_result_trend(tr):
    got = tr["k"]
    if tr["why"] == "протилежний сигнал":
        what = "недійсний — протилежний сигнал" + (f" (до цього взято TP{got})" if got else "")
    elif got == 0:
        what = "СТОП" if tr["R"] <= -0.99 else "трейлінг-стоп до TP1"
    elif got == 3:
        what = "TP1–TP3 ✓, решта закрита трейлінгом"
    else:
        what = f"TP{got} ✓, решта закрита в беззбитку/трейлінгом"
    return f"РЕЗУЛЬТАТ: {what} ({fmt(tr['x'])})\n{tr['Rf']:+.2f}R після комісії"


REASON = {3: "недійсний — протилежний сигнал", 4: "недійсний — ВІДБІЙ (старший ТФ розвернувся)"}


def msg_result_ts(tr):
    r = tr["reason"]; got = tr["reached"]
    if r == 1:
        what = "СТОП" if got == 0 else f"беззбиток після TP{got}"
    elif r == 2:
        what = f"TP{got} ✓ — усі цілі взято"
    else:
        what = REASON[r] + (f" (до цього взято TP{got})" if got else "")
    return f"РЕЗУЛЬТАТ: {what}\n{tr['Rf']:+.2f}R після комісії"


def analyse(key):
    coin, tf = key
    try:
        rows = load_series(coin, tf)
        if len(rows) < 600:
            return key, None
        t = [r[0] for r in rows]; h = [r[1] for r in rows]; l = [r[2] for r in rows]; c = [r[3] for r in rows]
        trades, op, st, hs = kkts.analyse(t, h, l, c, tf)
        res = {"t": t, "c": c, "trades": [{**x, "t0": t[x["i0"]]} for x in trades],
               "op": ({**op, "t0": t[op["i0"]]} if op else None), "st": st, "hs": hs}
        if tf == "4H":
            res["trend"] = K.trend_strategy(t, h, l, c)
        return key, res
    except Exception as e:
        print("помилка", key, repr(e), file=sys.stderr)
        return key, None


def main():
    global CHAT
    state = json.load(open(STATE)) if os.path.exists(STATE) else {}
    tok = (os.environ.get("TG_TOKEN") or "").strip()
    if tok:
        CHAT = os.environ.get("TG_CHAT") or state.get("chat") or find_chat()
        if not CHAT:
            print("Боту ще ніхто не написав /start"); return
        state["chat"] = CHAT
    elif os.environ.get("GITHUB_ACTIONS"):
        print("TG_TOKEN не заданий"); return
    first = not state.get("seen")
    seen = state.setdefault("seen", {})      # серія -> час останньої обробленої свічки
    opened = state.setdefault("open", {})    # сигнал -> {msg, key, t0, kind}
    now = int(time.time() * 1000)
    due = [(c, tf) for c in COINS for tf in TFS if now - 2 * TF_MS[tf] - 20_000 >= seen.get(f"{c}|{tf}", 0)]
    with ThreadPoolExecutor(max_workers=6) as ex:
        results = dict(ex.map(analyse, due))
    new_msgs = 0
    for (coin, tf), r in results.items():
        if not r:
            continue
        sk = f"{coin}|{tf}"
        last_seen = seen.get(sk, 0)
        for sid, info in list(opened.items()):
            if info["key"] != sk:
                continue
            if info["kind"] == "ts":
                tr = next((x for x in r["trades"] if x["t0"] == info["t0"]), None)
                if tr:
                    send(msg_result_ts(tr), reply_to=info["msg"]); opened.pop(sid)
            else:
                tr = next((x for x in r["trend"][0] if x["t0"] == info["t0"]), None)
                if tr:
                    send(msg_result_trend(tr), reply_to=info["msg"]); opened.pop(sid)
        op = r["op"]
        if op and op["t0"] > last_seen and not first:
            mid = send(msg_ts(coin, tf, op, r["st"], r["hs"], r["c"][-1]))
            opened[f"ts|{sk}|{op['t0']}"] = {"msg": mid, "key": sk, "t0": op["t0"], "kind": "ts"}
            new_msgs += 1
        if tf == "4H":
            p = r["trend"][1]
            if p and p["t0"] > last_seen and not first:
                mid = send(msg_trend(coin, p, r["c"][-1]))
                opened[f"tr|{sk}|{p['t0']}"] = {"msg": mid, "key": sk, "t0": p["t0"], "kind": "trend"}
                new_msgs += 1
        seen[sk] = r["t"][-1]
    if first:
        send(f"KK Smart Trader v2 запущено: {len(COINS)} монет, ТФ 5хв · 15хв · 1г · 4г, перевірка кожні 30 хвилин.\n"
             "Кожен новий сигнал — окремим повідомленням (вхід, AVG, стоп, TP1–TP4).\n"
             "Результат — відповіддю на це ж повідомлення.")
    for sid, info in list(opened.items()):
        if now - info["t0"] > 30 * 86_400_000:
            opened.pop(sid)
    json.dump(state, open(STATE, "w"))
    print(f"оброблено серій {len(results)}, нових сигналів {new_msgs}, відкритих {len(opened)}")


if __name__ == "__main__":
    main()
