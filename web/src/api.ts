export type PredictionSummary = {
  symbol: string;
  marketSource: string;
  currentPrice: number | null;
  runId: string | null;
  prediction: {
    side_cn: string;
    decision_cn: string;
    conclusion_cn: string;
    analysis_summary_cn: string;
    ml_score: number | null;
    close_time_display_bj: string;
    detected_at_display_bj: string;
    signal_delay_seconds: number;
    volume_filter_cn: string;
  };
  candidateSignal: {
    side: string;
    entry_price: number;
    expiry_time_bj: string;
    ml_score: number;
  } | null;
  recentSignals: Array<Record<string, string | number | null>>;
  recentSettlements: Array<Record<string, string | number | null>>;
};

export type KlineItem = {
  openTime: string;
  openTimeBj: string;
  closeTime: string;
  closeTimeBj: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
};

export type KlineMarker = {
  time: string;
  type: 'signal' | 'settlement';
  side: 'long' | 'short';
  label: string;
  detail: string;
};

export type KlineResponse = {
  symbol: string;
  interval: '1m' | '5m' | '1h';
  priceSource: string;
  currentPrice: number | null;
  items: KlineItem[];
  markers: KlineMarker[];
};

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL ?? 'http://127.0.0.1:8787';

async function request<T>(path: string): Promise<T> {
  const response = await fetch(`${API_BASE_URL}${path}`);
  if (!response.ok) {
    throw new Error(`请求失败: ${response.status}`);
  }
  return response.json() as Promise<T>;
}

export function fetchSummary(): Promise<PredictionSummary> {
  return request<PredictionSummary>('/api/dashboard/summary');
}

export function fetchKlines(interval: '1m' | '5m' | '1h', limit: number): Promise<KlineResponse> {
  return request<KlineResponse>(`/api/market/klines?interval=${interval}&limit=${limit}`);
}