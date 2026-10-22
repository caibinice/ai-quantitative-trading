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
  max_drawdown: number
}

export interface PracticeRequest {
  name: string
  symbols: string[]
  start_date: string
  end_date: string
  parameters: StrategyParameters
  execution: ExecutionPolicy
  ai_review: boolean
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

export interface PracticeRun {
  id: number; task_id: number; status: string; request: PracticeRequest
  snapshot_hash: string; created_at: string; finished_at: string | null; decision?: string
  events?: PracticeEvent[]
  result?: {
    decision: string
    evidence: {
      data_quality: { passed: boolean; problems: string[]; sessions: number; coverage: Record<string, number> }
      risk_gate?: { passed: boolean; reasons: string[]; ai_return_uplift: number; available_model_events: number; live_trading_approved: boolean }
    }
    execution?: {
      metrics: Record<string, number | boolean>
      equity_curve: { date: string; equity: number; benchmark: number; drawdown: number }[]
      orders: ExecutionOrder[]
      ledger: { date: string; cash: number; market_value: number; equity: number; positions: Record<string, number>; risk_stop: boolean }[]
      rejection_reasons: Record<string, number>
    }
    comparisons?: { without_ai: Record<string, number>; double_cost: Record<string, number> }
    review?: { status: string; model: string | null; summary?: string; reason?: string; prompt_version?: string; claims?: { text: string; evidence_ids: string[] }[]; next_experiments?: string[] }
  }
}

export interface ExecutionCoverage { symbol: string; bars: number; start_date: string; end_date: string }
