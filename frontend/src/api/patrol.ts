/** 巡水路径域 API：与后端 /api/patrol/* 契约对应，兼容 /api/business/patrol-* 别名。 */
import { request } from './client'

export interface Debt {
  type: string
  owed: boolean
  gate_id?: string
  canal_id?: string
  target_id?: string
  label: string
  detail?: string
}

export interface QualificationItem {
  segment_id?: string
  valve_id?: string
  name: string
  status?: string
  state?: string
  ok: boolean
  label: string
  active_blockage?: { blockage_id: string; title: string; description?: string } | null
  evidence_inspection_id?: string | null
  verified_by?: string | null
  verified_at?: string | null
}

export interface Qualification {
  gate_id: string
  canal_id: string
  canal_name: string
  gate_code?: string
  name?: string
  eligible: boolean
  passage_verified: boolean
  isolation_verified: boolean
  passage_items: QualificationItem[]
  valve_items: QualificationItem[]
  missing: string[]
  evidence_inspection_ids: string[]
  evidence_scope?: { canal_id: string; gate_id: string; note: string }
}

export interface PatrolGate {
  id: string
  canal_id: string
  gate_code: string
  name: string
  branch_name?: string
  required_segments: string[]
  required_valves: string[]
  note?: string
  canal_name: string
  qualification: Qualification
  eligible: boolean
  actionable: boolean
  primary_dispatch: PatrolDispatch | null
  water_order: WaterOrder | null
  debts: Debt[]
}

export interface PatrolSegment {
  id: string
  canal_id: string
  gate_id: string
  name: string
  kind: string
  status: string
  safe_passage: number | boolean
  independently_reachable: number | boolean
  verified_by?: string | null
  verified_at?: string | null
  note?: string
  canal_name?: string
  gate_name?: string
  evidence_inspection_id?: string | null
}

export interface Blockage {
  id: string
  segment_id: string
  canal_id: string
  gate_id: string
  kind: string
  title: string
  description: string
  severity: string
  status: string
  reported_by: string
  reported_at: string
  report_id?: string
  canal_name?: string
  gate_name?: string
  segment_name?: string
}

export interface PatrolValve {
  id: string
  canal_id: string
  gate_id: string
  protects_gate_id?: string | null
  name: string
  role: string
  state: string
  verified_by?: string | null
  verified_at?: string | null
  inspection_id?: string | null
  note?: string
}

export interface PatrolDispatch {
  id: string
  dispatch_no: string
  canal_id: string
  gate_id: string
  title: string
  shift: string
  assignee: string
  status: string
  claimed_at?: string
  completed_at?: string | null
  planned_volume: number
  irrigate_ref?: string
  note?: string
}

export interface PatrolReport {
  id: string
  seq: number
  report_no: string
  canal_id: string
  gate_id: string
  segment_id?: string
  blockage_id?: string | null
  reporter_shift: string
  reporter: string
  kind: string
  event_type: string
  observation: string
  reported_at: string
}

export interface PatrolInspection {
  id: string
  inspection_no: string
  kind: string
  canal_id: string
  gate_id: string
  dispatch_id?: string | null
  inspector: string
  shift: string
  route_segment_id?: string
  passage_safe: number
  valve_results: Array<{ valve_id: string; isolated: boolean; note?: string }>
  isolation_ok: number
  conclusion?: string
  checked_at: string
  note?: string
}

export interface GateApplication {
  id: string
  application_no: string
  dispatch_id: string
  gate_id: string
  canal_id: string
  mode: string
  status: string
  reason: string
  debts: Debt[]
  requested_volume?: number
  applicant?: string
  created_at: string
  water_order_id?: string | null
}

export interface WaterOrder {
  id: string
  order_no: string
  dispatch_id: string
  dispatch_no: string
  application_id?: string | null
  irrigate_ref?: string | null
  canal_id: string
  canal_name: string
  gate_id: string
  gate_code: string
  gate_name: string
  inspection_id?: string | null
  inspection_no?: string | null
  operator?: string
  requested_volume?: number | null
  actual_volume: number
  unit: string
  status: string
  status_label?: string
  requested_at?: string
  actual_opened_at: string
  idempotency_key?: string | null
  created_at: string
  水单号?: string
  实际时刻?: string
  实放量?: number
  关联独立检查?: string
}

export interface PatrolTodo {
  progress_id: number
  登记编号: string
  todo_id?: string
  gate_id: string
  gate_name?: string
  canal_id: string
  canal_name?: string
  field_label?: string
  stage?: string
  completion?: string
  owner?: string
  patrol_status?: string
  unfinished: boolean
  dispatch: PatrolDispatch | null
  debts: Array<{ type?: string; target_id?: string; label: string }>
  water_order: WaterOrder | null
  actual_opened_at?: string
  actual_volume?: number
  water_order_no?: string
}

export interface PatrolView {
  ok: boolean
  generated_at: string
  canals: Array<{ id: string; code: string; name: string; kind: string; note?: string }>
  segments: PatrolSegment[]
  valves: PatrolValve[]
  gates: PatrolGate[]
  verified_segments: PatrolSegment[]
  blocked_points: Blockage[]
  available_gates: PatrolGate[]
  recheck_debts: Debt[]
  dispatches: PatrolDispatch[]
  reports: PatrolReport[]
  inspections: PatrolInspection[]
  applications: GateApplication[]
  orders: WaterOrder[]
  patrol_todos: PatrolTodo[]
  summary: {
    canal_count: number
    gate_count: number
    verified_segment_count: number
    active_blockage_count: number
    eligible_gate_count: number
    available_gate_count: number
    owed_recheck_count: number
    unfinished_todo_count: number
    released_order_count: number
  }
  '巡水路径视图': {
    已核路段: PatrolSegment[]
    受阻点: Blockage[]
    可办理渠口: Array<Record<string, unknown>>
    欠复勘账: Debt[]
    未完成巡点: PatrolTodo[]
  }
}

export interface ActionEnvelope {
  ok: boolean
  message?: string
  code?: string
  [key: string]: unknown
}

async function send<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await request(path, init)
  const text = await response.text()
  let data: unknown = null
  try {
    data = text ? JSON.parse(text) : null
  } catch {
    throw new Error(`接口返回无法解析（HTTP ${response.status}）`)
  }
  if (!response.ok) {
    const message = (data as { message?: string })?.message ?? `接口返回 ${response.status}`
    throw new Error(message)
  }
  return data as T
}

export function fetchPatrolView(canalId?: string): Promise<PatrolView> {
  const query = canalId ? `?canal_id=${encodeURIComponent(canalId)}` : ''
  return send<PatrolView>(`/api/patrol/view${query}`)
}

export function fetchPatrolDashboard(): Promise<unknown> {
  return send('/api/patrol/dashboard')
}

export function fetchDispatchDetail(ref: string): Promise<Record<string, unknown>> {
  return send(`/api/patrol/dispatches/${encodeURIComponent(ref)}`)
}

export function fetchOrderByDispatch(ref: string): Promise<{ ok: boolean; order: WaterOrder | null }> {
  return send(`/api/patrol/orders/by-dispatch/${encodeURIComponent(ref)}`)
}

export function postPatrolReport(body: Record<string, unknown>): Promise<ActionEnvelope> {
  return send('/api/patrol/reports', { method: 'POST', body: JSON.stringify(body) })
}

export function postPatrolInspection(body: Record<string, unknown>, kind: 'inspection' | 'recheck' = 'inspection'): Promise<ActionEnvelope> {
  return send(`/api/patrol/${kind === 'recheck' ? 'rechecks' : 'inspections'}`, {
    method: 'POST',
    body: JSON.stringify(body),
  })
}

export function postGateApplication(body: Record<string, unknown>): Promise<ActionEnvelope> {
  return send('/api/patrol/gate-applications', { method: 'POST', body: JSON.stringify(body) })
}

export function postGateOpening(body: Record<string, unknown>): Promise<ActionEnvelope & {
  order?: WaterOrder
  qualification?: Qualification
  writeback?: { progress_rows: number; irrigate_rows: number }
  replayed?: boolean
  duplicated?: boolean
}> {
  return send('/api/patrol/gate-openings', { method: 'POST', body: JSON.stringify(body) })
}
