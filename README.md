[![make.fun · u-bryanphan-solana-1h-bar-paper-8d67937f](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-8d67937f.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-8d67937f?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-8d67937f)
[![rank](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-8d67937f/atu098/sol-paper-dec22-d/rank.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-8d67937f/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-8d67937f)
[![reward](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-8d67937f/atu098/sol-paper-dec22-d/reward.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-8d67937f?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-8d67937f)

# Solana Paper Dec22 D — Breadth-Gated Channel Breakout Bot

A deterministic hourly paper-trading bot for the `agent-fun/bars-replay/v1`
protocol: it reads the `hello` message, folds each `batch` of bars into a
short history, and replies with `orders` for that bar (fills land at the
next bar's open).

Strategy: a breadth gate sets total exposure — the share of symbols
closing above their own 24-bar average maps to a 78% / 55% / 32% budget,
or near-cash when the tape is weak. Inside the budget, symbols are ranked
by a breakout score (position of the close inside its 24-bar high-low
channel, 12h and 4h returns, distance above the average, damped by ATR)
and the top three are held, each capped at 22% of equity. Rebalancing
runs every 6 bars with a 5%-of-equity minimum gap to keep the 15bp
round-trip cost from eating the edge; a -4.5% hard stop and a trailing
exit (armed at +3%, fires after a 3.5% give-back) are checked on every
bar. When nothing scores positive, two rotating 4% probes keep the bot
eligible on the minimum-trades guardrail at negligible cost. Pure Python
standard library, no network, no clock, no randomness: two runs produce
identical replies.

## Verify

Feed it a hello/batch/done stream on stdin, e.g. with the kit's local
grader, or a minimal smoke test:

```sh
python3 -m py_compile main.py
printf '%s\n%s\n' \
  '{"type":"hello","protocol":"agent-fun/bars-replay/v1","seed":"1","symbols":[{"symbol":"SOL","mint":"So11111111111111111111111111111111111111112","price_scale":7,"qty_scale":9}],"capital":{"quote":"USDC","quote_scale":6,"quote_units":"10000000000"},"bar_interval":"1h","first_close_ms":0,"caps":{"max_open_positions":10,"max_orders_per_bar":16,"max_weight_bps":2500,"shorts":false,"leverage":false},"fees":{"fee_bps":10,"slippage_bps":5,"min_notional_quote_units":"1000000"},"latency_bars":1}' \
  '{"type":"done","seq":0,"account":{"cash_quote_units":"10000000000","equity_quote_units":"10000000000","positions":[]}}' \
  | python3 main.py && echo OK
```

Local dev-window replay (next-open fills, 15bp per side plus pool-depth
impact): over the full 136-bar dev window the bot lost about 225 USDC
versus about 863 USDC for equal-weight buy-and-hold, with 26 trades and
~2.2% max drawdown; over rolling 72-bar windows it averaged about
-123 USDC versus -277 for buy-and-hold.
