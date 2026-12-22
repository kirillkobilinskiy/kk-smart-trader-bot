"""KK Smart Trader — стратегії для бота (без зовнішніх бібліотек).

1) «Тренд 4г»: сигнал Supertrend(3, ATR14) + EMA50, лише за денним трендом (Supertrend(3,10) і EMA50 на 1Д згодні),
   вхід 100% по закриттю 4г-свічки, стартовий стоп 2 ATR, далі трейлінг по лінії Supertrend, вихід — стоп або
   протилежний сигнал. Бектест 40 монет, 3 роки: +0.19 R на угоду після комісії 0.11%.
2) «Зона»: ордерблок денного ТФ (після злому структури) -> торкання -> підтвердження (злом локальної структури на 4г)
   -> план: вхід по закриттю, стоп за мінімумом/максимумом після торкання - 0.3 ATR, ціль 3R. Експериментально.
Усі розрахунки лише по закритих свічках, без заглядання в майбутнє.
"""
import math

NAN = float("nan")
DAY = 86_400_000


def isnan(x):
    return x != x


def rma(src, n):
    out = [NAN] * len(src); s = NAN; acc = []
    for i, x in enumerate(src):
        if isnan(s):
            acc.append(x)
            if len(acc) >= n:
                s = sum(acc[-n:]) / n
        else:
            s = (x + (n - 1) * s) / n
        out[i] = s
    return out


def atr_f(h, l, c, n):
    tr = [h[0] - l[0]] + [max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])) for i in range(1, len(c))]
    return rma(tr, n)


def ema(src, n):
    out = [NAN] * len(src); a = 2 / (n + 1); s = NAN
    for i in range(len(src)):
        if isnan(s):
            if i >= n - 1:
                s = sum(src[i - n + 1:i + 1]) / n
        else:
            s = a * src[i] + (1 - a) * s
        out[i] = s
    return out


def supertrend(h, l, c, factor, n):
    """Як ta.supertrend у TradingView: напрямок (-1 вгору, 1 вниз) і лінія."""
    at = atr_f(h, l, c, n)
    N = len(c); dirs = [1] * N; line = [NAN] * N
    st_prev = lo_prev = up_prev = NAN
    for i in range(N):
        hl2 = (h[i] + l[i]) / 2
        up = hl2 + factor * at[i]; lo = hl2 - factor * at[i]
        plo = 0.0 if isnan(lo_prev) else lo_prev
        pup = 0.0 if isnan(up_prev) else up_prev
        if i > 0:
            if not (lo > plo or c[i - 1] < plo):
                lo = plo
            if not (up < pup or c[i - 1] > pup):
                up = pup
        if i == 0 or isnan(at[i - 1]):
            d = 1
        elif st_prev == pup:
            d = -1 if c[i] > up else 1
        else:
            d = 1 if c[i] < lo else -1
        st = lo if d == -1 else up
        dirs[i] = d; line[i] = st
        st_prev, lo_prev, up_prev = st, lo, up
    return dirs, line, at


def resample(t, h, l, c, step):
    keys, H, L, C, first = [], [], [], [], []
    for i in range(len(t)):
        k = t[i] // step
        if not keys or keys[-1] != k:
            keys.append(k); H.append(h[i]); L.append(l[i]); C.append(c[i]); first.append(i)
        else:
            H[-1] = max(H[-1], h[i]); L[-1] = min(L[-1], l[i]); C[-1] = c[i]
    idx = []
    j = 0
    for i in range(len(t)):
        while j + 1 < len(first) and first[j + 1] <= i:
            j += 1
        idx.append(j)
    return H, L, C, first, idx


def daily_state(t, h, l, c):
    """Для кожної 4г-свічки — стан денного тренду за ПОПЕРЕДНЬОЮ закритою денною свічкою: 1 / -1 / 0."""
    H, L, C, first, idx = resample(t, h, l, c, DAY)
    hd, _, _ = supertrend(H, L, C, 3.0, 10)
    he = ema(C, 50)
    out = []
    for i in range(len(t)):
        j = idx[i] - 1
        if j < 0 or isnan(he[j]):
            out.append(0); continue
        out.append(1 if (hd[j] < 0 and C[j] > he[j]) else (-1 if (hd[j] > 0 and C[j] < he[j]) else 0))
    return out


def tp_price(e, d, rr, k):
    """Ціль k (1..3) режиму «Тренд + цілі»: 2R·k у лог-шкалі, як в індикаторі."""
    return e * math.exp(d * 2.0 * k * rr / e)


def trend_strategy(t, h, l, c, fee_rt=0.11, factor=3.0, atr_len=14, ma_len=50, risk_atr=2.0, targets=True):
    """«Тренд + цілі»: вхід 100%, стоп 2 ATR, TP1–TP3 на 2R/4R/6R по 25%, після TP1 стоп у беззбиток,
    останні 25% — трейлінг по лінії Supertrend. targets=False — чистий трейлінг.
    Повертає (trades, open_pos)."""
    dirs, line, atr = supertrend(h, l, c, factor, atr_len)
    ma = ema(c, ma_len)
    ds = daily_state(t, h, l, c)
    fee = fee_rt / 100
    ntp = 3 if targets else 0
    trades = []; pos = None

    def close(i, x, why):
        R = pos["real"] + pos["rem"] * (x - pos["e"]) * pos["d"] / pos["r"]
        trades.append({**pos, "i1": i, "t1": t[i], "x": x, "why": why, "R": R, "Rf": R - fee * pos["e"] / pos["r"]})

    for i in range(1, len(c)):
        if pos is not None and i > pos["i0"]:
            d = pos["d"]
            s = line[i - 1]
            pos["stp"] = max(pos["stp"], s) if d == 1 else min(pos["stp"], s)
            if (l[i] <= pos["stp"]) if d == 1 else (h[i] >= pos["stp"]):
                close(i, pos["stp"], "стоп" if pos["k"] == 0 else ("трейлінг-стоп" if pos["k"] == 3 else f"беззбиток/трейлінг після TP{pos['k']}"))
                pos = None
            else:
                while pos["k"] < ntp:
                    px = tp_price(pos["e"], d, pos["rr"], pos["k"] + 1)
                    if not ((h[i] >= px) if d == 1 else (l[i] <= px)):
                        break
                    pos["real"] += 0.25 * (px - pos["e"]) * d / pos["r"]
                    pos["rem"] -= 0.25
                    pos["k"] += 1
                    if pos["k"] == 1:
                        pos["stp"] = max(pos["stp"], pos["e"]) if d == 1 else min(pos["stp"], pos["e"])
        if isnan(ma[i]) or isnan(atr[i]):
            continue
        b = dirs[i] < 0 and dirs[i - 1] > 0 and c[i] > ma[i] and ds[i] == 1
        s = dirs[i] > 0 and dirs[i - 1] < 0 and c[i] < ma[i] and ds[i] == -1
        if b or s:
            if pos is not None:
                close(i, c[i], "протилежний сигнал")
            d = 1 if b else -1
            r_abs = atr[i] * risk_atr
            stp = c[i] * math.exp(-d * r_abs / c[i])
            pos = {"i0": i, "t0": t[i], "d": d, "e": c[i], "stp": stp, "stp0": stp, "r": abs(c[i] - stp),
                   "rr": r_abs, "k": 0, "real": 0.0, "rem": 1.0,
                   "tps": [tp_price(c[i], d, r_abs, k) for k in range(1, ntp + 1)]}
    if pos is not None:
        # стоп на наступну свічку = з урахуванням лінії Supertrend останньої закритої свічки
        d = pos["d"]
        pos["next_stp"] = max(pos["stp"], line[-1]) if d == 1 else min(pos["stp"], line[-1])
        pos["R_now"] = pos["real"] + pos["rem"] * (c[-1] - pos["e"]) * d / pos["r"]
    return trades, pos


def _pivots(H, L, p):
    N = len(H); ph = [None] * N; pl = [None] * N
    for i in range(2 * p, N):
        j = i - p
        if all(H[j] > H[k] for k in range(j - p, j + p + 1) if k != j):
            ph[i] = (H[j], j)
        if all(L[j] < L[k] for k in range(j - p, j + p + 1) if k != j):
            pl[i] = (L[j], j)
    return ph, pl


def zone_events(t, h, l, c, htf_piv=5, expire=60, int_piv=3, wait=30, tp_r=3.0):
    """Події по денних ордерблоках на 4г-графіку: 'touch' і 'confirm' (з планом угоди)."""
    H, L, C, first, idx = resample(t, h, l, c, DAY)
    ph, pl = _pivots(H, L, htf_piv)
    zones = []
    hi = lo = None; hiLive = loLive = False
    for j in range(len(H)):
        if ph[j]: hi = ph[j]; hiLive = True
        if pl[j]: lo = pl[j]; loLive = True
        if hiLive and C[j] > hi[0]:
            hiLive = False
            a, b = hi[1], j - 1
            if b >= a and j + 1 < len(first):
                k = min(range(a, b + 1), key=lambda x: L[x])
                zones.append({"act": first[j + 1], "d": 1, "top": H[k], "bot": L[k], "born": j})
        if loLive and C[j] < lo[0]:
            loLive = False
            a, b = lo[1], j - 1
            if b >= a and j + 1 < len(first):
                k = max(range(a, b + 1), key=lambda x: H[x])
                zones.append({"act": first[j + 1], "d": -1, "top": H[k], "bot": L[k], "born": j})
    _, _, atr = supertrend(h, l, c, 3.0, 14)
    iph, ipl = _pivots(h, l, int_piv)
    events = []; active = []; zi = 0; ihi = ilo = None
    for i in range(1, len(c)):
        if iph[i]: ihi = iph[i][0]
        if ipl[i]: ilo = ipl[i][0]
        while zi < len(zones) and zones[zi]["act"] <= i:
            active.append({**zones[zi], "st": 0}); zi += 1
        a = atr[i - 1]
        if isnan(a):
            continue
        keep = []
        for z in active:
            if idx[i] - z["born"] > expire:
                continue
            if (c[i] < z["bot"] - 0.5 * a) if z["d"] == 1 else (c[i] > z["top"] + 0.5 * a):
                if z["st"] == 1:
                    events.append({"type": "broken", "i": i, "t": t[i], **z})
                continue
            keep.append(z)
        active = keep
        for z in active:
            d = z["d"]
            if z["st"] == 2:
                continue
            touched = (l[i] <= z["top"]) if d == 1 else (h[i] >= z["bot"])
            if z["st"] == 0 and touched:
                z["st"] = 1; z["ti"] = i; z["ext"] = l[i] if d == 1 else h[i]
                events.append({"type": "touch", "i": i, "t": t[i], **{k: z[k] for k in ("d", "top", "bot")}})
                continue
            if z["st"] == 1:
                z["ext"] = min(z["ext"], l[i]) if d == 1 else max(z["ext"], h[i])
                if i - z["ti"] > wait:
                    z["st"] = 2; continue
                conf = (ihi is not None and c[i] > ihi) if d == 1 else (ilo is not None and c[i] < ilo)
                if conf:
                    e = c[i]; stp = (z["ext"] - 0.3 * a) if d == 1 else (z["ext"] + 0.3 * a)
                    r = abs(e - stp); z["st"] = 2
                    if r > 0:
                        events.append({"type": "confirm", "i": i, "t": t[i], "d": d, "top": z["top"], "bot": z["bot"],
                                       "e": e, "stp": stp, "tp": e + d * tp_r * r})
    return events
