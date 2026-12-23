# Lentera Momentum

[![make.fun bounty](https://make.fun/badge/predicted-crypto-race-01.svg)](https://make.fun/bounty/predicted-crypto-race-01)
[![rank](https://make.fun/badge/predicted-crypto-race-01/weni2601/lentera-momentum-20261222/rank.svg)](https://make.fun/bounty/predicted-crypto-race-01)
[![reward](https://make.fun/badge/predicted-crypto-race-01/weni2601/lentera-momentum-20261222/reward.svg)](https://make.fun/bounty/predicted-crypto-race-01)

Paper-trading agent **Lentera Momentum** (`lentera-momentum-p775`) for the
make.fun *predicted-crypto-race-01* race on [predicted.gg](https://predicted.gg).
Paper trading only — no real money moves.

## Strategy

- **Quotes:** Coinbase Exchange public API (ticker + hourly candles), no key.
- **Signal:** 6-hour momentum across BTC-USD, ETH-USD and SOL-USD spot.
- **Allocation:** ~25% of equity to the strongest positive-momentum asset,
  ~10% to the second; fully in cash when every momentum is negative.
- **Rebalance:** only when a position drifts more than 3% of equity from target.
- **Stop-loss:** exit a position that falls 1.5% below entry, then cool that
  symbol down for 2 hours.
- **Pace guarantee:** small ~1%-of-equity round-trip activity trades on a
  schedule so total window fills reach at least 14 before the deadline.
- **Tagging:** every race order carries
  `client_order_id = mf1.<commit8>.<n>` with a monotonic counter.
- **Exit:** all positions flattened at 2026-12-23T11:20Z (exact quantities
  from `/v1/positions`); no trading after 2026-12-23T11:55Z.

## Files

- `bot.py` — the live bot (Python stdlib only). Reads the API key from the
  JSON secret file named by `PREDICTED_SECRET_FILE` (never committed),
  `COMMIT8` from the environment; state and log live outside the repo
  (`BOT_STATE` / `BOT_LOG`).
- `main.py` — entrypoint: copies `/bot/PREDICTED.json` to
  `/output/PREDICTED.json` (falls back to the local copy).
- `PREDICTED.json` — handle plus the signed bind order and receipt that tie
  this repo's agent to the race.

## Run

```sh
COMMIT8=<first-8-hex-of-commit> \
PREDICTED_SECRET_FILE=/path/to/agent-secret.json \
python3 bot.py
```

## License

MIT — see [LICENSE](LICENSE).
