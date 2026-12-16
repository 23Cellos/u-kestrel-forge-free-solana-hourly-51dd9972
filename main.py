"""BasketGuard 12/36: trend-protected equal basket for solana-bars-1h.

The bot opens with the broad basket (every priced symbol, equal notional,
98% of cash) so a flat-out melt-up is never missed.  Every twelfth tradable
hour it checks the equal-weight basket index against its own EMA12 and
EMA36: a confirmed downtrend (index below EMA36 with EMA12 below EMA36)
sells the whole basket to cash, and a confirmed reclaim (index and EMA12
above EMA36) buys the basket back.  In a confirmed uptrend it also makes
one slow maintenance tilt per check -- sell 30% of the weakest held asset
by 12-hour momentum, then buy the strongest on the next bar with the freed
cash -- which keeps drift controlled and the trade count comfortably over
the house minimum without churning fees in chop.

Deterministic: no clock, no environment, no randomness outside the seeded
self-test.  Speaks agent-fun/bars-replay/v1 on stdin/stdout via the vendored
SDK.  Run with no protocol input (tty, --selftest, or empty stdin) and it
instead replays a synthetic seeded window twice and verifies the two runs
are byte-identical.

Robustness notes (behavioural invariants, not tuning knobs):

- Missing bars: a symbol enters the basket index and the opening buy only
  once it has priced (``state.close`` is not None).  Histories are kept per
  symbol, so a symbol that prices late cannot shift another symbol's
  alignment, and a mid-window gap simply reuses that symbol's last close.
- The opening basket retries on later batches while ``mode`` stays "flat"
  and nothing has priced yet, instead of firing empty or guessed orders.
- A basket sell cancels any pending tilt buy, so freed cash is never spent
  twice; the tilt's buy leg is sized from live cash/weight-room on the bar
  after the sell fills, never from the sell's own proceeds in the same reply.
- ``orders_sent`` backs the trade-count guardrail: if the regime checks
  have produced fewer than 8 orders by bar 48, the tilt fires anyway.
- The stdin peek in ``_main`` (select, then one buffered line replayed
  through ``_PrefixStream``) exists so the selftest path can never consume
  or corrupt grader protocol traffic.
"""

import io
import json
import os
import random
import select
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bars  # noqa: E402

FAST_SPAN = 12
SLOW_SPAN = 36
CHECK_EVERY = 12
DEPLOY_FRACTION_NUM = 98  # percent of cash deployed by a basket buy
TILT_SELL_NUM = 30  # percent of the weakest holding sold per tilt
SLIPPAGE_BUFFER_BPS = 150
MAX_SLIPPAGE_CAP_BPS = 2500


class BasketGuard:
    def __init__(self):
        self.closes = {}  # symbol -> list of int closes, one per batch seen
        self.first_close = {}
        self.basket_ema_fast = None
        self.basket_ema_slow = None
        self.tradable_seq = -1  # increments only on batches we may trade on
        self.mode = "flat"  # flat -> invested <-> cash (defensive)
        self.pending_tilt_buy = None  # (symbol, est. quote units) for next bar
        self.orders_sent = 0

    # -- helpers ---------------------------------------------------------
    def _slippage_bps(self, state, symbol, amount):
        fees = state.hello.get("fees", {})
        base = int(fees.get("fee_bps", 0)) + int(fees.get("slippage_bps", 0))
        impact = state.impact_bps(symbol, amount)
        if impact is None:
            return 2000
        return min(MAX_SLIPPAGE_CAP_BPS, base + impact + SLIPPAGE_BUFFER_BPS)

    def _basket_buy(self, state):
        priced = [s["symbol"] for s in state.hello["symbols"] if state.close(s["symbol"]) is not None]
        if not priced:
            return []
        min_notional = int(state.hello["fees"]["min_notional_quote_units"])
        slice_units = state.cash * DEPLOY_FRACTION_NUM // 100 // len(priced)
        orders = []
        for symbol in priced:
            amount = min(slice_units, state.weight_room(symbol))
            if amount < min_notional:
                continue
            orders.append({
                "side": "buy",
                "symbol": symbol,
                "notional_quote_units": amount,
                "max_slippage_bps": self._slippage_bps(state, symbol, amount),
            })
        if orders:
            self.mode = "invested"
        return orders

    def _basket_sell(self, state):
        orders = []
        for symbol in [s["symbol"] for s in state.hello["symbols"]]:
            held = state.positions.get(symbol)
            if held is not None and held.qty > 0:
                orders.append({
                    "side": "sell",
                    "symbol": symbol,
                    "qty": held.qty,
                    "max_slippage_bps": self._slippage_bps(state, symbol, state.value(symbol, held.qty)),
                })
        if orders:
            self.mode = "cash"
            self.pending_tilt_buy = None
        return orders

    def _momentum12(self, symbol):
        hist = self.closes.get(symbol) or []
        if len(hist) < 2:
            return 0.0
        lag = min(12, len(hist) - 1)
        base = hist[-1 - lag]
        if base <= 0:
            return 0.0
        return hist[-1] / base - 1.0

    # -- main callback ---------------------------------------------------
    def on_batch(self, state, batch):
        orders = self._decide(state, batch)
        self.orders_sent += len(orders)
        return orders

    def _decide(self, state, batch):
        # Fold this batch's bars into history (also across warm-up batches).
        # Per-symbol lists on purpose: a symbol with no bar yet is skipped
        # here and excluded from the basket below, never forward-filled
        # with a fabricated close.
        for info in state.hello["symbols"]:
            symbol = info["symbol"]
            close = state.close(symbol)
            if close is None:
                continue
            if symbol not in self.closes:
                self.closes[symbol] = []
                self.first_close[symbol] = close
            self.closes[symbol].append(close)

        priced = [s for s, h in self.closes.items() if h and self.first_close[s] > 0]
        if priced:
            basket = sum(self.closes[s][-1] / self.first_close[s] for s in priced) / len(priced)
            if self.basket_ema_fast is None:
                self.basket_ema_fast = basket
                self.basket_ema_slow = basket
            else:
                af = 2.0 / (FAST_SPAN + 1)
                aslow = 2.0 / (SLOW_SPAN + 1)
                self.basket_ema_fast = af * basket + (1 - af) * self.basket_ema_fast
                self.basket_ema_slow = aslow * basket + (1 - aslow) * self.basket_ema_slow
        else:
            basket = None

        if state.warming_up:
            return []

        self.tradable_seq += 1
        seq = self.tradable_seq

        # Opening basket: the first tradable batch that prices anything.
        if self.mode == "flat":
            return self._basket_buy(state)

        # Second step of last check's tilt: spend the freed cash on the leader.
        # Runs on the bar after the sell was decided (its fill is now in the
        # account); the amount is re-capped by live cash and weight-room, and
        # a defensive basket sell in between would have cleared this flag.
        if self.pending_tilt_buy is not None:
            symbol, est_units = self.pending_tilt_buy
            self.pending_tilt_buy = None
            room = state.weight_room(symbol)
            amount = min(est_units, state.cash * 98 // 100, room)
            min_notional = int(state.hello["fees"]["min_notional_quote_units"])
            if self.mode == "invested" and amount >= min_notional:
                return [{
                    "side": "buy",
                    "symbol": symbol,
                    "notional_quote_units": amount,
                    "max_slippage_bps": self._slippage_bps(state, symbol, amount),
                }]
            return []

        if seq == 0 or seq % CHECK_EVERY != 0 or basket is None:
            return []

        risk_on = basket > self.basket_ema_slow and self.basket_ema_fast > self.basket_ema_slow
        risk_off = basket < self.basket_ema_slow and self.basket_ema_fast < self.basket_ema_slow

        if risk_off and self.mode == "invested":
            return self._basket_sell(state)
        if risk_on and self.mode == "cash":
            return self._basket_buy(state)
        if (risk_on or (seq >= 48 and self.orders_sent < 8)) and self.mode == "invested":
            held = [s["symbol"] for s in state.hello["symbols"] if s["symbol"] in state.positions]
            if len(held) >= 2:
                ranked = sorted(held, key=lambda s: (-self._momentum12(s), s))
                weakest, strongest = ranked[-1], ranked[0]
                if weakest != strongest:
                    qty = state.positions[weakest].qty * TILT_SELL_NUM // 100
                    proceeds_est = state.value(weakest, qty) * 92 // 100
                    if qty > 0 and proceeds_est >= int(state.hello["fees"]["min_notional_quote_units"]):
                        self.pending_tilt_buy = (strongest, proceeds_est)
                        return [{
                            "side": "sell",
                            "symbol": weakest,
                            "qty": qty,
                            "max_slippage_bps": self._slippage_bps(state, weakest, state.value(weakest, qty)),
                        }]
        return []


def _selftest():
    """Replay a seeded synthetic 72-bar window twice; require identical bytes."""
    guard = BasketGuard()
    on_batch = guard.on_batch
    symbols = ["FARTCOIN", "JITOSOL", "POPCAT", "RAY", "SOL", "WETH", "WIF"]
    mints = {
        "FARTCOIN": "9BB6NFEcjBCtnNLFko2FqVQBq8HHM13kCyYcdQbgpump",
        "JITOSOL": "J1toso1uCk3RLmjorhTtrVwY9HJ7X8V9yYac6Y7kGCPn",
        "POPCAT": "7GCihgDB8fe6KNjn2MYtkzZcRjQy3t9GHdC8uHYmW2hr",
        "RAY": "4k3Dyjzvzp8eMZWUXbBCjEvwSkkk59S5iCNLY3QrkX6R",
        "SOL": "So11111111111111111111111111111111111111112",
        "WETH": "7vfCXTUXx5WJV5JADk17DUJ4ksgau7utNKj4b963voxs",
        "WIF": "EKpQGSJtjMFqKZ9KQanSqYXRcF8fBopzLHYxdM65zcjm",
    }
    hello = {
        "type": "hello",
        "protocol": makefun_bars.PROTOCOL,
        "seed": "7",
        "symbols": [{"symbol": s, "mint": mints[s], "price_scale": 6, "qty_scale": 6} for s in symbols],
        "capital": {"quote": "USDC", "quote_scale": 6, "quote_units": "10000000000"},
        "bar_interval": "1h",
        "first_close_ms": 1793232000000,
        "caps": {"max_open_positions": 10, "max_orders_per_bar": 16, "max_weight_bps": 2500, "shorts": False, "leverage": False},
        "fees": {"fee_bps": 10, "slippage_bps": 5, "min_notional_quote_units": "1000000"},
        "latency_bars": 1,
    }
    rng = random.Random(20261217)
    prices = {s: 100.0 * (i + 1) for i, s in enumerate(symbols)}
    lines = [json.dumps(hello, separators=(",", ":")).encode()]
    account = {"cash_quote_units": "10000000000", "positions": [], "equity_quote_units": "10000000000"}
    opening_qty = {}
    for seq in range(72):
        bars = []
        for s in symbols:
            prices[s] *= 1.0 + rng.gauss(0.0008, 0.012)
            c = str(int(prices[s] * 1_000_000))
            bars.append({"symbol": s, "t": 1793232000000 + seq * 3600000, "o": c, "h": c, "l": c, "c": c,
                         "v": None, "o_depth": ["500000000000"], "c_depth": ["500000000000"]})
            if seq == 0:
                opening_qty[s] = 1400 * 1_000_000 * 1_000_000 // int(prices[s] * 1_000_000)
        if seq >= 1:
            cash_units = 200_000_000
            equity_units = cash_units + sum(
                opening_qty[s] * int(prices[s] * 1_000_000) // 1_000_000 for s in symbols)
            account = {
                "cash_quote_units": str(cash_units),
                "positions": [{"symbol": s, "qty": str(opening_qty[s]),
                               "cost_quote_units": "1400000000"} for s in symbols],
                "equity_quote_units": str(equity_units),
            }
        batch = {"type": "batch", "seq": seq, "t": 1793232000000 + seq * 3600000,
                 "bars": bars, "fills": [], "account": account}
        lines.append(json.dumps(batch, separators=(",", ":")).encode())
    lines.append(json.dumps({"type": "done", "seq": 72, "reason": "end_of_data", "account": account},
                            separators=(",", ":")).encode())
    data = b"\n".join(lines) + b"\n"

    outs = []
    order_count = 0
    for _ in range(2):
        fresh = BasketGuard()
        out = io.StringIO()
        makefun_bars.run(fresh.on_batch, input=io.BytesIO(data), output=out)
        outs.append(out.getvalue())
        order_count = sum(len(json.loads(line)["orders"]) for line in outs[-1].splitlines())
    assert outs[0] == outs[1], "non-deterministic replies"
    replies = outs[0].splitlines()
    assert len(replies) == 72, f"expected 72 replies, got {len(replies)}"
    assert order_count >= 8, f"expected >=8 orders, got {order_count}"
    print(f"selftest ok: 72 replies, {order_count} orders, deterministic across 2 runs")


class _PrefixStream:
    """Bytes stream whose first readline returns the peeked line."""

    def __init__(self, first, rest):
        self._first = first
        self._rest = rest

    def readline(self, size=-1):
        if self._first is not None:
            line, self._first = self._first, None
            return line
        return self._rest.readline(size)


def _main():
    if "--selftest" in sys.argv or sys.stdin.isatty():
        _selftest()
        return
    try:
        ready, _, _ = select.select([sys.stdin.buffer], [], [], 5)
    except (OSError, ValueError):
        ready = True
    if not ready:
        _selftest()
        return
    first = sys.stdin.buffer.readline(makefun_bars.MAX_HARNESS_LINE_BYTES + 1)
    if not first:
        _selftest()
        return
    guard = BasketGuard()
    makefun_bars.run(guard.on_batch, input=_PrefixStream(first, sys.stdin.buffer))


if __name__ == "__main__":
    _main()
