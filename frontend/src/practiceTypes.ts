import type { RiskRow, UniverseMode } from './components/UniverseRisk'
import type { SignalDecision, SignalImpact } from './components/SignalAudit'
import type { StrategyParameters } from './types'

export interface ExecutionPolicy {
  commission_rate: number
  minimum_commission: number
  sell_tax_rate: number
  slippage_bps: number
  max_participation: number
  max_position_weight: number
  cash_buffer: number
  rebalance_days: number
  daily_turnover_cap?: number | null
  max_drawdown: number
  dividend_withholding_rate: number
  dividend_tax_mode?: 'fixed' | 'cn_individual_fifo'
  rights_policy?: 'subscribe_if_funded' | 'skip'
}

export interface PracticeRequest {
  universe_mode?: UniverseMode
  name: string
  symbols: string[]
  start_date: string
  end_date: string
  parameters: StrategyParameters
  execution: ExecutionPolicy
  ai_review: boolean
  sentiment_model?: string | null
  data_as_of?: string | null
  walk_forward?: { train_sessions: number; test_sessions: number; momentum_windows: number[] } | null
}

export interface ExecutionOrder {
  id: number; date: string; signal_date: string; symbol: string; side: string
  requested: number; filled: number; price: number | null; commission: number
  tax: number; status: string; reason: string
}

export interface PracticeEvent {
  seq: number; node: string; status: string; duration_ms?: number
  started_at: string; finished_at?: string; input_hash: string
  output?: Record<string, unknown>; error?: string
}

interface ExecutionResult {
  metrics: Record<string, number | boolean>
  engine_version?: string
  equity_curve: { date: string; equity: number; benchmark: number; drawdown: number }[]
  orders: ExecutionOrder[]
  ledger: (RiskRow & { date: string; cash: number; market_value: number; equity: number; positions: Record<string, number>; risk_stop: boolean })[]
  rejection_reasons: Record<string, number>
  corporate_actions?: Array<Record<string, string | number>>
  signal_audit?: SignalDecision[]
}

export interface PracticeRun {
  id: number; task_id: number; status: string; request: PracticeRequest
  snapshot_hash: string; created_at: string; finished_at: string | null; decision?: string
  events?: PracticeEvent[]
  result?: {
    decision: string
    evidence: {
      data_quality: { passed: boolean; problems: string[]; sessions: number; coverage: Record<string, number>; membership_reports?: { date: string; eligible: string[]; total: number }[] }
      risk_gate?: { passed: boolean; reasons: string[]; ai_return_uplift: number; available_model_events: number; live_trading_approved: boolean }
      signal_impact?: SignalImpact
    }
    execution?: ExecutionResult
    walk_forward?: {
      status: string; available_sessions?: number; required_sessions?: number
      required_fits?: number; max_fits?: number
      unused_tail_sessions?: number; execution?: ExecutionResult
      windows?: Array<{
        train_start: string; train_end: string; test_start: string; test_end: string
        selected_window: number; starting_cash: number; starting_equity: number
        starting_positions: Record<string, number>; ending_equity: number; first_session_costs: number
      }>
    } | null
    comparisons?: { without_ai: Record<string, number>; double_cost: Record<string, number> }
    review?: { status: string; model: string | null; summary?: string; reason?: string; prompt_version?: string; claims?: { text: string; evidence_ids: string[] }[]; next_experiments?: string[] }
  }
}

export interface ExecutionCoverage { symbol: string; bars: number; start_date: string; end_date: string }
