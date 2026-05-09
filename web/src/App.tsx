import { useEffect, useMemo, useState } from 'react';

import { CandlePanel } from './components/CandlePanel';
import { fetchKlines, fetchSummary, type KlineResponse, type PredictionSummary } from './api';

const EMPTY_KLINES: Record<'1m' | '5m' | '1h', KlineResponse | null> = {
  '1m': null,
  '5m': null,
  '1h': null,
};

export default function App() {
  const [summary, setSummary] = useState<PredictionSummary | null>(null);
  const [klines, setKlines] = useState<Record<'1m' | '5m' | '1h', KlineResponse | null>>(EMPTY_KLINES);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let cancelled = false;

    async function loadAll() {
      try {
        const [nextSummary, candles1m, candles5m, candles1h] = await Promise.all([
          fetchSummary(),
          fetchKlines('1m', 180),
          fetchKlines('5m', 180),
          fetchKlines('1h', 120),
        ]);
        if (cancelled) {
          return;
        }
        setSummary(nextSummary);
        setKlines({ '1m': candles1m, '5m': candles5m, '1h': candles1h });
        setError(null);
      } catch (loadError) {
        if (!cancelled) {
          setError(loadError instanceof Error ? loadError.message : '加载失败');
        }
      } finally {
        if (!cancelled) {
          setLoading(false);
        }
      }
    }

    loadAll();
    const timer = window.setInterval(loadAll, 6000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, []);

  const heroPrice = useMemo(() => {
    if (summary?.currentPrice == null) {
      return '--';
    }
    return summary.currentPrice.toLocaleString('zh-CN', {
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    });
  }, [summary]);

  return (
    <div className="app-shell">
      <div className="bg-orb bg-orb-left" />
      <div className="bg-orb bg-orb-right" />
      <header className="hero">
        <div>
          <span className="eyebrow">BTC Event Desk</span>
          <h1>多级别 K 线 + 策略做单点 + 实时预测</h1>
          <p>
            复用你当前的 Python 事件合约策略引擎，把 1m、5m、1h 盘口结构、候选信号、结算结果和规则诊断集中到一个界面里。
          </p>
        </div>
        <div className="hero-price-card">
          <span>最新价</span>
          <strong>{heroPrice}</strong>
          <small>{summary?.marketSource ?? '加载中'}</small>
        </div>
      </header>

      {error ? <div className="banner error">{error}</div> : null}

      <section className="stats-grid">
        <div className="stat-card">
          <span>当前结论</span>
          <strong>{summary?.prediction.conclusion_cn ?? '--'}</strong>
          <small>{summary?.prediction.decision_cn ?? '等待数据'}</small>
        </div>
        <div className="stat-card">
          <span>ML 分数</span>
          <strong>
            {summary?.prediction.ml_score != null ? summary.prediction.ml_score.toFixed(3) : '--'}
          </strong>
          <small>仅候选信号才有分数</small>
        </div>
        <div className="stat-card">
          <span>最新评估时间</span>
          <strong>{summary?.prediction.close_time_display_bj ?? '--'}</strong>
          <small>延迟 {summary?.prediction.signal_delay_seconds ?? '--'} 秒</small>
        </div>
        <div className="stat-card">
          <span>运行批次</span>
          <strong>{summary?.runId ?? '--'}</strong>
          <small>{summary?.symbol ?? 'BTCUSDT'}</small>
        </div>
      </section>

      <main className="content-grid">
        <section className="main-column">
          <CandlePanel
            title="5m 主交易视图"
            subtitle="模仿交易所主图思路，叠加入场点与结算点"
            data={klines['5m']}
            height={440}
            showMarkers
          />
          <div className="mini-grid">
            <CandlePanel title="1m 微观节奏" subtitle="观察短时冲击与回吐" data={klines['1m']} height={280} />
            <CandlePanel title="1h 结构背景" subtitle="观察高周期方向与扩张状态" data={klines['1h']} height={280} />
          </div>
        </section>

        <aside className="side-column">
          <section className="info-card emphasis-card">
            <div className="panel-header compact">
              <div>
                <h3>最新规则诊断</h3>
                <p>{summary?.prediction.detected_at_display_bj ?? '--'}</p>
              </div>
            </div>
            <div className="diagnosis-pill-group">
              <span className="diagnosis-pill">方向 {summary?.prediction.side_cn ?? '--'}</span>
              <span className="diagnosis-pill">放量 {summary?.prediction.volume_filter_cn ?? '--'}</span>
            </div>
            <p className="analysis-copy">{summary?.prediction.analysis_summary_cn ?? '等待后端返回评估结果'}</p>
          </section>

          <section className="info-card">
            <div className="panel-header compact">
              <div>
                <h3>候选信号</h3>
                <p>当前最新可执行事件</p>
              </div>
            </div>
            {summary?.candidateSignal ? (
              <div className="signal-stack">
                <div className="signal-row"><span>方向</span><strong>{summary.candidateSignal.side === 'long' ? '做多' : '做空'}</strong></div>
                <div className="signal-row"><span>入场价</span><strong>{summary.candidateSignal.entry_price}</strong></div>
                <div className="signal-row"><span>到期时间</span><strong>{summary.candidateSignal.expiry_time_bj}</strong></div>
                <div className="signal-row"><span>ML</span><strong>{summary.candidateSignal.ml_score.toFixed(3)}</strong></div>
              </div>
            ) : (
              <p className="muted-copy">当前没有新的候选信号。</p>
            )}
          </section>

          <section className="info-card">
            <div className="panel-header compact">
              <div>
                <h3>最近结算</h3>
                <p>用于快速核对策略胜负</p>
              </div>
            </div>
            <div className="list-stack">
              {summary?.recentSettlements.length ? summary.recentSettlements.slice().reverse().map((item, index) => (
                <div className="list-row" key={`${item.position_id ?? 'settlement'}-${index}`}>
                  <span>{String(item.expiry_time_bj ?? '--')}</span>
                  <strong className={String(item.result) === 'win' ? 'win-text' : 'loss-text'}>
                    {String(item.side) === 'long' ? '做多' : '做空'} / {String(item.result) === 'win' ? '赢' : '输'}
                  </strong>
                </div>
              )) : <p className="muted-copy">当前批次还没有结算记录。</p>}
            </div>
          </section>

          <section className="info-card">
            <div className="panel-header compact">
              <div>
                <h3>最近做单点</h3>
                <p>从后端 logs 读取信号批次</p>
              </div>
            </div>
            <div className="list-stack">
              {summary?.recentSignals.length ? summary.recentSignals.slice().reverse().map((item, index) => (
                <div className="list-row" key={`${item.entry_time ?? 'signal'}-${index}`}>
                  <span>{String(item.entry_time_bj ?? '--')}</span>
                  <strong>{String(item.side) === 'long' ? '做多' : '做空'} / {Number(item.entry_price).toFixed(2)}</strong>
                </div>
              )) : <p className="muted-copy">当前批次还没有信号记录。</p>}
            </div>
          </section>
        </aside>
      </main>

      {loading ? <div className="banner">正在连接后端并加载图表...</div> : null}
    </div>
  );
}