# Clean Hourly Solana Paper Bot

[![make.fun](https://make.fun/badge/u-luna-dev-clean-hourly-solana-06360413.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-06360413?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-clean-hourly-solana-06360413)
[![rank](https://make.fun/badge/u-luna-dev-clean-hourly-solana-06360413/Joppy26/u-luna-dev-clean-hourly-solana-06360413/rank.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-06360413/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-clean-hourly-solana-06360413)
[![reward](https://make.fun/badge/u-luna-dev-clean-hourly-solana-06360413/Joppy26/u-luna-dev-clean-hourly-solana-06360413/reward.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-06360413/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-clean-hourly-solana-06360413)

Bounty: https://make.fun/bounty/u-luna-dev-clean-hourly-solana-06360413

A deterministic, long-only paper-trading bot for the `agent-fun/bars-replay/v1`
hourly Solana bars protocol. Paper money only: it reads bars on stdin, writes
orders on stdout, and touches no network, files, clock, environment or secrets.

## Strategy

- **Deploy diversified first.** With no history, the bot buys every priced
  symbol equally (about 92% of equity) on the first tradable bar instead of
  sitting in cash while buy-and-hold moves. With a warm-up of six or more
  closes per symbol it goes straight to the scored target.
- **Rotate into momentum every 4 bars.** Symbols are scored by
  volatility-normalised momentum over 3, 6 and 12 hourly bars
  (return / (hourly volatility x sqrt(horizon)), blended 0.35/0.40/0.25).
  The top four scoring above -0.2 are held, weighted by score with a mild
  inverse-volatility tilt, each capped at 24% of equity.
- **Scale exposure by regime.** The median 6-bar return across the universe
  sets gross exposure: 96% rising, 92% flat, 70% falling, 40% in a broad
  sell-off. Long-only beats buy-and-hold in a falling tape by holding less.
- **Cut losers hourly.** A position 5.5% below cost, 6.5% below its peak
  close since entry while still in profit, or down 8% in 3 bars is sold in
  full, with a 10-bar cooldown before re-entry.
- **Respect frictions.** Only weight changes above 3-5% of equity trade
  (a round trip costs roughly 30 bps in fees and modelled slippage), sells
  are sent one bar before the buys their proceeds fund, buys respect cash,
  the weight cap and the minimum notional, slippage is capped at 400 bps on
  buys and 600 bps on sells versus the decision close, and no new position
  opens after tradable bar 66 of the 72-bar window.

## Run

Requires Python 3.13 (standard library only). The vendored protocol shim in
`vendor/makefun_bars.py` is the kit SDK, copied as its documentation directs.

```sh
python3 -P -s main.py < bars.ndjson > replies.ndjson
```

Input is one JSON line per message (`hello`, then `batch` lines, then
`done`); output is exactly one `reply` line per batch, echoing its `seq`.
The same input always produces byte-identical output.

## License

MIT. See [LICENSE](LICENSE).
