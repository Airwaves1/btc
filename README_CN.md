# BTC 事件合约实时监控说明

这个项目现在的主要入口是：

```powershell
python ./main.py
```

当前运行的是 `paper` 模式，也就是模拟实盘跟踪，不会真实下单。程序会实时读取 Binance BTCUSDT K 线，按 5 分钟信号生成事件单，并在 10 分钟后判断胜负。

## 可视化看板

现在项目里额外加了一套轻量前后端，用来把实时预测、多个级别 K 线和做单点直观展示出来：

- `src/dashboard_api.py`：FastAPI 后端，复用现有 Python 策略与 ML 打分逻辑。
- `run_dashboard_api.py`：后端启动入口。
- `web/`：React + Vite 前端，主图展示 5m K 线，并叠加入场点、结算点和最新规则诊断。

### 启动后端

建议在项目根目录打开一个终端：

```powershell
python .\run_dashboard_api.py
```

默认监听：

- `http://127.0.0.1:8787`

后端会提供这些核心接口：

- `/api/dashboard/summary`：最新预测、候选信号、最近做单和最近结算
- `/api/market/klines?interval=5m&limit=180`：指定周期的实时 K 线
- `/api/prediction/latest`：直接拿最新一根已确认 K 的策略结论

### 启动前端

再开一个终端进入 `web/`：

```powershell
cd .\web
npm install
npm run dev
```

默认访问：

- `http://127.0.0.1:5173`

前端当前布局重点：

1. 主区域是 5m K 线，叠加做多/做空入场点和结算点。
2. 下方并排显示 1m 与 1h，用来观察微观节奏和大级别结构。
3. 右侧显示最新规则诊断、候选信号、最近结算和最近做单点。

如果后端地址不是默认的 `127.0.0.1:8787`，可以在启动前端前设置环境变量：

```powershell
$env:VITE_API_BASE_URL = "http://127.0.0.1:8787"
npm run dev
```

## 运行流程

启动后程序会做这些事：

1. 从 `data/raw_1y/` 读取历史数据。
2. 训练机器学习评分模型。
3. 通过 Binance futures 接口拉取最新 1m 和 5m K 线。
4. 只处理程序启动之后新收盘的 5m 信号。
5. 如果出现信号，就记录信号价、发现时市场价和一笔 10 分钟事件单。
6. 到期后用 1m K 线价格结算 win/loss。
7. 如果账户模式亏损，进入暂停状态，后续先用 paper 信号恢复。

## config.py 参数说明

`SYMBOL = "BTCUSDT"`

交易对，目前是 BTCUSDT。

`DATA_DIR = Path("data/raw_1y")`

历史训练数据目录。

`MODE = "paper"`

运行模式。现在必须保持 `paper`，不会真实下单。真实下单接口还没有启用。

`POLL_SECONDS = 5`

轮询间隔，表示每 5 秒检查一次最新行情。这个值越小，发现信号越快，但请求频率也会更高。

`CYCLES = 0`

运行次数。`0` 表示一直运行；如果设成 `1`，表示只跑一轮测试。

`LIMIT_1M = 1500`

每次拉取最近多少根 1 分钟 K 线。用于订单流特征和 10 分钟事件结算。

`LIMIT_5M = 500`

每次拉取最近多少根 5 分钟 K 线。用于生成策略信号。

`ALLOW_OVERLAP = False`

是否允许同时存在多笔未结算事件单。当前为 `False`，有未结算单时不会叠加新单。

`CANDLE_FINALIZATION_SECONDS = 2`

5 分钟 K 线收盘后额外等待多少秒再做最终判定，用来避开刚收盘时交易所数据仍在落定的窗口。

`MARKET_KLINE_SOURCE = "spot_ui"`

实时监控使用哪一类大盘 K 线。当前默认是 `spot_ui`，也就是 Binance 现货图表展示用 K 线，通常更接近 APP 里直接看到的大盘图。

可选值：

- `spot_ui`：现货展示 K 线，优先推荐
- `spot`：现货成交 K 线
- `futures_last_trade`：U 本位合约成交价 K 线

`LOG_DIR = Path("logs/live_event_monitor")`

日志输出目录。每次启动都会在里面创建一个新的时间文件夹。

`LOG_ERROR_TRACEBACKS = False`

是否记录完整错误堆栈。日常运行建议保持 `False`，日志更清爽。

`BASE_URLS = [...]`

Binance futures 行情接口列表。如果某个接口不可用，会自动尝试下一个。

`HTTP_PROXY` / `HTTPS_PROXY`

代理地址。如果本地网络访问 Binance futures 受限，需要配置代理，例如：

```python
HTTP_PROXY = "http://127.0.0.1:10808"
HTTPS_PROXY = "http://127.0.0.1:10808"
```

## runner.log 说明

`runner.log` 是给人看的运行日志。常见内容如下。

`run_dir=...`

本次运行日志目录。

`training_model data_dir=...`

正在读取历史数据并训练模型。

`model_ready model_type=hgb feature_count=32`

模型训练完成。`hgb` 是模型类型，`feature_count=32` 表示用了 32 个特征。

`market_data_base_urls=...`

当前使用的 Binance 行情接口列表。

`market_kline_source=...`

当前实时监控采用的主 K 线源。默认会显示为 `spot_ui`。

`proxy ... explicit_client_proxy=...`

当前代理配置是否生效。

`mode=paper poll_seconds=5 cycles=0 allow_overlap=False`

当前为模拟模式，每 5 秒轮询一次，一直运行，不允许重叠事件单。

`live_signal_min_close_time_bj=...`

启动后的信号门槛。程序只会处理这个北京时间之后新收盘的 5m 信号，避免重启后重复捡旧信号。

`signal action=track ...`

出现新信号，并开始跟踪一笔事件单。

`signal_delay_seconds=...`

表示从信号 5 分钟 K 线收盘，到程序真正发现这笔信号，中间过了多少秒。

`detected_market_price=...`

表示程序发现信号那一刻读取到的市场价格。

## kline_evaluations 日志补充说明

现在每条 `kline_evaluation` 除了主记录值外，还会额外带三类价格源信息：

`price_source = futures_last_trade`

表示当前策略和主 K 线记录，使用的是 Binance futures 的最后成交价 K 线。

`mark_open / mark_high / mark_low / mark_close`

表示同一根 5 分钟 K 在线性合约 `mark price` 源下的 OHLC。

`index_open / index_high / index_low / index_close`

表示同一根 5 分钟 K 在线性合约 `index price` 源下的 OHLC。

如果你看到 APP 盘面和主记录值不一致，就直接对这三组值：

1. 主记录 `open/high/low/close`
2. `mark_*`
3. `index_*`

这样可以快速判断当前 APP 页面到底贴近哪一类价格源，而不是只凭肉眼猜测。

现在每根 5 分钟 K 还会带一组中文分析字段，专门回答“为什么做 / 为什么不做”：

`conclusion_cn`

最终结论，例如 `做多`、`做空`、`不做`。

`decision_cn`

系统判定，例如 `进入候选信号`、`不做`、`基础信号出现，但特征不完整`。

`analysis_summary_cn`

一行中文总结，会同时说明多头和空头各自没过哪些条件。

`long_failed_reasons_cn` / `short_failed_reasons_cn`

分别列出做多、做空方向没通过的具体原因，例如：

- `前一根最高价没有突破布林上轨`
- `成交量没有达到放量阈值`
- `当前K线不是阴线`

`volume_threshold`

这根 K 要满足放量条件时所需要达到的最小成交量阈值。

`detected_at_display_bj` / `open_time_display_bj` / `close_time_display_bj`

紧凑北京时间格式，显示为 `月-日 时:分:秒`，比 ISO 时间更适合人工快速阅读。

`execution_slippage_bps=...`

表示发现时市场价相对信号价的方向化偏差，单位是基点。正数表示实际跟随这笔信号的价格更差。

`settled ... result=win/loss ...`

事件单到期并完成结算。

## events.jsonl 字段说明

`events.jsonl` 是结构化事件日志，一行一个 JSON。

### heartbeat

心跳日志，表示程序正在正常轮询行情。

重要字段：

`timestamp_bj`

这条日志写入的北京时间。

`cycle`

第几次轮询。

`status`

当前风控状态。

`open_positions`

当前有几笔未结算事件单。

`latest_1m_close_bj`

最新完整 1 分钟 K 线的收盘时间。

`latest_5m_close_bj`

最新完整 5 分钟 K 线的收盘时间。

`latest_1m_close_lag_seconds`

最新完整 1 分钟 K 线距离当前检测时刻落后多少秒。

`latest_5m_close_lag_seconds`

最新完整 5 分钟 K 线距离当前检测时刻落后多少秒。

`market_fetch_ms`

这一轮抓取 K 线用了多少毫秒。

`price_fetch_ms`

这一轮抓取最新市场价用了多少毫秒。

### signal

信号日志，表示策略发现一笔新事件单。

重要字段：

`action`

`track` 表示跟踪这笔单；`skip_overlap` 表示因为已有未结算单而跳过。

`execution_mode`

`account` 表示模拟账户模式下应该执行；`paper` 表示暂停期间只做纸面观察。

`side`

方向。`long` 是看涨，`short` 是看空。

`entry_price`

入场价格，也就是信号 K 线收盘价格。

`detected_at_bj`

程序真正发现这笔信号的北京时间。

`detected_market_price`

程序发现信号当时读取到的市场价。

`detected_price_gap_bps`

发现时市场价相对信号价的原始偏差，单位是基点。

`execution_slippage_bps`

按多空方向归一化后的执行偏差，正数表示实际跟随价格更差。

`signal_close_time_bj`

信号对应 5 分钟 K 线的北京时间。

`expiry_time_bj`

这笔事件单的到期北京时间，一般是信号时间后 10 分钟。

`ml_score`

机器学习模型评分，数值越高代表模型越偏向这笔信号会赢。当前主要作为记录和微调依据。

### settlement

结算日志，表示事件单到期后已经判定胜负。

重要字段：

`result`

结果。`win` 表示赢，`loss` 表示亏，`draw` 表示价格刚好不变。

`settlement_price`

结算价格。

`signed_return_pct`

按方向计算后的收益百分比。大于 0 是赢，小于 0 是亏。

`state_after`

结算后的风控状态。

`settlement_delay_seconds`

从事件到期，到程序真正完成结算，中间过了多少秒。

## state.json 说明

`state.json` 保存当前最新状态。

`status = "ACTIVE"`

正常可交易状态。新信号会以 `account` 模式跟踪。

`status = "PAUSED"`

暂停状态。通常是账户模式亏损后进入。新信号只用 `paper` 观察，等 paper 赢一笔后再恢复。

`account_loss_streak`

账户模式连续亏损次数。

`paper_win_streak`

暂停期间 paper 连续赢的次数。

`paper_trades_seen`

暂停期间已经观察过的 paper 信号数量。

`last_signal_close_time`

上一次处理过的信号 K 线时间，用于避免重复处理同一根 K 线。

`open_positions`

当前未结算的事件单列表。

## signals.csv 说明

`signals.csv` 记录所有检测到的新信号。

常用字段：

`timestamp`

程序记录信号的 UTC 时间。

`signal_close_time_bj`

信号 K 线的北京时间。

`expiry_time_bj`

事件单到期北京时间。

`execution_mode`

`account` 或 `paper`。

`side`

看涨或看空方向。

`entry_price`

信号价格。

`ml_score`

机器学习评分。

## settlements.csv 说明

`settlements.csv` 记录所有已经结算的事件单。

常用字段：

`result`

胜负结果。

`entry_price`

入场价格。

`settlement_price`

结算价格。

`signed_return_pct`

按方向计算后的涨跌幅。

`entry_time_bj` / `expiry_time_bj` / `settlement_time_bj`

北京时间版本的入场、到期、结算时间。

## 如何判断日志是否正常

正常情况：

- `runner.log` 没有持续 error。
- `events.jsonl` 持续出现 `heartbeat`。
- `latest_1m_close_bj` 会逐分钟推进。
- `latest_5m_close_bj` 会每 5 分钟推进一次。
- 没有信号时，`signals.csv` 可以暂时为空。
- 出现信号后，`open_positions` 会变成 `1`。
- 到 `expiry_time_bj` 之后，会出现 `settlement`。

需要注意的情况：

- 如果反复出现 `451` 或 `302`，说明 Binance futures 行情接口被网络限制，需要检查代理。
- 如果 `latest_1m_close_bj` 长时间不更新，说明行情可能卡住了。
- 如果 `status` 变成 `PAUSED`，说明账户模式刚亏过一笔，系统正在按风控规则暂停。

## 当前不要做的事

不要把 `MODE` 改成 `live`。当前真实下单适配器还没有接入和审核，项目只适合先跑 paper 日志观察。