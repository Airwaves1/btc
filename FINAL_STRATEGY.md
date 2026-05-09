# Final BTC Event Strategy

## Settled Research Version

Use `run_final_high_winrate_strategy.py` as the research-final backtest strategy. For live testing, use `run_live_event_monitor.py --mode paper` first.

Backtest output:

- Trades: 4163 per year
- Win rate: 68.06%
- Max real consecutive losses: 1
- Event expiry: 10 minutes
- Base signal interval: 5 minutes
- Target status: passed `3000+ trades`, `win rate >= 60%`, `max consecutive losses <= 3`

Output files:

- `data/final_high_winrate_strategy/summary.csv`
- `data/final_high_winrate_strategy/BTCUSDT_5m_10m_final_high_winrate_trades.csv`

## Execution Rule

The strategy is a paper-recovery execution layer on top of the BTC 5m event-combo signal.

Parameters:

- `LOSS_CAP = 1`
- `PAPER_WINS_TO_RESUME = 1`
- `MIN_PAPER_TRADES = 1`
- `NORMAL_SCORE_THRESHOLD = 0.0`

Live behavior:

1. Trade normal strategy signals while active.
2. After any real loss, pause real trading.
3. During pause, keep tracking new signals on paper using the same expiry logic.
4. Resume real trading only after one paper-tracked signal wins.

This caps real-account losing streaks by execution control. It does not mean the underlying signal has no losing streaks.

## Live Checklist

Before real money deployment:

- Run the strategy in paper mode for at least several full market sessions.
- Include exchange fees, event-contract payout rules, and slippage in live accounting.
- Confirm close/settlement timestamps match the exchange's actual contract expiry semantics.
- Reject duplicate signals while an event contract is already active, unless overlap is intentionally enabled.
- Persist live state: active/paused status, last real trade result, paper-tracking signal, and resume condition.
- Add order-size limits and daily stop limits independent of strategy logic.
- Start with the smallest practical order size.
- Do not enable real order placement until the event-order adapter is implemented and reviewed.
- Treat paper-recovery results causally: a paper win can only resume future trades, not the same already-expired signal.

## Reproduce

Run:

```powershell
C:/dev/tools/anaconda3/Scripts/conda.exe run -p C:\dev\tools\anaconda3 --no-capture-output python c:\Users\ly134\.vscode\extensions\ms-python.python-2026.4.0-win32-x64\python_files\get_output_via_markers.py run_final_high_winrate_strategy.py
```
