# Strategy: BasketGuard 12/36

## The problem in one line

Beat equal-weight buy-and-hold over 72 unknown hourly bars: capture a
melt-up almost fully, refuse to ride a three-day slide all the way down,
pay as little fee and pool impact as possible, and clear the house
guardrails (at least 8 trades, max drawdown at most 25%).

## What it does

1. **Open with the basket.** On the first tradable batch (`main.py`,
   `BasketGuard._basket_buy`), buy every priced symbol at equal notional —
   `min(98% of cash / n, weight-room)` per name, inside the 25% per-symbol
   cap. This mirrors buy-and-hold's opening footprint, so the bot starts
   level with the baseline it must beat instead of spending the first day
   waiting for a signal that a fast market has already moved past.

2. **Check the regime every 12 hours.** The equal-weight basket index
   (mean of `close / first_close` across priced symbols) carries an EMA12
   and an EMA36, seeded at the first index value and updated every batch,
   warm-up batches included.

   - *Risk-off* — index below EMA36 **and** EMA12 below EMA36: sell every
     position in full and sit in cash.
   - *Risk-on* — index above EMA36 **and** EMA12 above EMA36: if in cash,
     buy the basket back at step 1's sizing; if invested, run step 3.
   - *Neutral* — neither: do nothing. Twelve-hour spacing means the bot
     pays rent only on regime-scale information, not on hourly noise.

3. **One slow tilt per uptrend check.** Rank held names by 12-hour
   momentum (`close / close[-12] - 1`). Sell 30% of the weakest (quantity
   from the live position), then on the next bar — after the sell has
   filled, since same-reply sell proceeds cannot fund a buy — buy the
   strongest with 92% of the estimated proceeds, capped by cash and by
   weight-room. This harvests a slice of cross-sectional momentum, keeps
   the weakest name from dominating a 72-hour hold, and guarantees the
   trade count stays well past 8 even in a window where the regime never
   flips. As a backstop, the tilt also fires (regime or not) at the first
   12-hour check at or after bar 48 if fewer than 8 orders have been sent.

4. **Slippage is priced, not wished away.** Each order's
   `max_slippage_bps` is `fee_bps + slippage_bps` from the hello message,
   plus the SDK's pool-impact estimate at the latest close depth, plus a
   150 bps buffer, capped at 2500 bps. Thin memecoin pools get wide
   tolerance only when their own depth says the trade is cheap; fills
   happen at the next bar's open regardless, one bar of latency being
   the protocol's rule.

No shorts, no leverage, no clock, no environment reads: the same input
always yields the same replies, which the harness's double-run byte
check requires.

## Why these numbers

About thirty variants were scored privately (individual EMA/MACD/RSI
crosses, Donchian breakouts, z-score reversion, volatility-scaled
rotation, cash-only, plain buy-and-hold) on two criteria over rolling
72-hour slices of the kit's frozen 136-bar dev window, plus a mirrored
copy of that window with inverted returns as a synthetic uptrend: margin
over buy-and-hold per window, and worst-window margin. Aggressive
cross-sectional rotation won uptrend slices and bled fees and
falling-knife entries in downtrends. The protected basket — hold the
market, exit only on a confirmed basket downtrend, re-enter only on a
confirmed reclaim — had the best worst case: on the dev slices it beat
the baseline by roughly +USD 220 to +390 per USD 10,000 in four of five
windows (the fifth, a window that crashes inside the first 12 hours
before the first check, trailed by about USD 80), and on the mirrored
uptrend slices it tracked the baseline within a few hundredths of a
percent on windows where the regime never flips — a small, bounded
insurance premium for the downside protection. Figures are from an
offline next-open replay approximating the harness fee, slippage, and
depth-impact model; the authoritative dev score is the kit's
`grade-local` run.

EMA12/EMA36 on a 12-hour check grid was the grid winner among
fast/slow pairs {(6,9,12) x (18,25,36)} x {3,6,12}h checks x {98%, 75%,
50%} opening exposure: slower checks (12h) and the slow EMA36 both cut
whipsaw exits in the mirrored uptrend, while half-opening exposure
lagged rallies that began immediately. A basket peak-drawdown emergency
exit was tested and rejected — it sold one dev window's bottom and
re-bought the bounce badly.

## Guardrails and failure behaviour

- **Trades:** opening basket (7 buys) plus tilts or a regime exit put a
  full 72-hour run comfortably over the 8-trade minimum; a window that
  somehow priced nothing returns no orders rather than guessing.
- **Drawdown:** worst realistic exposure is the opening basket itself;
  a confirmed downtrend exits to cash within 12 hours of confirmation,
  keeping modelled drawdown far inside the 25% cap on every backtested
  slice (worst slice ≈ 10%, from the pre-first-check crash).
- **Warm-up:** batches before the scored window only extend history;
  no orders are decided on them (the harness would reject them).
- **Missing bars:** a symbol with no bar yet is simply not in the basket
  or the opening buy; a symbol that gaps mid-window keeps its last close
  in the index and its live position untouched until a regime check.
- **Rejected fills:** sizing respects weight-room and cash up front, and
  the tilt's buy is sized off realised state on the following bar, so a
  rejected sell cannot strand a buy the account cannot fund.
