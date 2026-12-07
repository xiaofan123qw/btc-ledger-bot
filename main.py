"""BTC Ledger bot: trend-following with a stop-loss and a drawdown guard.

Reads one BTC-quoted 15-minute candle per line on stdin (agent-fun/btc-ledger/v1)
and answers each with one decision before the next line is sent. Standard library
only, deterministic (no randomness, no time, no network), single file.

Idea: the score is final BTC times (1 - worst drawdown), so the bot only holds
an asset while its trend is confirmed and cuts it when the trend breaks.
An entry needs the 1-hour momentum and the 3-hour momentum to agree with the
price above its 4-hour average. It exits on a trailing stop (2% below the
highest close since entry), a confirmed reversal (both momentums down), or a
3% portfolio drawdown.

The bot keeps its own ledger (BTC balance, positions, pending fills) mirroring
the replay's rules, so it sizes buys from its own total holdings and never
spends BTC it does not have. A buy decided on a line fills at that asset's next
candle open; the bot marks it filled when the next line for that asset arrives
exactly one step later, and treats it as rejected (no candle) when it does not.

The grader runs `python3 -P -s /bot/main.py` with this file mounted at /bot.
"""

import json
import sys

STEP_MS = 15 * 60_000
START_PBTC = 10 ** 12
QTY_PER_UNIT = 10 ** 12
FEE_NUM = 9970
FEE_DEN = 10000

PARAMS = {
    "warmup": 24,        # steps of history before any trade (6h)
    "short_n": 4,        # 1-hour momentum lookback (steps)
    "med_n": 12,         # 3-hour momentum lookback (steps)
    "long_n": 16,        # 4-hour average lookback (steps)
    "buy_thr": 0.005,    # short momentum above +0.5% to buy
    "sell_thr": -0.01,   # short momentum below -1% to sell (with med momentum)
    "exit_med_thr": -0.005,  # medium momentum below -0.5% confirms a reversal
    "trail_pct": 0.02,   # sell if close falls 2% below the highest close since entry
    "size_pct": 40,      # buy this percent of total holdings per asset
    "cooldown": 4,       # steps after selling an asset before buying it again
    "entry_cutoff": 270,  # no new buys after this step (288 steps in a window)
    "port_stop": 0.03,   # sell everything if equity falls 3% below its peak
}

HOLD = {"action": "hold"}


def after_fee(x):
    return (x * FEE_NUM) // FEE_DEN


def value(q, p):
    return (q * p) // QTY_PER_UNIT


class Bot:
    """One bot, holding the per-asset state and its own ledger."""

    def __init__(self, params=None):
        p = dict(PARAMS)
        if params:
            p.update(params)
        self.p = p
        self.closes = {}        # asset -> list of closes (int pBTC)
        self.close_steps = {}   # asset -> step index of each close, parallel to closes
        self.times = {}         # asset -> list of close times (ms)
        self.qty = {}           # asset -> quantity held (1e-12 units)
        self.entry = {}         # asset -> fill price of the open position
        self.trail_peak = {}    # asset -> highest close since entry
        self.pending = {}       # asset -> (side, amount, decided_t)
        self.btc = START_PBTC
        self.latest = {}        # asset -> latest close seen
        self.t0 = None          # close time of the first line seen
        self.step = 0           # 1-based step index of the line being answered
        self.last_sell_step = {}  # asset -> step a sell was decided on
        self.peak = START_PBTC

    # -- own ledger ------------------------------------------------------
    def equity(self):
        e = self.btc
        for a, q in self.qty.items():
            if q > 0:
                e += value(q, self.latest[a])
        return e

    def _settle(self, asset, t, open_):
        """Settle this asset's pending order against this candle's open.

        The replay fills an order at the open of the asset's next candle, so the
        fill happened exactly when this line closes one step after the decision.
        A later line means the order was rejected (no candle) and nothing changed.
        """
        pend = self.pending.pop(asset, None)
        if pend is None:
            return
        side, amount, decided_t = pend
        if t != decided_t + STEP_MS:
            return
        if side == "buy":
            q = (after_fee(amount) * QTY_PER_UNIT) // open_
            if q == 0:
                return
            self.btc -= amount
            self.qty[asset] = self.qty.get(asset, 0) + q
            self.entry[asset] = open_
            self.trail_peak[asset] = open_
        else:
            gross = value(amount, open_)
            self.btc += after_fee(gross)
            self.qty[asset] = self.qty.get(asset, 0) - amount
            if self.qty[asset] <= 0:
                self.qty[asset] = 0
                self.entry.pop(asset, None)
                self.trail_peak.pop(asset, None)

    # -- signals ---------------------------------------------------------
    def _consecutive(self, asset, n):
        """True when the last n closes are from n consecutive steps ending now.

        An asset can miss a step (no recorded candle), and a lookback stretched
        over a gap would compare prices from different spans of time. When the
        recent closes are not consecutive, the signal is unreliable and no
        return or average is computed from them.
        """
        ss = self.close_steps[asset]
        if len(ss) < n:
            return False
        return all(ss[-i] == ss[-1] - (i - 1) for i in range(1, n + 1))

    def _ret(self, asset, n):
        """Return over the last n steps, or None without enough reliable history."""
        cs = self.closes[asset]
        if len(cs) <= n or not self._consecutive(asset, n + 1):
            return None
        return cs[-1] / cs[-1 - n] - 1.0

    def _above_long_avg(self, asset):
        cs = self.closes[asset]
        n = self.p["long_n"]
        if len(cs) < n or not self._consecutive(asset, n):
            return False
        return cs[-1] > sum(cs[-n:]) / n

    # -- one line --------------------------------------------------------
    def decide(self, line):
        try:
            asset = line["asset"]
            t = line["t"]
            open_ = int(line["open"])
            close = int(line["close"])
        except (KeyError, TypeError, ValueError):
            return HOLD
        p = self.p
        if asset not in self.closes:
            self.closes[asset] = []
            self.close_steps[asset] = []
            self.times[asset] = []
            self.qty[asset] = 0
        self._settle(asset, t, open_)
        self.closes[asset].append(close)
        self.times[asset].append(t)
        self.latest[asset] = close
        if self.t0 is None:
            self.t0 = t
        self.step = (t - self.t0) // STEP_MS + 1
        self.close_steps[asset].append(self.step)
        e = self.equity()
        if e > self.peak:
            self.peak = e

        held = self.qty.get(asset, 0) > 0
        pending_buy = self.pending.get(asset, (None,))[0] == "buy"

        # Portfolio drawdown guard: cut every position while equity is down.
        if e < self.peak * (1.0 - p["port_stop"]):
            if held and not self.pending.get(asset):
                self.pending[asset] = ("sell", self.qty[asset], t)
                self.last_sell_step[asset] = self.step
                return {"action": "sell", "pct": 100}
            return HOLD

        if len(self.closes[asset]) <= p["warmup"]:
            return HOLD

        r_short = self._ret(asset, p["short_n"])
        r_med = self._ret(asset, p["med_n"])
        if r_short is None or r_med is None:
            return HOLD

        if held or pending_buy:
            # Exit: a trailing stop (price fell trail_pct below the highest close
            # since entry) or a confirmed reversal (both momentums down).
            peak = self.trail_peak.get(asset)
            if peak is not None:
                self.trail_peak[asset] = max(peak, close)
                peak = self.trail_peak[asset]
            stopped = peak is not None and close < peak * (1.0 - p["trail_pct"])
            reversal = r_short < p["sell_thr"] and r_med < p["exit_med_thr"]
            if stopped or reversal:
                if not self.pending.get(asset):
                    self.pending[asset] = ("sell", self.qty[asset], t)
                    self.last_sell_step[asset] = self.step
                    return {"action": "sell", "pct": 100}
            return HOLD

        # Entry: both momentums agree up, price above its long average.
        if self.step > p["entry_cutoff"]:
            return HOLD
        last_sell = self.last_sell_step.get(asset)
        if last_sell is not None and self.step - last_sell <= p["cooldown"]:
            return HOLD
        if r_short > p["buy_thr"] and r_med > 0 and self._above_long_avg(asset):
            waiting = sum(v[1] for v in self.pending.values() if v[0] == "buy")
            avail = self.btc - waiting
            if avail <= 0:
                return HOLD
            pct = min(p["size_pct"], (avail * 100) // e)
            if pct < 20:
                return HOLD
            spend = (e * pct) // 100
            self.pending[asset] = ("buy", spend, t)
            return {"action": "buy", "pct": int(pct)}
        return HOLD


def main():
    bot = Bot()
    src = sys.stdin.buffer
    out = sys.stdout
    while True:
        raw = src.readline()
        if not raw:
            return
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        try:
            parsed = json.loads(line)
        except ValueError:
            parsed = {}
        out.write(json.dumps(bot.decide(parsed), separators=(",", ":")) + "\n")
        out.flush()


if __name__ == "__main__":
    main()
