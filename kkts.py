"""Сигнали KK Smart Trader у режимі Trade Soul (як індикатор): Supertrend + EMA50, авто-підбір з 9 варіантів
(без заглядання в майбутнє), фільтр старшого ТФ «Строгий» + відбій, вхід 30% + 70% на AVG, TP1–TP4 по 25%,
стоп у беззбиток після TP1. Розрахунок на останніх 3000 свічках — як TradingView на безкоштовному тарифі.
"""
import math
import kkstrat as K

NAN = float("nan")
FEE_RT = 0.11
ATR_LEN, MA_LEN, RISK, AVG_F, BE, MIN_TR = 14, 50, 1.5, 0.5, 1, 50
HTF_MS = {"5m": 30 * 60_000, "15m": 3600_000, "1H": 4 * 3600_000, "4H": 86_400_000}


def isnan(x):
    return x != x


class Sim:
    def __init__(self):
        self.d = 0; self.isOpen = False; self.bar0 = 0; self.r0 = NAN; self.avgP = NAN; self.stp = NAN
        self.avgEntry = NAN; self.filled = 0.0; self.remain = 0.0; self.pnl = 0.0; self.avgOn = False
        self.reached = 0; self.tps = [NAN] * 4; self.n = 0; self.sumR = 0.0; self.sumFee = 0.0; self.tCap = 4
        self.feeR = 0.0; self.trades = []; self.entry = None

    def step(self, i, h, l, c, buy, sell, rNow, tpS, cap, exitOn, flip, st, keep=False):
        closed = False; reason = 0; d = self.d
        if self.isOpen and i > self.bar0:
            if self.avgOn and (l <= self.avgP if d == 1 else h >= self.avgP):
                self.avgEntry = (self.avgEntry * self.filled + self.avgP * 0.7) / (self.filled + 0.7)
                self.filled += 0.7; self.remain += 0.7; self.avgOn = False
            if (l <= self.stp) if d == 1 else (h >= self.stp):
                self.pnl += self.remain * (self.stp - self.avgEntry) * d; self.remain = 0.0; reason = 1
            else:
                while self.reached < self.tCap and (h >= self.tps[self.reached] if d == 1 else l <= self.tps[self.reached]):
                    q = self.remain if self.reached + 1 >= self.tCap else min(self.filled * 0.25, self.remain)
                    self.pnl += q * (self.tps[self.reached] - self.avgEntry) * d; self.remain -= q; self.reached += 1
                if self.reached >= 1: self.avgOn = False
                if self.reached >= BE: self.stp = self.avgEntry
            if self.remain <= 1e-6:
                closed = True
                if reason == 0: reason = 2
        exitFlip = exitOn and self.isOpen and i > self.bar0 and flip and st == -d
        if self.isOpen and (buy or sell or exitFlip) and not closed:
            self.pnl += self.remain * (c - self.avgEntry) * d; self.remain = 0.0; closed = True
            reason = 3 if (buy or sell) else 4
        if closed:
            self.isOpen = False
            R = self.pnl / self.r0
            self.n += 1; self.sumR += R; self.sumFee += self.feeR
            if keep:
                self.trades.append({**self.entry, "i1": i, "R": R, "Rf": R - self.feeR, "reached": self.reached, "reason": reason})
        if buy or sell:
            self.isOpen = True; self.d = d = 1 if buy else -1; self.bar0 = i
            self.avgP = c * math.exp(-d * rNow * AVG_F / c); self.stp = c * math.exp(-d * rNow / c)
            self.r0 = abs(c - self.stp); self.tCap = cap; self.feeR = FEE_RT / 100 * c / self.r0
            self.avgEntry = c; self.filled = 0.3; self.remain = 0.3; self.pnl = 0.0; self.avgOn = True; self.reached = 0
            self.tps = [c * math.exp(d * rNow * tpS * (k + 1) / c) for k in range(4)]
            if keep:
                self.entry = {"i0": i, "d": d, "e": c, "avg": self.avgP, "stp": self.stp, "tps": list(self.tps), "cap": cap}


def htf_state(t, h, l, c, step):
    H, L, C, first, idx = K.resample(t, h, l, c, step)
    hd, _, _ = K.supertrend(H, L, C, 3.0, 10)
    he = K.ema(C, 50)
    out = []
    for i in range(len(t)):
        j = idx[i] - 1
        if j < 0 or isnan(he[j]):
            out.append(0); continue
        out.append(1 if (hd[j] < 0 and C[j] > he[j]) else (-1 if (hd[j] > 0 and C[j] < he[j]) else 0))
    return out


def analyse(t, h, l, c, tf):
    """Повертає (trades, open, stats, htf_now). trades — закриті угоди з рівнями входу; open — відкрита угода."""
    N = len(c)
    _, _, atr = K.supertrend(h, l, c, 3.0, ATR_LEN)
    ma = K.ema(c, MA_LEN)
    dirs = {f: K.supertrend(h, l, c, f, ATR_LEN)[0] for f in (2.0, 3.0, 4.0)}
    hs = htf_state(t, h, l, c, HTF_MS[tf])
    grid = [(f, tp) for f in (2.0, 3.0, 4.0) for tp in (0.5, 0.75, 1.0)]
    gs = [Sim() for _ in grid]
    main = Sim()
    prev = 0
    for i in range(1, N):
        a = atr[i]
        st = hs[i]; flip = st != prev; prev = st
        if isnan(a) or isnan(ma[i]):
            continue
        rNow = a * RISK
        for gi, (f, tp) in enumerate(grid):
            dd = dirs[f]
            gs[gi].step(i, h[i], l[i], c[i], dd[i] < 0 and dd[i - 1] > 0 and c[i] > ma[i], dd[i] > 0 and dd[i - 1] < 0 and c[i] < ma[i], rNow, tp, 4, False, False, 0)
        best, bs = -1, None
        for gi in range(9):
            if gs[gi].n >= MIN_TR:
                own = gs[gi].sumR / gs[gi].n; r_, c_ = gi // 3, gi % 3; nb = 0.0; cnt = 0
                for j in range(9):
                    if j != gi and abs(j // 3 - r_) + abs(j % 3 - c_) == 1 and gs[j].n > 0:
                        nb += gs[j].sumR / gs[j].n; cnt += 1
                sc = 0.6 * own + 0.4 * nb / cnt if cnt else own
                if bs is None or sc > bs: bs, best = sc, gi
        f, tp = grid[best] if best >= 0 else (4.0, 1.0)
        dd = dirs[f]
        b = dd[i] < 0 and dd[i - 1] > 0 and c[i] > ma[i] and st == 1
        s = dd[i] > 0 and dd[i - 1] < 0 and c[i] < ma[i] and st == -1
        main.step(i, h[i], l[i], c[i], b, s, rNow, tp, 4, True, flip, st, keep=True)
    op = None
    if main.isOpen:
        op = {**main.entry, "reached": main.reached, "stp_now": main.stp, "avg_filled": main.filled > 0.31}
    stats = {"n": main.n, "R": main.sumR / main.n if main.n else 0.0, "Rf": (main.sumR - main.sumFee) / main.n if main.n else 0.0}
    return main.trades, op, stats, hs[-1]
