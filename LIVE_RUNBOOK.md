# Live Event Monitor Runbook

## Current Status

Use the live monitor in `paper` mode first. Real order placement is intentionally disabled until the Binance event-contract order API, payout rules, fees, and credentials are reviewed and wired into an order adapter.

The monitor does run in real time:

- Trains the model from `data/raw_1y/`
- Polls latest Binance futures 1m and 5m K lines
- Generates 5m signals
- Tracks 10-minute event expiry
- Settles account/paper positions
- Applies causal paper-recovery state transitions
- Writes detailed logs for review

## Important Correction

The previous high win-rate backtest was too optimistic for live use because a paper-tracked winning signal was allowed to resume and execute the same already-expired signal. The live monitor does not do that. A paper win only resumes trading for future signals.

With strict causal behavior, the old `4163 trades / 68.06% win rate / max streak 1` result should not be treated as live-executable.

## Configure

Edit `config.py` before running. Common fields:

- `MODE = "paper"`
- `POLL_SECONDS = 30`
- `LOG_DIR = Path("logs/live_event_monitor")`
- `BASE_URLS = [...]`
- `HTTP_PROXY` / `HTTPS_PROXY`
- `LOG_ERROR_TRACEBACKS = False`

## Run Command

From `D:\dev\web3\btc`:

```powershell
python ./main.py
```

Stop with `Ctrl+C` when you want to send me the logs.

## If Binance Returns 451

This environment currently receives HTTP `451` from Binance futures realtime K-line endpoints. Run the command from a network where Binance futures API is available, or configure your proxy/VPN before starting:

Set `HTTP_PROXY` and `HTTPS_PROXY` in `config.py`, or set them in your shell before running the command above.

You can also override the market data endpoint:

To override market data endpoints, edit `BASE_URLS` in `config.py`.

## Logs To Send Back

Each run creates a timestamped folder under `logs/live_event_monitor/`, for example:

```text
logs/live_event_monitor/20260509_104103/
```

Send these files after it runs for a while:

- `runner.log`: human-readable lifecycle and errors
- `events.jsonl`: complete structured event stream
- `state.json`: latest state and open positions
- `signals.csv`: detected signals and intended execution mode
- `settlements.csv`: settled paper/account events

## Live Mode

`--mode live` currently raises an error by design. Do not bypass this by editing code until the exchange-specific order adapter is implemented and reviewed.