import ReactECharts from 'echarts-for-react';

import type { KlineMarker, KlineResponse } from '../api';

type CandlePanelProps = {
  title: string;
  subtitle: string;
  data: KlineResponse | null;
  height?: number;
  showMarkers?: boolean;
};

function buildMarkerSeries(data: KlineResponse, markers: KlineMarker[]) {
  const candleMap = new Map(data.items.map((item) => [item.closeTime, item]));

  return markers
    .map((marker) => {
      const candle = candleMap.get(marker.time);
      if (!candle) {
        return null;
      }

      const isLong = marker.side === 'long';
      const price = marker.type === 'signal'
        ? isLong
          ? candle.low * 0.9985
          : candle.high * 1.0015
        : isLong
          ? candle.high * 1.001
          : candle.low * 0.999;

      return {
        value: [candle.closeTimeBj, price],
        symbol: marker.type === 'signal' ? 'triangle' : 'diamond',
        symbolSize: marker.type === 'signal' ? 13 : 11,
        symbolRotate: isLong ? 0 : 180,
        itemStyle: {
          color: marker.type === 'signal' ? (isLong ? '#f3ba2f' : '#ff6b6b') : resultColor(marker.label),
        },
        label: {
          show: true,
          position: isLong ? 'bottom' : 'top',
          formatter: `${marker.label}`,
          color: '#efe7d2',
          fontSize: 10,
          backgroundColor: 'rgba(15,19,29,0.85)',
          padding: [4, 6],
          borderRadius: 6,
        },
        tooltip: {
          formatter: `${marker.label} ${marker.detail}`,
        },
      };
    })
    .filter(Boolean);
}

function resultColor(label: string): string {
  if (label.includes('赢')) {
    return '#20c997';
  }
  if (label.includes('输')) {
    return '#ff8787';
  }
  return '#94a3b8';
}

export function CandlePanel({ title, subtitle, data, height = 360, showMarkers = false }: CandlePanelProps) {
  if (!data) {
    return <div className="chart-shell chart-loading">图表加载中...</div>;
  }

  const xAxis = data.items.map((item) => item.closeTimeBj);
  const candleValues = data.items.map((item) => [item.open, item.close, item.low, item.high]);
  const volumeValues = data.items.map((item, index) => ({
    value: item.volume,
    itemStyle: {
      color: item.close >= item.open ? '#20c997' : '#ff6b6b',
      opacity: 0.55,
    },
  }));
  const markerSeries = showMarkers ? buildMarkerSeries(data, data.markers) : [];

  return (
    <div className="chart-shell">
      <div className="panel-header">
        <div>
          <h3>{title}</h3>
          <p>{subtitle}</p>
        </div>
        <span className="panel-tag">{data.priceSource}</span>
      </div>
      <ReactECharts
        style={{ height }}
        option={{
          animation: false,
          backgroundColor: 'transparent',
          tooltip: {
            trigger: 'axis',
            axisPointer: { type: 'cross' },
            backgroundColor: 'rgba(10,12,18,0.96)',
            borderColor: '#3b3f4a',
            textStyle: { color: '#efe7d2' },
          },
          axisPointer: {
            link: [{ xAxisIndex: 'all' }],
          },
          grid: [
            { left: 14, right: 14, top: 46, height: '64%' },
            { left: 14, right: 14, top: '78%', height: '12%' },
          ],
          xAxis: [
            {
              type: 'category',
              data: xAxis,
              boundaryGap: true,
              axisLine: { lineStyle: { color: '#3b3f4a' } },
              axisLabel: { color: '#8a8f98', hideOverlap: true },
              splitLine: { show: false },
              min: 'dataMin',
              max: 'dataMax',
            },
            {
              type: 'category',
              gridIndex: 1,
              data: xAxis,
              boundaryGap: true,
              axisLine: { lineStyle: { color: '#3b3f4a' } },
              axisLabel: { show: false },
              splitLine: { show: false },
              min: 'dataMin',
              max: 'dataMax',
            },
          ],
          yAxis: [
            {
              scale: true,
              axisLine: { show: false },
              axisLabel: { color: '#8a8f98' },
              splitLine: { lineStyle: { color: 'rgba(59,63,74,0.35)' } },
              position: 'right',
            },
            {
              scale: true,
              gridIndex: 1,
              axisLine: { show: false },
              axisLabel: { color: '#69707d', show: false },
              splitLine: { show: false },
              position: 'right',
            },
          ],
          series: [
            {
              type: 'candlestick',
              data: candleValues,
              itemStyle: {
                color: '#20c997',
                color0: '#ff6b6b',
                borderColor: '#20c997',
                borderColor0: '#ff6b6b',
              },
            },
            {
              type: 'bar',
              xAxisIndex: 1,
              yAxisIndex: 1,
              data: volumeValues,
              barWidth: '58%',
            },
            {
              type: 'scatter',
              data: markerSeries,
              silent: true,
              z: 6,
            },
          ],
        }}
      />
    </div>
  );
}