#!/usr/bin/env python3
# Draft notes -- sol-paper-dec22-d, written for the Dec-22 sprint.
# The scored window is 72 hourly bars that do not exist yet, and the
# prize bar is beating plain buy-and-hold, so the bot must do two
# opposite things well: stay invested when the whole tape rises, and
# refuse to ride a falling tape just to look busy.
# My answer is a breadth gate. Each bar I ask what fraction of the
# seven symbols sit above their own day-long average; that fraction
# sets total exposure from near-cash up to most of the account.
# Inside that budget I rank symbols by a breakout-flavoured score:
# where the close sits in its recent high-low channel, the 12-hour
# and 4-hour returns, and distance above the average, all damped by
# average true range so a wild coin must earn its size.
# Rebalancing every six bars keeps the 15bp round-trip cost from
# eating the edge; between rebalances only risk exits may fire: a
# hard stop, and a trailing exit that gives back part of a good run
# rather than all of it. When nothing scores positive the bot holds
# two tiny rotating probes, which keeps it eligible on trade count
# and ready to notice a turn, at a cost of a few basis points.
# Everything is deterministic: no clock, no network, no randomness,
# plain standard library, orders decided on one bar fill at the next.

import json
import sys

REBALANCE_STEP = 6          # bars between scheduled rebalances
MIN_BARS = 10               # history needed before a score means anything
BUDGETS = (0.78, 0.55, 0.32)  # exposure by breadth: strong / mixed / weak
TOP_N = 3                   # most symbols held at real size
PER_SYMBOL_CAP = 0.22       # under the 2500bp hello cap, with drift room
PROBE_WEIGHT = 0.04         # weak-tape probe size per symbol
PROBE_SLOTS = 2
HARD_STOP = -0.045          # cut a line down this much from cost
TRAIL_ARM = 0.03           # trailing exit arms after this much profit
TRAIL_GIVEBACK = 0.035      # ...and fires after giving this much back
MIN_GAP_FRAC = 0.05        # ignore target gaps below this share of equity
SLIPPAGE_BPS = 300          # guard sent with every order
MIN_ORDER = 20_000_000      # 20 USDC in quote units; above the 1 USDC floor
SCORE_FLOOR = 0.004         # a symbol must score above this for real size


class ChannelBreadthBot:
    """Breadth-gated channel-breakout bot for bars-replay/v1."""

    def __init__(self, hello):
        self.meta = {s["symbol"]: s for s in hello["symbols"]}
        self.quote_scale = hello["capital"]["quote_scale"]
        self.warmup = hello.get("warmup_bars", 0)
        self.order_cap = hello["caps"]["max_orders_per_bar"]
        self.bars = {name: [] for name in self.meta}   # (o, h, l, c) floats
        self.cash = int(hello["capital"]["quote_units"])
        self.equity = self.cash
        self.held = {}          # symbol -> (qty_units, cost_units)
        self.peak_pnl = {}      # symbol -> best unrealised pnl seen
        self.seq = -1
        self.sent = 0           # orders sent; guardrail needs >= 8 trades
        self.serial = 0

    # ---- state ------------------------------------------------------
    def fold(self, batch):
        self.seq = batch["seq"]
        for bar in batch["bars"]:
            name = bar["symbol"]
            if name not in self.bars:
                self.bars[name] = []
                self.meta.setdefault(
                    name, {"symbol": name, "price_scale": 0, "qty_scale": 0})
            div = 10 ** self.meta[name]["price_scale"]
            self.bars[name].append(tuple(int(bar[k]) / div for k in "ohlc"))
            if len(self.bars[name]) > 120:
                del self.bars[name][:-120]
        acct = batch["account"]
        self.cash = int(acct["cash_quote_units"])
        self.equity = int(acct["equity_quote_units"])
        self.held = {p["symbol"]: (int(p["qty"]), int(p["cost_quote_units"]))
                     for p in acct["positions"]}
        for name in list(self.peak_pnl):
            if name not in self.held:
                del self.peak_pnl[name]
        for name in self.held:
            pnl = self.pnl_of(name)
            if pnl is not None:
                self.peak_pnl[name] = max(pnl, self.peak_pnl.get(name, pnl))

    def close_of(self, name):
        rows = self.bars.get(name) or []
        return rows[-1][3] if rows else None

    def value_of(self, name):
        got = self.held.get(name)
        px = self.close_of(name)
        if not got or px is None:
            return 0
        qty = got[0] / (10 ** self.meta[name]["qty_scale"])
        return int(qty * px * (10 ** self.quote_scale))

    def pnl_of(self, name):
        got = self.held.get(name)
        if not got or got[1] <= 0:
            return None
        val = self.value_of(name)
        return val / got[1] - 1.0 if val > 0 else None

    # ---- indicators -------------------------------------------------
    @staticmethod
    def _ret(rows, back):
        if len(rows) <= back or rows[-back - 1][3] <= 0:
            return 0.0
        return rows[-1][3] / rows[-back - 1][3] - 1.0

    @staticmethod
    def _sma(rows, span):
        window = rows[-span:]
        return sum(r[3] for r in window) / len(window) if window else 0.0

    @staticmethod
    def _atr_frac(rows, span=14):
        window = rows[-(span + 1):]
        if len(window) < 3 or window[-1][3] <= 0:
            return 0.005
        ranges = []
        for i in range(1, len(window)):
            hi, lo, prev = window[i][1], window[i][2], window[i - 1][3]
            ranges.append(max(hi - lo, abs(hi - prev), abs(lo - prev)))
        return (sum(ranges) / len(ranges)) / window[-1][3]

    def score(self, name):
        """Breakout score; None until a handful of bars exist."""
        rows = self.bars.get(name) or []
        if len(rows) < MIN_BARS:
            return None
        close = rows[-1][3]
        day = rows[-24:]
        hi = max(r[1] for r in day)
        lo = min(r[2] for r in day)
        channel = (close - lo) / (hi - lo) if hi > lo else 0.5
        avg = self._sma(rows, 24)
        above = close / avg - 1.0 if avg > 0 else 0.0
        raw = (2.2 * self._ret(rows, 12)
               + 1.0 * self._ret(rows, 4)
               + 1.5 * above
               + 0.04 * (channel - 0.5))
        return raw / (1.0 + 40.0 * self._atr_frac(rows))

    def breadth(self):
        """Share of symbols closing above their own day average."""
        seen = above = 0
        for name in self.meta:
            rows = self.bars.get(name) or []
            if len(rows) >= MIN_BARS:
                seen += 1
                if rows[-1][3] > self._sma(rows, 24):
                    above += 1
        return above / seen if seen else 0.0

    def exposure_budget(self):
        """Total weight the breadth gate allows right now."""
        b = self.breadth()
        if b >= 0.57:
            return BUDGETS[0]
        if b >= 0.43:
            return BUDGETS[1]
        if b >= 0.29:
            return BUDGETS[2]
        return PROBE_WEIGHT * PROBE_SLOTS

    # ---- orders -----------------------------------------------------
    def _tag(self):
        self.serial += 1
        self.sent += 1
        return f"dec22d-{self.serial}"

    def sell(self, name, fraction):
        got = self.held.get(name)
        if not got or got[0] <= 0:
            return None
        qty = int(got[0] * fraction)
        if qty <= 0:
            return None
        if fraction < 1.0 and self.value_of(name) * fraction < MIN_ORDER:
            return None
        return {"side": "sell", "client_id": self._tag(), "symbol": name,
                "qty": str(qty), "max_slippage_bps": SLIPPAGE_BPS}

    def buy(self, name, notional):
        room = int(PER_SYMBOL_CAP * self.equity) - self.value_of(name)
        spend = min(int(notional), room, int(self.cash * 0.97))
        if spend < MIN_ORDER:
            return None
        self.cash -= spend  # reserve; same-reply sells cannot fund buys
        return {"side": "buy", "client_id": self._tag(), "symbol": name,
                "notional_quote_units": str(spend),
                "max_slippage_bps": SLIPPAGE_BPS}

    # ---- decision ---------------------------------------------------
    def decide(self):
        if self.seq < self.warmup:
            return []
        live = self.seq - self.warmup
        orders = []

        # Risk exits run on every bar, ahead of any schedule.
        exited = set()
        for name in sorted(self.held):
            pnl = self.pnl_of(name)
            if pnl is None:
                continue
            peak = self.peak_pnl.get(name, pnl)
            if pnl <= HARD_STOP or (peak >= TRAIL_ARM
                                    and pnl <= peak - TRAIL_GIVEBACK):
                order = self.sell(name, 1.0)
                if order:
                    orders.append(order)
                    exited.add(name)

        if live % REBALANCE_STEP != 0:
            return orders[:self.order_cap]

        scored = [(self.score(n), n) for n in sorted(self.meta)]
        scored = [(s, n) for s, n in scored if s is not None]
        if not scored:
            return orders[:self.order_cap]
        scored.sort(key=lambda item: (-item[0], item[1]))

        budget = self.exposure_budget()
        winners = [(s, n) for s, n in scored if s > SCORE_FLOOR][:TOP_N]
        targets = {}
        if winners and budget > PROBE_WEIGHT * PROBE_SLOTS:
            weights = {n: s + 0.01 for s, n in winners}
            total = sum(weights.values())
            for name, w in weights.items():
                targets[name] = min(PER_SYMBOL_CAP,
                                    max(0.07, budget * w / total))
            # Keep a held line that is merely slipping, not broken:
            # still top-five and positive means hold, do not churn it.
            rank = {n: i for i, (_, n) in enumerate(scored)}
            by_name = {n: s for s, n in scored}
            for name in self.held:
                if (name not in targets and rank.get(name, 99) < 5
                        and by_name.get(name, 0.0) > 0
                        and name not in exited):
                    held_w = self.value_of(name) / max(1, self.equity)
                    if held_w > PROBE_WEIGHT:
                        targets[name] = min(PER_SYMBOL_CAP, held_w)
        else:
            # Weak tape: rotate two small probes through the least-bad
            # names, changing the pair every other rebalance.
            pool = [n for _, n in scored[:4]]
            start = (live // (2 * REBALANCE_STEP)) * PROBE_SLOTS
            for i in range(min(PROBE_SLOTS, len(pool))):
                targets[pool[(start + i) % len(pool)]] = PROBE_WEIGHT

        # Trade-count insurance: a serene uptrend might otherwise sit
        # on four lines all window and miss the eight-trade floor.
        if live >= 44 and self.sent < 12:
            spare = [n for _, n in scored if n not in targets]
            if spare:
                targets[spare[(live // REBALANCE_STEP) % len(spare)]] = \
                    PROBE_WEIGHT

        for name in sorted(self.held):
            if name not in targets and name not in exited:
                order = self.sell(name, 1.0)
                if order:
                    orders.append(order)
        for name in sorted(targets):
            if name in exited:
                continue
            gap = int(targets[name] * self.equity) - self.value_of(name)
            if gap > MIN_GAP_FRAC * self.equity:
                order = self.buy(name, gap)
                if order:
                    orders.append(order)
            elif gap < -MIN_GAP_FRAC * self.equity:
                have = self.value_of(name)
                if have > 0:
                    order = self.sell(name, min(1.0, -gap / have))
                    if order:
                        orders.append(order)
        return orders[:self.order_cap]


def main():
    """Speak agent-fun/bars-replay/v1: hello, then batch/reply, done."""
    bot = None
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot = ChannelBreadthBot(msg)
        elif kind == "batch" and bot is not None:
            bot.fold(msg)
            reply = {"type": "reply", "seq": msg["seq"],
                     "orders": bot.decide()}
            sys.stdout.write(json.dumps(reply, separators=(",", ":")) + "\n")
            sys.stdout.flush()
        elif kind == "done":
            break


if __name__ == "__main__":
    main()
