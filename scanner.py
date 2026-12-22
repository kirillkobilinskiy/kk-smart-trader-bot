"""KK Smart Trader — бот-сканер (запуск кожні 4 години, через 2 хв після закриття 4г-свічки).

Що надсилає в Telegram (лише нове з минулого запуску):
  • нові сигнали «Тренд 4г» (топ-5, якщо їх більше) — вхід, стоп, розмір позиції під ризик 1%;
  • закриття угод (стоп / протилежний сигнал) з результатом;
  • зони: ціна торкнулась денного ордерблоку; підтвердження реакції — план входу (експериментально);
  • раз на добу (о 06:02 за Києвом) — зведення відкритих угод зі стопами на сьогодні.
Змінні середовища: TG_TOKEN (обовʼязково), TG_CHAT (необовʼязково — бот сам знайде чат, де йому написали /start). Без токена — пробний режим.
Дані: публічне API OKX (ф'ючерси USDT-SWAP; Bybit блокує американські сервери GitHub, ціни ті самі).
"""
import json, math, os, sys, time, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor

import kkstrat as K

HERE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(HERE, "state.json")
COINS = json.load(open(os.path.join(HERE, "coins.json")))
STATS = json.load(open(os.path.join(HERE, "coin_stats.json")))
RISK_PCT = 1.0      # ризик на угоду, % депозиту — для підказки розміру позиції
BARS = 900          # ~150 днів 4г-історії: вистачає для денного фільтра й зон
H4 = 4 * 3600_000
UA = {"User-Agent": "Mozilla/5.0 (kk-smart-trader-bot)"}


def http_json(url, tries=5):
    for k in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=20) as r:
                j = json.load(r)
            if j.get("code") == "0":
                return j["data"]
            time.sleep(1.5)
        except Exception:
            time.sleep(1 + k)
    return None


def candles(coin):
    inst = f"{coin}-USDT-SWAP"
    rows, after = [], ""
    while len(rows) < BARS:
        d = http_json(f"https://www.okx.com/api/v5/market/history-candles?instId={inst}&bar=4H&limit=100" + (f"&after={after}" if after else ""))
        if not d:
            break
        rows += d
        after = d[-1][0]
        if len(d) < 100:
            break
        time.sleep(0.12)
    rows = {int(r[0]): r for r in rows if r[8] == "1"}  # лише закриті свічки
    ks = sorted(rows)
    return ([k for k in ks], [float(rows[k][2]) for k in ks], [float(rows[k][3]) for k in ks], [float(rows[k][4]) for k in ks])


def fmt(x):
    if x >= 1000: return f"{x:,.1f}".replace(",", " ")
    if x >= 1: return f"{x:.3f}"
    return f"{x:.6g}"


def kyiv(ts):
    return time.strftime("%d.%m %H:%M", time.gmtime(ts / 1000 + 2 * 3600))  # Київ, зимовий час UTC+2


def tv(coin):
    return f"https://www.tradingview.com/chart/?symbol=BYBIT:{coin}USDT.P&interval=240"


def score(coin):
    s = STATS.get(coin, {"n": 0, "Rf": 0})
    return s["n"] * s["Rf"] / (s["n"] + 20)  # історія монети зі «стисканням» малих вибірок


CHAT = None  # chat id: зі змінної TG_CHAT або визначається сам (хто першим написав боту /start)


def find_chat(tok):
    try:
        with urllib.request.urlopen(f"https://api.telegram.org/bot{tok.strip()}/getUpdates", timeout=20) as r:
            j = json.load(r)
        upd = j.get("result", [])
        print(f"getUpdates: ok={j.get('ok')}, оновлень {len(upd)}")
        for u in reversed(upd):
            m = u.get("message") or u.get("my_chat_member") or {}
            if m.get("chat", {}).get("id"):
                return str(m["chat"]["id"])
    except Exception as e:
        print("getUpdates:", repr(e), file=sys.stderr)
    return None


def send(text):
    tok, chat = (os.environ.get("TG_TOKEN") or "").strip(), CHAT
    if not tok or not chat:
        print("──── [пробний режим] ────\n" + text + "\n")
        return
    for part in [text[i:i + 3900] for i in range(0, len(text), 3900)]:
        data = urllib.parse.urlencode({"chat_id": chat, "text": part, "disable_web_page_preview": "true"}).encode()
        urllib.request.urlopen(urllib.request.Request(f"https://api.telegram.org/bot{tok}/sendMessage", data=data), timeout=20)


def analyse(coin):
    try:
        t, h, l, c = candles(coin)
        if len(c) < 400:
            return coin, None
        trades, pos = K.trend_strategy(t, h, l, c)
        zev = K.zone_events(t, h, l, c)
        return coin, {"t": t, "c": c, "trades": trades, "pos": pos, "zones": zev}
    except Exception as e:
        print("помилка", coin, repr(e), file=sys.stderr)
        return coin, None


def main():
    global CHAT
    state = json.load(open(STATE)) if os.path.exists(STATE) else {}
    tok = (os.environ.get("TG_TOKEN") or "").strip()
    if tok:
        CHAT = os.environ.get("TG_CHAT") or state.get("chat") or find_chat(tok)
        if not CHAT:
            print("Боту ще ніхто не написав /start — пропускаю запуск"); return
        state["chat"] = CHAT
    elif os.environ.get("GITHUB_ACTIONS"):
        print("TG_TOKEN ще не заданий — пропускаю запуск, стан не змінюю"); return
    last = state.get("last_ts", 0)          # остання оброблена 4г-свічка
    first_run = last == 0
    with ThreadPoolExecutor(max_workers=4) as ex:
        res = dict(ex.map(analyse, COINS))
    newest = max((r["t"][-1] for r in res.values() if r), default=last)
    if newest <= last and "--force" not in sys.argv:
        print("нових закритих свічок немає"); return

    new_sig, exits, touches, confirms, opened = [], [], [], [], []
    for coin, r in res.items():
        if not r:
            continue
        for tr in r["trades"]:
            if tr["t1"] > last and not first_run:
                exits.append((coin, tr))
        p = r["pos"]
        if p:
            opened.append((coin, p, r["c"][-1]))
            if p["t0"] > last and not first_run:
                new_sig.append((coin, p, r["c"][-1]))
        for e in r["zones"]:
            if e["t"] > last and not first_run:
                (confirms if e["type"] == "confirm" else touches).append((coin, e))

    msgs = []
    if first_run:
        msgs.append("KK Smart Trader бот запущено. Монет: %d. Стратегія «Тренд 4г» (бектест 3 роки, 40 монет: +0.19R на угоду після комісії) + сповіщення по денних зонах." % len(COINS))
    if new_sig:
        new_sig.sort(key=lambda x: -score(x[0]))
        lines = ["НОВІ СИГНАЛИ — Тренд 4г (топ-%d з %d)" % (min(5, len(new_sig)), len(new_sig))]
        for coin, p, last_c in new_sig[:5]:
            d = "▲ LONG" if p["d"] == 1 else "▼ SHORT"
            dist = abs(p["e"] - p["stp0"]) / p["e"] * 100
            size = RISK_PCT / dist * 100
            s = STATS.get(coin, {})
            lines.append(f"\n{d} {coin}  (свічка {kyiv(p['t0'])})\nВхід ≈ {fmt(p['e'])} (зараз {fmt(last_c)})\nСтоп {fmt(p['stp0'])} (відстань {dist:.2f}%), далі тягнути за лінією Supertrend\n"
                         f"Цілі немає — тримати, поки не вибʼє трейлінг-стоп\nОбсяг позиції при ризику {RISK_PCT:g}% депозиту: ~{size:.0f}% депозиту (з плечем маржа менша, ризик той самий)\n"
                         f"Історія монети за 3 роки: угод {s.get('n', 0)}, у середньому {s.get('Rf', 0):+.2f}R\n{tv(coin)}")
        msgs.append("\n".join(lines))
    if exits:
        lines = ["ЗАКРИТО"]
        for coin, tr in exits:
            pct = (tr["x"] - tr["e"]) / tr["e"] * 100 * tr["d"]
            lines.append(f"{'▲' if tr['d'] == 1 else '▼'} {coin}: {tr['why']} {fmt(tr['x'])} → {tr['Rf']:+.2f}R після комісії ({pct:+.2f}% ціни)")
        msgs.append("\n".join(lines))
    if confirms:
        lines = ["ЗОНА: ПІДТВЕРДЖЕННЯ РЕАКЦІЇ (експериментально, бектест ≈ +0.09R)"]
        for coin, e in confirms:
            dist = abs(e["e"] - e["stp"]) / e["e"] * 100
            lines.append(f"\n{'▲ LONG' if e['d'] == 1 else '▼ SHORT'} {coin} від денного ордерблоку {fmt(e['bot'])}–{fmt(e['top'])}\nВхід ≈ {fmt(e['e'])}, стоп {fmt(e['stp'])} (відстань {dist:.2f}%), ціль {fmt(e['tp'])} (3R)\n{tv(coin)}")
        msgs.append("\n".join(lines))
    if touches:
        lines = ["ЗОНА: ціна зайшла в денний ордерблок — чекати реакцію (злом локальної структури на 4г), лімітку наосліп не ставити"]
        for coin, e in touches:
            if e["type"] == "touch":
                lines.append(f"{'▲ попит' if e['d'] == 1 else '▼ пропозиція'} {coin}: {fmt(e['bot'])}–{fmt(e['top'])}")
            else:
                lines.append(f"✕ {coin}: зону {fmt(e['bot'])}–{fmt(e['top'])} пробито — сценарій скасовано")
        msgs.append("\n".join(lines))
    # щоденне зведення о 06:02 Київ — після свічки, що закрилась о 04:00 UTC
    if first_run or (time.gmtime(newest / 1000 + H4 / 1000).tm_hour == 4 and newest > last):
        if opened:
            lines = [f"ВІДКРИТІ УГОДИ — Тренд 4г ({len(opened)})"]
            for coin, p, cl in sorted(opened, key=lambda x: -x[1]["R_now"]):
                lines.append(f"{'▲' if p['d'] == 1 else '▼'} {coin}: вхід {fmt(p['e'])} ({kyiv(p['t0'])}), зараз {fmt(cl)} ({p['R_now']:+.1f}R), стоп {fmt(p['next_stp'])}")
            msgs.append("\n".join(lines))
    for m in msgs:
        send(m)
    state["last_ts"] = newest
    json.dump(state, open(STATE, "w"))
    print(f"готово: сигналів {len(new_sig)}, закрито {len(exits)}, зон {len(touches)}/{len(confirms)}, відкрито {len(opened)}")


if __name__ == "__main__":
    main()
