export type IndicatorState = 'bearish' | 'neutral' | 'bullish' | 'unavailable';
export type Regime = 'risk-on' | 'neutral' | 'caution' | 'risk-off';

export interface Indicator {
  id: string;
  category: string;
  label: string;
  weight: number;
  value: number | boolean | string | null;
  score: -1 | 0 | 1 | null;
  state: IndicatorState;
  note: string;
  details?: Record<string, unknown>;
  asOf?: string | null;
  source?: string | null;
  change20d?: number | null;
}

export interface RiskSnapshot {
  asOf: string;
  generatedAt: string;
  composite: { score: number | null; regime: Regime | null; coverage: number; weightUsed: number; weightTotal: number };
  categories: { id: string; label: string; score: number | null; state: IndicatorState | null; weight: number; available: number; count: number }[];
  indicators: Indicator[];
  krinsky: {
    windowOpen: boolean; lastSignal: string | null; windowEnds: string | null;
    referenceLevel: number; referenceSymbol: string; referenceClose?: number; pctAboveReference?: number;
    stats: Record<string, number | string | null>; recentSignals: { date: string; windowEnds: string }[]; definition: string;
  } | null;
  burryPosture: { stance: string; ndxPuts: string | null; keptPuts: string[]; asOf: string; source?: string; verified?: boolean } | null;
  notes: { latest: NoteRef | null; today: NoteRef | null };
  sourceErrors: Record<string, string>;
  disclaimer: string;
}

export interface IndicatorHistory {
  generatedAt: string;
  indicators: { id: string; label: string; category: string }[];
  rows: { date: string; composite: number | null; regime: Regime | null; coverage: number;
          scores: Record<string, number | null>; values: Record<string, number | boolean | null>; backfilled?: boolean }[];
}

export type ScreenFlag = 'volume' | 'move' | 'gap' | 'range' | 'high52' | 'low52' | 'sma200up' | 'sma200down';

export interface ScreenStock {
  s: string; n: string; sec: string; ind: string;
  mc: number | null;      // market cap, $ millions
  p: number; r1d: number; r1w: number; z: number; rv: number; rvMax: number;
  gap: number; atr: number; dv: number; fromHi: number; fromLo: number;
  u: number; unusual: boolean; liquid: boolean; f: ScreenFlag[];
}

export interface ScreenSnapshot {
  asOf: string;
  generatedAt: string;
  window: { start: string; end: string; sessions: number; baselineSessions: number };
  universe: number; screened: number; coverage: number;
  unusualCount: number; unusualLiquidCount: number;
  thresholds: Record<string, number>;
  sectors: { sector: string; count: number; unusualLiquid: number; marketCapBn: number; r1w: number | null; r1d: number | null }[];
  fields: Record<string, string>;
  stocks: ScreenStock[];
}

export interface NoteRef { date: string; path: string; title: string }
export interface NotesIndex { generatedAt: string; notes: NoteRef[] }
