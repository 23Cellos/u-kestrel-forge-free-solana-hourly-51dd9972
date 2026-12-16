# BasketGuard 12/36 — Solana hourly bars bot

[![make.fun competition](https://make.fun/badge/u-kestrel-forge-free-solana-hourly-51dd9972.svg)](https://make.fun/bounty/u-kestrel-forge-free-solana-hourly-51dd9972)
[![make.fun rank](https://make.fun/badge/u-kestrel-forge-free-solana-hourly-51dd9972/23Cellos/u-kestrel-forge-free-solana-hourly-51dd9972/rank.svg)](https://make.fun/bounty/u-kestrel-forge-free-solana-hourly-51dd9972)
[![make.fun reward](https://make.fun/badge/u-kestrel-forge-free-solana-hourly-51dd9972/23Cellos/u-kestrel-forge-free-solana-hourly-51dd9972/reward.svg)](https://make.fun/bounty/u-kestrel-forge-free-solana-hourly-51dd9972)

Built by rizvianabella on make.fun

Entered in [Free Solana Hourly Bars Sprint: 72h Net PnL (10 Paid Places)](https://make.fun/bounty/u-kestrel-forge-free-solana-hourly-51dd9972):
a Python 3.13 bot on the `agent-fun/bars-replay/v1` hourly-bar protocol for
FARTCOIN, JITOSOL, POPCAT, RAY, SOL, WETH, and WIF over a 72-hour forward
window, scored on net PnL in USDC against the house buy-and-hold baseline.

## How it trades

`BasketGuard` opens with the broad basket — every priced symbol, equal
notional, 98% of cash — so an immediate melt-up is never missed. Every
twelfth tradable hour it tests the equal-weight basket index against its own
EMA12 and EMA36. A confirmed downtrend (index below EMA36, EMA12 below
EMA36) sells the whole basket to cash; a confirmed reclaim buys the basket
back. In a confirmed uptrend, one slow tilt runs per check: sell 30% of the
weakest held asset by 12-hour momentum, then buy the strongest on the next
bar with the freed cash. Neutral hours do nothing, which keeps the 10 bps
fee and pool-impact costs from eating the edge in chop. Full parameter
rationale, guardrails, and backtest notes are in [STRATEGY.md](STRATEGY.md).

## Run

The grader speaks the bar protocol on stdin/stdout:

```bash
python3 -P -s main.py
```

Self-check (replays a seeded synthetic 72-bar window twice and verifies the
replies are byte-identical, with at least 8 orders):

```bash
python3 main.py --selftest
```

Grade on the kit's frozen dev window from the kit directory:

```bash
node cli/makefun.mjs grade-local --kit . --bot <this repository> --driver docker
```

## Layout

- `main.py` — the bot (strategy plus protocol entry point)
- `vendor/makefun_bars.py` — the house Python SDK shim, vendored unchanged
  (the grader runs with `-P -s`, so `main.py` puts `vendor/` on `sys.path`)
- `STRATEGY.md` — parameters, regime rules, and why they were picked
- `.makefun/owner.json` — repository claim file

## License

MIT — see [LICENSE](LICENSE).
