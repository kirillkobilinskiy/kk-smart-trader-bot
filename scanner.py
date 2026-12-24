"""KK Smart Trader — бот-сканер v2 (запуск кожні 30 хвилин; кожні 5 — якщо репозиторій публічний).

Для 10 ліквідних монет (coins.json) на ТФ 15хв, 1г, 4г, щойно закривається свічка:
  • новий сигнал індикатора (режим Trade Soul: вхід, AVG, стоп, TP1–TP4) — ОКРЕМЕ повідомлення в стовпчик;
  • на 4г додатково сигнал «Тренд + цілі 4г» (вхід, стоп, TP 2/4/6R, 25% трейлінг) — найкраща стратегія за бектестом;
  • коли угода по сигналу закрилась — ВІДПОВІДЬ на те саме повідомлення з результатом (або «недійсний»).
Секрет: TG_TOKEN (чат бот знаходить сам). Дані: Bitunix (біржа, на якій торгує власник).
Аналіз на запит: напиши боту BTC або ETH (/btc, /eth) — відповідь при наступному запуску (до ~6 хв).
"""
import gzip, json, os, sys, time, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor

import kkstrat as K
import kkts

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, "cache")
STATE = os.path.join(CACHE, "state.json")
COINS = json.load(open(os.path.join(HERE, "coins.json")))
TFS = ["15m", "1H", "4H"]   # 5хв прибрано: і на історії, і наживо найгірший результат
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


SRC = "bitunix"
SYM = {"PEPE": "1000PEPE", "FLOKI": "1000FLOKI"}   # як монета називається на Bitunix
BX_IV = {"5m": "5m", "15m": "15m", "1H": "1h", "4H": "4h"}


def bx_klines(sym, tf, end=None):
    """Закриті свічки Bitunix (біржа віддає лише закриті), найновіші першими, до 200 шт."""
    u = f"https://fapi.bitunix.com/api/v1/futures/market/kline?symbol={sym}USDT&interval={BX_IV[tf]}&limit=200"
    if end:
        u += f"&endTime={end}"
    j = http_json(u)
    if not j or j.get("code") != 0:
        return None
    return [[int(r["time"]), float(r["high"]), float(r["low"]), float(r["close"])] for r in j["data"]]


def load_series(coin, tf):
    """Кеш останніх 3000 закритих свічок Bitunix; доповнюємо лише нові."""
    fn = os.path.join(CACHE, f"bx_{coin}_{tf}.json.gz")
    sym = SYM.get(coin, coin)
    rows = {}
    if os.path.exists(fn):
        try:
            rows = {r[0]: r for r in json.load(gzip.open(fn, "rt"))}
        except Exception:
            rows = {}
    now = int(time.time() * 1000)
    stale = not rows or max(rows) < now - 150 * TF_MS[tf]
    if len(rows) < BARS - 50 or stale:
        rows = {} if stale else rows
        end = None
        while len(rows) < BARS + 20:
            d = bx_klines(sym, tf, end)
            if not d:
                break
            for r in d:
                rows[r[0]] = r
            oldest = min(r[0] for r in d)
            if len(d) < 200 or (end is not None and oldest >= end):
                break
            end = oldest
            time.sleep(0.1)
    else:
        for r in bx_klines(sym, tf) or []:
            rows[r[0]] = r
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
    return f"https://www.tradingview.com/chart/?symbol=BITUNIX:{SYM.get(coin, coin)}USDT.P&interval={TF_TV[tf]}"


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


def msg_ts(coin, tf, op, st, hs, last_c, glob=None):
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
              glob_line(glob),
              f"Цей графік: {status(st)}",
              f"Обсяг при ризику {RISK_PCT:g}%: ~{RISK_PCT / pct(op['stp'], op['e']) * 100:.0f}% депозиту",
              tv(coin, tf)]
    return "\n".join(lines)


def glob_line(g):
    if not g:
        return "Глобально: —"
    tw = lambda v: "▲" if v == 1 else "▼" if v == -1 else "нейтр."
    return f"Глобально: 1Д {tw(g.get('d1', 0))} · 4г {tw(g.get('g4', 0))}"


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


def kyiv(ms):
    try:
        from zoneinfo import ZoneInfo
        import datetime as dt
        return dt.datetime.fromtimestamp(ms / 1000, ZoneInfo("Europe/Kyiv")).strftime("%d.%m %H:%M")
    except Exception:
        return time.strftime("%d.%m %H:%M", time.gmtime(ms / 1000 + 7200))


def trend_word(hs):
    return "▲ вгору" if hs == 1 else "▼ вниз" if hs == -1 else "нейтрально"


def tf_block(coin, tf, r):
    """Стан індикатора (Trade Soul) на одному ТФ — у стовпчик."""
    lines = [f"— {TF_TXT[tf]} · старший ТФ {HTF_TXT[tf]}: {trend_word(r['hs'])}"]
    op = r["op"]
    if op:
        d = op["d"]; k = op["reached"]; cap = op.get("cap", 4)
        lines.append(("▲ LONG" if d == 1 else "▼ SHORT") + f" діє з {kyiv(op['t0'])}")
        lines.append(f"Вхід: {fmt(op['e'])}")
        lines.append(f"AVG: {fmt(op['avg'])}" + (" (набрано)" if op.get("avg_filled") else " (скасовано)" if k >= 1 else ""))
        be = abs(op["stp_now"] - op["stp"]) > 1e-12
        lines.append(f"Стоп: {fmt(op['stp_now'])}" + (" (беззбиток)" if be else ""))
        for i, p in enumerate(op["tps"][:cap]):
            lines.append(f"TP{i + 1}: {fmt(p)}" + (" ✓" if i < k else ""))
    else:
        lines.append("Угоди немає — чекати сигнал")
        if r["trades"]:
            x = r["trades"][-1]
            res = {1: "стоп" if x["reached"] == 0 else f"беззбиток після TP{x['reached']}", 2: f"TP{x['reached']} ✓",
                   3: "закрито протилежним сигналом", 4: "закрито ВІДБОЄМ"}.get(x["reason"], "закрито")
            lines.append(f"Останній: {'▲ LONG' if x['d'] == 1 else '▼ SHORT'} {kyiv(x['t0'])} → {res}, {x['Rf']:+.2f}R")
    lines.append(f"Історія: {status(r['st'])}")
    return "\n".join(lines)


def trend_block(r):
    tr, p = r["trend"]
    lines = ["— 4г · Тренд + цілі"]
    if p:
        d = p["d"]; k = p["k"]
        lines.append(("▲ LONG" if d == 1 else "▼ SHORT") + f" діє з {kyiv(p['t0'])}")
        lines.append(f"Вхід: {fmt(p['e'])}")
        lines.append(f"Стоп зараз: {fmt(p['next_stp'])}" + (" (беззбиток/трейлінг)" if k >= 1 else ""))
        for i, x in enumerate(p["tps"]):
            lines.append(f"TP{i + 1}: {fmt(x)}" + (" ✓" if i < k else "") + "  — 25%")
        lines.append("Решта 25% — трейлінг")
    else:
        lines.append("Угоди немає — чекати сигнал")
    return "\n".join(lines)


def msg_analysis(coin, res):
    c15 = res["15m"]["c"][-1]
    g = {"g4": res["1H"].get("g4now", 0), "d1": res["4H"].get("d1now", 0)}
    parts = [f"📊 {coin} · аналіз на {kyiv(int(time.time() * 1000))} (Київ) · Bitunix", f"Ціна (закриття 15хв): {fmt(c15)}",
             glob_line(g), "Сигнали 15хв/1г бот шле лише в бік тренду 4г.", ""]
    for tf in TFS:
        parts.append(tf_block(coin, tf, res[tf])); parts.append("")
    parts.append(trend_block(res["4H"])); parts.append("")
    parts.append("Графік: " + tv(coin, "1H"))
    parts.append("Не фінансова порада: стан індикатора на закритих свічках.")
    return "\n".join(parts)


WANT = {"BTC": ("btc", "біт", "бит", "bitcoin"), "ETH": ("eth", "ефір", "эфир", "ether")}


def handle_requests(state, results):
    """Запити в чаті: BTC / ETH → аналіз на цей момент (відповіддю на повідомлення)."""
    if state.get("cmds") != 2:
        tg("setMyCommands", commands=json.dumps([{"command": "btc", "description": "Аналіз BTC зараз"},
                                                 {"command": "eth", "description": "Аналіз ETH зараз"}]))
        state["cmds"] = 2
    j = tg("getUpdates", offset=state.get("upd", 0), timeout=0) or {}
    done = {}
    for u in j.get("result", []):
        state["upd"] = u["update_id"] + 1
        m = u.get("message") or {}
        if str(m.get("chat", {}).get("id")) != str(CHAT) or not m.get("text"):
            continue
        txt = m["text"].lower()
        if txt.startswith("/start"):
            continue
        coin = next((k for k, ws in WANT.items() if any(w in txt for w in ws)), None)
        if not coin:
            send("Аналіз на запит є для BTC і ETH — напиши /btc або /eth.", reply_to=m["message_id"])
            continue
        if coin not in done:
            res = {}
            for tf in TFS:
                r = results.get((coin, tf)) or analyse((coin, tf))[1]
                if not r:
                    break
                res[tf] = r
            done[coin] = msg_analysis(coin, res) if len(res) == len(TFS) else f"Не вдалося отримати дані {coin} з Bitunix, спробуй ще раз за 5 хв."
        send(done[coin], reply_to=m["message_id"])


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
        g4 = kkts.htf_state(t, h, l, c, 4 * 3_600_000)   # глобальний тренд 4г (закриті свічки)
        res["g4now"] = g4[-1]
        res["op_ok"] = bool(op) and (tf == "4H" or g4[op["i0"]] == op["d"])   # 15хв/1г — лише за трендом 4г
        if tf in ("1H", "4H"):
            res["d1now"] = kkts.htf_state(t, h, l, c, 86_400_000)[-1]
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
    if state.get("ver") != 3 and state.get("seen"):
        drop = [sid for sid, i in opened.items() if i["key"].split("|")[0] not in COINS or i["key"].split("|")[1] not in TFS]
        for sid in drop:
            opened.pop(sid)
        if tok:
            send("🔧 Бот оновлено:\n"
                 f"• монети: {', '.join(COINS)} — найліквідніші на Bitunix, без різких «прострілів»;\n"
                 "• 5хв прибрано (за 2 доби наживо −60R на 233 сигналах, на історії теж мінус);\n"
                 "• сигнали 15хв і 1г — лише в бік глобального тренду 4г;\n"
                 "• у кожному сигналі рядок «Глобально: 1Д · 4г»;\n"
                 "• 🌍 окреме повідомлення, коли в BTC чи ETH розвертається тренд 4г або 1Д;\n"
                 f"• результати {len(drop)} сигналів по прибраних монетах/5хв більше не відстежуються.")
        state["ver"] = 3
    if state.get("src") != SRC:
        if opened and tok:
            send(f"Бот переведено на ціни Bitunix. Результати {len(opened)} попередніх сигналів (рахувались за OKX) більше не відстежуються — нові сигнали і їх результати йдуть уже за Bitunix.")
        opened.clear()
        state["src"] = SRC
    now = int(time.time() * 1000)
    due = [(c, tf) for c in COINS for tf in TFS if now - 2 * TF_MS[tf] - 20_000 >= seen.get(f"{c}|{tf}", 0)]
    with ThreadPoolExecutor(max_workers=6) as ex:
        results = dict(ex.map(analyse, due))
    new_msgs = 0
    glob = state.setdefault("glob", {})
    for (coin, tf), r in results.items():
        if not r:
            continue
        g = glob.setdefault(coin, {})
        old = dict(g)
        if tf == "1H":
            g["g4"] = r["g4now"]
        if tf == "4H":
            g["d1"] = r["d1now"]
        if coin in ("BTC", "ETH") and not first:
            for k, name in (("d1", "1Д"), ("g4", "4г")):
                if k in old and k in g and g[k] != old[k]:
                    send(f"🌍 {coin} · глобальний тренд {name}: {trend_word(g[k])} (був {trend_word(old[k])})\n"
                         f"{glob_line(g)}\n{tv(coin, '4H')}")
                    new_msgs += 1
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
        if op and op["t0"] > last_seen and not first and r.get("op_ok"):
            mid = send(msg_ts(coin, tf, op, r["st"], r["hs"], r["c"][-1], glob.get(coin)))
            opened[f"ts|{sk}|{op['t0']}"] = {"msg": mid, "key": sk, "t0": op["t0"], "kind": "ts"}
            new_msgs += 1
        if tf == "4H":
            p = r["trend"][1]
            if p and p["t0"] > last_seen and not first:
                mid = send(msg_trend(coin, p, r["c"][-1]))
                opened[f"tr|{sk}|{p['t0']}"] = {"msg": mid, "key": sk, "t0": p["t0"], "kind": "trend"}
                new_msgs += 1
        seen[sk] = r["t"][-1]
    if tok and not first:
        try:
            handle_requests(state, results)
        except Exception as e:
            print("запити:", repr(e), file=sys.stderr)
    if first:
        send(f"KK Smart Trader v2 запущено: {len(COINS)} монет, ТФ 15хв · 1г · 4г, перевірка кожні 5 хвилин.\n"
             "Кожен новий сигнал — окремим повідомленням (вхід, AVG, стоп, TP1–TP4).\n"
             "Результат — відповіддю на це ж повідомлення.")
    for sid, info in list(opened.items()):
        if now - info["t0"] > 30 * 86_400_000:
            opened.pop(sid)
    json.dump(state, open(STATE, "w"))
    print(f"оброблено серій {len(results)}, нових сигналів {new_msgs}, відкритих {len(opened)}")


if __name__ == "__main__":
    main()
