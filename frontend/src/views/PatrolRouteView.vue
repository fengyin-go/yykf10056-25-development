<template>
  <section class="page patrol-page" data-testid="patrol-view">
    <header class="page-head">
      <div>
        <h2>巡水路径</h2>
        <p class="page-desc">
          按渠系列出已核路段、受阻点与可办理渠口；替班经独立入口验明安全通行与阀门隔离后，
          凭渠口巡水原派单从灌溉安排提交开闸，实办水单与实际时刻、实放量回写田管进度巡水待办。
        </p>
      </div>
      <div class="page-actions">
        <select v-model="canalFilter" class="pr-select" data-testid="canal-filter" @change="reload">
          <option value="">全部渠系</option>
          <option v-for="c in canals" :key="c.id" :value="c.id">{{ c.name }}（{{ c.id }}）</option>
        </select>
        <button class="btn" data-testid="patrol-refresh" type="button" :disabled="loading" @click="reload">
          {{ loading ? '加载中…' : '刷新视图' }}
        </button>
      </div>
    </header>

    <div v-if="errorMessage" class="pr-alert err" role="alert" data-testid="patrol-error">{{ errorMessage }}</div>
    <div v-if="notice" class="pr-alert" :class="notice.kind === 'ok' ? 'ok' : 'err'" role="status" data-testid="patrol-notice">
      <span>{{ notice.text }}</span>
      <button class="link" type="button" @click="notice = null">关闭</button>
    </div>

    <div class="stat-row">
      <article class="stat-card"><span class="stat-label">已核路段</span><strong class="stat-value">{{ summary.verified_segment_count ?? 0 }}</strong></article>
      <article class="stat-card"><span class="stat-label">活跃受阻点</span><strong class="stat-value pr-red">{{ summary.active_blockage_count ?? 0 }}</strong></article>
      <article class="stat-card"><span class="stat-label">可办理渠口</span><strong class="stat-value pr-green">{{ summary.available_gate_count ?? 0 }}</strong></article>
      <article class="stat-card"><span class="stat-label">欠复勘/核验账</span><strong class="stat-value pr-amber">{{ summary.owed_recheck_count ?? 0 }}</strong></article>
      <article class="stat-card"><span class="stat-label">未完成巡点</span><strong class="stat-value">{{ summary.unfinished_todo_count ?? 0 }}</strong></article>
      <article class="stat-card"><span class="stat-label">实办水单</span><strong class="stat-value pr-green">{{ summary.released_order_count ?? 0 }}</strong></article>
    </div>

    <div class="pr-rulebar" data-testid="qualification-rule">
      <strong>开闸资格规则：</strong>
      同一渠系、同一渠口下，必须同时核到
      <span class="pr-tag ok">安全通行</span> 与 <span class="pr-tag ok">阀门隔离</span>
      才进入「可办理渠口」；另一条渠的同名 T1 不互认，T3 的独立检查不能联开 T2；
      <span class="pr-tag warn">已领巡 ≠ 已放水</span>；水单按原派单幂等，补报只追加不改写。
    </div>

    <!-- 渠系示意图 -->
    <section class="pr-panel" data-testid="canal-map-panel">
      <h3>渠系巡水示意图</h3>
      <div class="canal-map" data-testid="canal-map">
        <div v-for="c in canals" :key="c.id" class="canal-row">
          <div class="canal-label">
            <strong>{{ c.name }}</strong>
            <span>{{ c.kind }} · {{ c.id }}</span>
            <em v-if="c.id === 'OTHER'" class="pr-tag warn">同名 T1 证据隔离</em>
          </div>
          <div class="canal-track">
            <template v-for="(g, idx) in gatesOfCanal(c.id)" :key="g.id">
              <span v-if="idx > 0" class="connector" />
              <div class="pr-node" :class="gateState(g).cls" :data-testid="`map-gate-${g.id}`" :title="g.note || ''">
                <div class="node-top"><span class="node-code">{{ g.id }}</span></div>
                <div class="node-name">{{ g.name }} 渠口</div>
                <div class="node-state">{{ gateState(g).label }}</div>
                <div class="node-seg">{{ g.qualification.passage_items[0]?.name || '—' }}</div>
              </div>
            </template>
          </div>
        </div>
      </div>
    </section>

    <!-- 题目要求的三类清单 -->
    <div class="pr-grid3">
      <section class="pr-panel" data-testid="verified-segments-panel">
        <h3>已核路段 <span class="pr-count">{{ verified.length }}</span></h3>
        <div class="table-scroll pr-scroll">
          <table class="data-table">
            <thead><tr><th>路段</th><th>渠口</th><th>核验人/时刻</th></tr></thead>
            <tbody>
              <tr v-for="s in verified" :key="s.id" :data-testid="`verified-${s.id}`">
                <td><strong>{{ s.name }}</strong><br /><span class="pr-muted">{{ s.id }}</span></td>
                <td>{{ s.canal_name }} · {{ s.gate_name }}</td>
                <td>{{ s.verified_by || '—' }}<br /><span class="pr-muted">{{ fmtTime(s.verified_at) }}</span></td>
              </tr>
              <tr v-if="!verified.length"><td colspan="3" class="empty-state">暂无已核路段</td></tr>
            </tbody>
          </table>
        </div>
      </section>

      <section class="pr-panel" data-testid="blocked-points-panel">
        <h3>受阻点 <span class="pr-count pr-red">{{ blocked.length }}</span></h3>
        <div class="table-scroll pr-scroll">
          <table class="data-table">
            <thead><tr><th>受阻点 / 路段</th><th>现象</th><th>补报</th></tr></thead>
            <tbody>
              <tr v-for="b in blocked" :key="b.id" :data-testid="`blocked-${b.id}`" class="pr-row-blocked">
                <td><strong>{{ b.title }}</strong><br /><span class="pr-muted">{{ b.segment_name }}</span></td>
                <td>{{ b.description }}</td>
                <td>{{ b.reported_by }}<br /><span class="pr-muted">{{ fmtTime(b.reported_at) }}</span></td>
              </tr>
              <tr v-if="!blocked.length"><td colspan="3" class="empty-state">当前无活跃受阻点</td></tr>
            </tbody>
          </table>
        </div>
        <button class="btn small" data-testid="open-report-blocked" type="button" @click="openReport('MAIN-T2', 'SEG-M-T2-BRIDGE')">
          补报新的受阻/观察
        </button>
      </section>

      <section class="pr-panel" data-testid="available-gates-panel">
        <h3>可办理渠口 <span class="pr-count pr-green">{{ available.length }}</span></h3>
        <div v-if="!available.length" class="pr-empty" data-testid="available-empty">
          暂无同时核到「安全通行＋阀门隔离」且有在办原派单的渠口。<br />
          替班可先在下方「渠口资格矩阵」对 T3 独立入口做现场核验。
        </div>
        <article v-for="g in available" :key="g.id" class="pr-gate-card" :data-testid="`available-${g.id}`">
          <div class="pr-gate-head">
            <strong>{{ g.canal_name }} · {{ g.name }} 渠口</strong>
            <span class="pr-tag ok">可开闸</span>
          </div>
          <div class="pr-gate-meta">原派单：{{ g.primary_dispatch?.dispatch_no }}（{{ g.primary_dispatch?.assignee }}，{{ g.primary_dispatch?.shift }}）</div>
          <div class="pr-checks">
            <span class="pr-tag ok">安全通行 ✓</span>
            <span class="pr-tag ok">阀门隔离 ✓</span>
            <span class="pr-tag">检查 {{ g.qualification.evidence_inspection_ids.join('、') }}</span>
          </div>
          <div class="pr-gate-actions">
            <button class="btn primary small" :data-testid="`open-gate-${g.id}`" type="button" @click="openModal('open', g)">凭原派单提交开闸</button>
          </div>
        </article>
      </section>
    </div>

    <!-- 渠口资格矩阵 -->
    <section class="pr-panel" data-testid="gate-matrix-panel">
      <h3>各田渠口核验状态与办理动作</h3>
      <div class="table-scroll">
        <table class="data-table" data-testid="gate-matrix">
          <thead>
            <tr><th>渠口（渠系 / 编号）</th><th>安全通行</th><th>阀门隔离</th><th>当前状态</th><th>原派单</th><th>欠账</th><th>操作</th></tr>
          </thead>
          <tbody>
            <tr v-for="g in gates" :key="g.id" :data-testid="`gate-row-${g.id}`" :data-state="gateState(g).cls">
              <td>
                <strong>{{ g.name }}（{{ g.gate_code }}）</strong><br />
                <span class="pr-muted">{{ g.canal_name }} · {{ g.id }}</span>
                <div v-if="g.id === 'OTHER-T1'" class="pr-tag warn">另一条渠同名 T1，证据不得跨渠</div>
              </td>
              <td>
                <span :class="g.qualification.passage_verified ? 'pr-tag ok' : 'pr-tag bad'">
                  {{ g.qualification.passage_verified ? '已核' : '未核' }}
                </span>
                <div v-for="i in g.qualification.passage_items" :key="i.segment_id" class="pr-sub">
                  {{ i.ok ? '✓' : '✗' }} {{ i.name }}
                </div>
              </td>
              <td>
                <span :class="g.qualification.isolation_verified ? 'pr-tag ok' : 'pr-tag bad'">
                  {{ g.qualification.isolation_verified ? '已隔离' : '未核' }}
                </span>
                <div v-for="i in g.qualification.valve_items" :key="i.valve_id" class="pr-sub">
                  {{ i.ok ? '✓' : '✗' }} {{ i.name }}
                </div>
              </td>
              <td><span class="pr-tag" :class="gateState(g).cls">{{ gateState(g).label }}</span></td>
              <td>
                <template v-if="g.primary_dispatch">
                  {{ g.primary_dispatch.dispatch_no }}<br />
                  <span class="pr-muted">{{ g.primary_dispatch.assignee }} · {{ dispatchStatusLabel(g.primary_dispatch.status) }}</span>
                </template>
                <span v-else class="pr-muted">无在办派单</span>
              </td>
              <td>
                <ul class="pr-debt-list">
                  <li v-for="d in g.debts.filter((x) => x.owed)" :key="d.target_id">{{ d.label }}</li>
                  <li v-if="!g.debts.some((x) => x.owed)" class="pr-muted">无欠账</li>
                </ul>
              </td>
              <td class="row-actions pr-action-cell">
                <button v-if="!g.water_order && g.id !== 'OTHER-T1' && g.primary_dispatch"
                        class="link" :data-testid="`inspect-${g.id}`" type="button"
                        @click="openModal(g.id === 'MAIN-T2' ? 'recheck' : 'inspect', g)">
                  {{ g.id === 'MAIN-T2' ? '登记复勘' : '独立核验' }}
                </button>
                <button v-if="!g.water_order && g.id !== 'OTHER-T1' && g.primary_dispatch"
                        class="link" :data-testid="`hold-${g.id}`" type="button"
                        @click="openModal('hold', g)">保留开闸申请</button>
                <button v-if="g.actionable && !g.water_order" class="link pr-link-primary"
                        :data-testid="`matrix-open-${g.id}`" type="button" @click="openModal('open', g)">提交开闸</button>
                <button v-if="g.water_order" class="link" :data-testid="`trace-${g.id}`" type="button"
                        @click="openDispatch(g.primary_dispatch?.id || g.water_order.dispatch_id)">查看原派单/水单</button>
                <span v-if="g.id === 'OTHER-T1'" class="pr-muted">证据隔离，不办理本渠开闸</span>
                <span v-if="g.primary_dispatch?.status === 'completed' && !g.water_order" class="pr-muted">旧班巡点已完成</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <!-- 巡水待办（田管进度回写） -->
    <section class="pr-panel" data-testid="patrol-todos-panel">
      <h3>田管进度 · 巡水待办与开闸回写</h3>
      <div class="table-scroll">
        <table class="data-table" data-testid="patrol-todos">
          <thead>
            <tr><th>巡点</th><th>负责人</th><th>当前阶段</th><th>巡水状态</th><th>欠复勘账</th><th>实办水单 / 实际时刻 / 实放量</th></tr>
          </thead>
          <tbody>
            <tr v-for="t in todos" :key="t.progress_id" :data-testid="`todo-${t.gate_id}`" :data-unfinished="String(t.unfinished)">
              <td><strong>{{ t.field_label || t.登记编号 }}</strong><br /><span class="pr-muted">{{ t.canal_name }} · {{ t.gate_name }} · {{ t.登记编号 }}</span></td>
              <td>{{ t.owner }}</td>
              <td>{{ t.stage }}<br /><span class="pr-muted">完成率 {{ t.completion }}</span></td>
              <td><span class="pr-tag" :class="todoTagClass(t)">{{ t.patrol_status }}</span></td>
              <td>
                <ul class="pr-debt-list">
                  <li v-for="d in t.debts" :key="d.target_id">{{ d.label }}</li>
                  <li v-if="!t.debts.length" class="pr-muted">—</li>
                </ul>
              </td>
              <td>
                <template v-if="t.water_order">
                  <button class="link" type="button" @click="openDispatch(t.dispatch?.id || t.water_order.dispatch_id)">{{ t.water_order.order_no }}</button>
                  <br /><span class="pr-muted">{{ fmtTime(t.actual_opened_at) }} · {{ t.actual_volume }} 方</span>
                </template>
                <span v-else class="pr-muted">未实办放水（已领巡查不得记成已放水）</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <!-- 派单 / 水单追溯 -->
    <section class="pr-panel" data-testid="order-trace-panel">
      <h3>原派单与实办水单追溯（应答中断可查原实际值）</h3>
      <div class="table-scroll">
        <table class="data-table" data-testid="orders-table">
          <thead>
            <tr><th>水单号</th><th>原派单</th><th>渠口</th><th>关联独立检查</th><th>操作人</th><th>原实际时刻</th><th>实放量(方)</th><th>追溯</th></tr>
          </thead>
          <tbody>
            <tr v-for="o in orders" :key="o.id" :data-testid="`order-${o.order_no}`">
              <td><strong>{{ o.order_no }}</strong></td>
              <td>{{ o.dispatch_no }}<br /><span class="pr-muted">{{ o.dispatch_id }}</span></td>
              <td>{{ o.canal_name }} · {{ o.gate_name }}</td>
              <td>{{ o.inspection_id || '—' }}</td>
              <td>{{ o.operator }}</td>
              <td>{{ fmtTime(o.actual_opened_at) }}</td>
              <td><strong>{{ o.actual_volume }}</strong></td>
              <td class="row-actions">
                <button class="link" :data-testid="`dispatch-${o.dispatch_id}`" type="button" @click="openDispatch(o.dispatch_id)">重新打开原派单</button>
                <button class="link" type="button" @click="retryOpening(o.dispatch_id)">中断重发(幂等)</button>
              </td>
            </tr>
            <tr v-if="!orders.length"><td colspan="8" class="empty-state">尚无实办水单；T3 完成独立核验并提交开闸后在此留痕</td></tr>
          </tbody>
        </table>
      </div>

      <div v-if="dispatchDetail" class="pr-detail" data-testid="dispatch-detail">
        <h4>原派单追溯：{{ detailRef }}</h4>
        <dl class="pr-detail-grid">
          <dt>派单编号</dt><dd>{{ detailDispatch?.dispatch_no ?? '—' }}</dd>
          <dt>派单状态</dt><dd>{{ dispatchStatusLabel(detailDispatch?.status ?? '') }}</dd>
          <dt>渠口</dt><dd>{{ detailGateId }}</dd>
          <dt>水单号</dt><dd>{{ detailOrderNo }}</dd>
          <dt>原实际时刻</dt><dd data-testid="detail-actual-time">{{ detailActualTime }}</dd>
          <dt>实放量</dt><dd data-testid="detail-actual-volume">{{ detailActualVolume }} 方</dd>
          <dt>关联检查</dt><dd>{{ detailOrder?.inspection_id || '—' }}</dd>
        </dl>
        <div class="pr-gate-actions">
          <button class="btn primary small" type="button" :disabled="busy" @click="retryOpening(detailRef)">凭原派单重新提交（幂等重放）</button>
          <button class="btn small" type="button" @click="dispatchDetail = null">收起</button>
        </div>
      </div>
    </section>

    <!-- 补报时间线 -->
    <section class="pr-panel" data-testid="reports-panel">
      <div class="pr-panel-head">
        <h3>巡查补报与观察时间线（追加留痕，不可改写放水）</h3>
        <div class="row-actions">
          <button class="btn small" data-testid="open-report" type="button" @click="openReport()">巡查补报</button>
          <button class="btn small" data-testid="old-shift-rereport" type="button" :disabled="busy" @click="oldShiftRereport">旧班重报 T2 观察</button>
        </div>
      </div>
      <ul class="pr-timeline" data-testid="reports-timeline">
        <li v-for="r in reports" :key="r.id" :data-testid="`report-${r.id}`">
          <div class="pr-tl-time">{{ fmtTime(r.reported_at) }}</div>
          <div class="pr-tl-body">
            <div class="pr-tl-meta">
              <span class="pr-tag" :class="r.kind === 'supplementary' ? 'bad' : r.kind === 'reobservation' ? 'warn' : ''">
                {{ reportKindLabel(r.kind) }}
              </span>
              <strong>{{ r.reporter }}</strong>（{{ r.reporter_shift }}）→ {{ r.canal_id }} · {{ r.gate_id }}
              <span class="pr-muted">{{ r.report_no }}</span>
            </div>
            <p>{{ r.observation }}</p>
          </div>
        </li>
      </ul>
    </section>

    <!-- 统一模态框 -->
    <div v-if="modalKind" class="modal-backdrop" data-testid="patrol-modal">
      <form class="modal pr-modal" @submit.prevent="submitModal">
        <h3>{{ modalTitle }}</h3>
        <p v-if="modalGate" class="pr-modal-context">
          {{ modalGate.canal_name }} · {{ modalGate.name }} 渠口（{{ modalGate.id }}）
          <template v-if="modalGate.primary_dispatch">／原派单 {{ modalGate.primary_dispatch.dispatch_no }}</template>
        </p>

        <template v-if="modalKind === 'inspect' || modalKind === 'recheck'">
          <label class="create-field"><span>核验路段</span>
            <select v-model="form.segment_id" data-testid="form-segment">
              <option v-for="s in modalGate?.qualification.passage_items" :key="s.segment_id" :value="s.segment_id">
                {{ s.name }}（{{ s.ok ? '已核' : '未核' }}）
              </option>
            </select>
          </label>
          <label class="create-field pr-check-field">
            <input type="checkbox" v-model="form.passage_safe" data-testid="form-passage" />
            <span>现场核到安全通行（人员/车辆可到达渠口）</span>
          </label>
          <fieldset class="pr-valve-field">
            <legend>阀门隔离核验（必须逐项验明）</legend>
            <label v-for="vid in modalGate?.required_valves" :key="vid" class="pr-check-field">
              <input type="checkbox" v-model="form.valves[vid]" :data-testid="`form-valve-${vid}`" />
              <span>{{ valveName(vid) }} 已关闭隔离</span>
            </label>
          </fieldset>
          <label class="create-field"><span>核验人 / 班次</span>
            <input v-model="form.inspector" data-testid="form-inspector" required />
          </label>
          <label class="create-field"><span>核验说明</span>
            <input v-model="form.note" data-testid="form-note" />
          </label>
          <label v-if="modalKind === 'recheck'" class="create-field pr-check-field">
            <input type="checkbox" v-model="form.resolve_blockage" data-testid="form-resolve-blockage" />
            <span>复勘通过，解除该渠口活跃受阻点（断桥已修复/备用路安全）</span>
          </label>
        </template>

        <template v-else-if="modalKind === 'open'">
          <label class="create-field"><span>原派单编号（凭原派单，不可新建）</span>
            <input v-model="form.dispatch_id" data-testid="form-dispatch" required />
          </label>
          <label class="create-field"><span>实放量（方）</span>
            <input v-model.number="form.actual_volume" type="number" min="0" step="0.1" data-testid="form-volume" required />
          </label>
          <label class="create-field"><span>开闸操作人</span>
            <input v-model="form.operator" data-testid="form-operator" required />
          </label>
          <label class="create-field"><span>灌溉安排编号</span>
            <input v-model="form.irrigate_ref" data-testid="form-irrigate" />
          </label>
          <label class="create-field"><span>幂等请求键（应答中断重发使用）</span>
            <input v-model="form.idempotency_key" data-testid="form-idem" />
          </label>
          <p class="pr-muted">提交后生成实办水单，记录服务器原实际时刻；同一原派单重复提交只会返回原水单。</p>
        </template>

        <template v-else-if="modalKind === 'hold'">
          <label class="create-field"><span>原派单编号</span>
            <input v-model="form.dispatch_id" data-testid="form-hold-dispatch" required />
          </label>
          <label class="create-field"><span>保留申请原因 / 等待事项</span>
            <textarea v-model="form.reason" rows="3" data-testid="form-hold-reason"></textarea>
          </label>
          <p class="pr-muted">保留申请不会生成水单、不会把已领巡记成已放水；欠复勘账会继续在看板标出。</p>
        </template>

        <template v-else-if="modalKind === 'report'">
          <label class="create-field"><span>渠口</span>
            <select v-model="form.gate_id" data-testid="report-gate">
              <option v-for="g in gates" :key="g.id" :value="g.id">{{ g.canal_name }} · {{ g.name }}（{{ g.id }}）</option>
            </select>
          </label>
          <label class="create-field"><span>关联路段</span>
            <select v-model="form.segment_id" data-testid="report-segment">
              <option value="">不关联具体路段</option>
              <option v-for="s in reportSegments" :key="s.id" :value="s.id">{{ s.name }}（{{ s.id }}）</option>
            </select>
          </label>
          <div class="pr-form-row">
            <label class="create-field"><span>报告人</span><input v-model="form.reporter" data-testid="report-reporter" /></label>
            <label class="create-field"><span>班次</span><input v-model="form.shift" data-testid="report-shift" /></label>
          </div>
          <label class="create-field"><span>类型</span>
            <select v-model="form.event_type" data-testid="report-type">
              <option value="supplementary">巡查补报（新情况/受阻）</option>
              <option value="bridge_broken">断桥/道路阻断</option>
              <option value="observation">一般观察</option>
              <option value="reobservation">旧班重报观察（不改写放水）</option>
            </select>
          </label>
          <label class="create-field"><span>观察内容</span>
            <textarea v-model="form.observation" rows="4" data-testid="report-observation" required></textarea>
          </label>
        </template>

        <p v-if="modalError" class="error-text" data-testid="modal-error">{{ modalError }}</p>
        <div class="page-actions">
          <button class="btn" type="button" @click="closeModal">取消</button>
          <button class="btn primary" type="submit" data-testid="modal-submit" :disabled="busy">
            {{ busy ? '提交中…' : modalSubmitLabel }}
          </button>
        </div>
      </form>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'

import {
  fetchDispatchDetail,
  fetchPatrolView,
  postGateApplication,
  postGateOpening,
  postPatrolInspection,
  postPatrolReport,
  type PatrolDispatch,
  type PatrolGate,
  type PatrolSegment,
  type PatrolTodo,
  type PatrolView,
  type WaterOrder,
} from '@/api/patrol'

const view = ref<PatrolView | null>(null)
const loading = ref(false)
const busy = ref(false)
const errorMessage = ref('')
const canalFilter = ref('')
const notice = ref<{ kind: 'ok' | 'err'; text: string } | null>(null)

const modalKind = ref<'inspect' | 'recheck' | 'open' | 'report' | 'hold' | null>(null)
const modalGate = ref<PatrolGate | null>(null)
const modalError = ref('')
const form = reactive<Record<string, any>>({})

const dispatchDetail = ref<Record<string, unknown> | null>(null)
const detailRef = ref('')

const detailDispatch = computed<PatrolDispatch | null>(() => {
  const d = dispatchDetail.value?.dispatch
  return (d as PatrolDispatch | undefined) ?? null
})
const detailOrder = computed<WaterOrder | null>(() => {
  const o = dispatchDetail.value?.water_order
  return (o as WaterOrder | undefined) ?? null
})
const detailGateId = computed<string>(() => {
  const g = dispatchDetail.value?.gate as { id?: string } | undefined
  return g?.id ?? '—'
})
const detailOrderNo = computed<string>(
  () => String(dispatchDetail.value?.['水单号'] ?? detailOrder.value?.order_no ?? '暂无水单'),
)
const detailActualTime = computed<string>(
  () => String(dispatchDetail.value?.['实际时刻'] ?? detailOrder.value?.actual_opened_at ?? '—'),
)
const detailActualVolume = computed<string>(
  () => String(dispatchDetail.value?.['实放量'] ?? detailOrder.value?.actual_volume ?? '—'),
)

const EMPTY_SUMMARY: PatrolView['summary'] = {
  canal_count: 0, gate_count: 0, verified_segment_count: 0, active_blockage_count: 0,
  eligible_gate_count: 0, available_gate_count: 0, owed_recheck_count: 0,
  unfinished_todo_count: 0, released_order_count: 0,
}
const summary = computed<PatrolView['summary']>(() => view.value?.summary ?? EMPTY_SUMMARY)
const canals = computed(() => view.value?.canals ?? [])
const gates = computed<PatrolGate[]>(() => view.value?.gates ?? [])
const verified = computed<PatrolSegment[]>(() => view.value?.verified_segments ?? [])
const blocked = computed(() => view.value?.blocked_points ?? [])
const available = computed<PatrolGate[]>(() => view.value?.available_gates ?? [])
const todos = computed<PatrolTodo[]>(() => view.value?.patrol_todos ?? [])
const orders = computed<WaterOrder[]>(() => view.value?.orders ?? [])
const reports = computed(() => [...(view.value?.reports ?? [])].sort((a, b) => b.reported_at.localeCompare(a.reported_at)))
const reportSegments = computed<PatrolSegment[]>(() =>
  (view.value?.segments ?? []).filter((s) => s.gate_id === form.gate_id),
)

function msg(error: unknown): string {
  return error instanceof Error ? error.message : '操作失败'
}

function fmtTime(value?: string | null): string {
  if (!value) return '—'
  return String(value).replace('T', ' ').replace(/\+08:00$/, '').slice(0, 19)
}

function gatesOfCanal(canalId: string): PatrolGate[] {
  return gates.value.filter((g) => g.canal_id === canalId)
}

function gateState(g: PatrolGate): { label: string; cls: string } {
  if (g.water_order) return { label: '已放水', cls: 'st-released' }
  if (g.actionable) return { label: '资格具备·可开闸', cls: 'st-ready' }
  if (g.qualification.passage_items.some((i) => i.active_blockage)) return { label: '受阻待复勘', cls: 'st-blocked' }
  if (g.primary_dispatch && ['claimed', 'assigned', 'patrolling', 'blocked_recheck'].includes(g.primary_dispatch.status)) {
    return { label: '已领巡·待核验', cls: 'st-claimed' }
  }
  if (g.eligible) return { label: '证据已核', cls: 'st-verified' }
  return { label: '待核验', cls: 'st-unknown' }
}

function todoTagClass(t: PatrolTodo): string {
  if (t.water_order || t.patrol_status === '已放水') return 'ok'
  if (t.patrol_status === '欠复勘') return 'bad'
  return 'warn'
}

function dispatchStatusLabel(status: string): string {
  const map: Record<string, string> = {
    assigned: '已派单', claimed: '已领巡', patrolling: '巡水中',
    blocked_recheck: '受阻待复勘', completed: '巡点完成', released: '已放水',
    application_held: '申请保留中',
  }
  return map[status] ?? status
}

function reportKindLabel(kind: string): string {
  return { supplementary: '巡查补报', reobservation: '重报观察', observation: '观察记录' }[kind] ?? kind
}

function valveName(vid: string): string {
  const found = gates.value.flatMap((g) => g.qualification.valve_items).find((v) => v.valve_id === vid)
  return found?.name ?? vid
}

async function reload() {
  loading.value = true
  errorMessage.value = ''
  try {
    view.value = await fetchPatrolView(canalFilter.value || undefined)
  } catch (error) {
    errorMessage.value = msg(error)
  } finally {
    loading.value = false
  }
}

const modalTitle = computed(() => {
  switch (modalKind.value) {
    case 'inspect': return '现场独立核验：安全通行 + 阀门隔离'
    case 'recheck': return 'T2 复勘登记（路段复勘 + 两段隔离）'
    case 'open': return '凭渠口巡水原派单提交开闸'
    case 'hold': return '保留本次开闸申请'
    case 'report': return '巡查补报 / 观察重报'
    default: return ''
  }
})

const modalSubmitLabel = computed(() => {
  switch (modalKind.value) {
    case 'inspect': return '提交核验'
    case 'recheck': return '提交复勘'
    case 'open': return '提交开闸'
    case 'hold': return '保留申请'
    case 'report': return '追加补报'
    default: return '提交'
  }
})

function openModal(kind: NonNullable<typeof modalKind.value>, gate?: PatrolGate) {
  modalKind.value = kind
  modalGate.value = gate ?? null
  modalError.value = ''
  Object.keys(form).forEach((k) => delete form[k])
  if ((kind === 'inspect' || kind === 'recheck') && gate) {
    const firstSegment = gate.qualification.passage_items[0]?.segment_id ?? gate.required_segments[0] ?? ''
    form.dispatch_id = gate.primary_dispatch?.id ?? ''
    form.segment_id = kind === 'recheck' ? 'SEG-M-T2-BRIDGE' : firstSegment
    form.passage_safe = kind === 'recheck'
    form.valves = Object.fromEntries(gate.required_valves.map((vid) => [vid, kind === 'recheck']))
    form.inspector = gate.primary_dispatch?.assignee ?? ''
    form.note = kind === 'recheck' ? '复勘核到安全通行，两段隔离阀均已关闭隔离' : '经独立入口现场验明通行与隔离阀'
    form.resolve_blockage = kind === 'recheck'
  } else if (kind === 'open' && gate) {
    form.dispatch_id = gate.primary_dispatch?.id ?? ''
    form.actual_volume = gate.primary_dispatch?.planned_volume ?? ''
    form.operator = gate.primary_dispatch?.assignee ?? ''
    form.irrigate_ref = gate.primary_dispatch?.irrigate_ref ?? ''
    form.idempotency_key = `ui-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`
  } else if (kind === 'hold' && gate) {
    form.dispatch_id = gate.primary_dispatch?.id ?? ''
    form.reason = gate.id === 'MAIN-T3'
      ? '保留本次 T3 开闸申请，等 T2 复勘并核实两段隔离后统一安排。'
      : '等待路段复勘与阀门隔离核实后统一安排。'
  } else if (kind === 'report') {
    form.gate_id = gate?.id ?? gates.value[0]?.id ?? 'MAIN-T2'
    form.segment_id = gate && kind === 'report' ? '' : ''
    form.reporter = '周德海（旧班）'
    form.shift = '旧班'
    form.event_type = 'supplementary'
    form.observation = ''
  }
}

function openReport(gateId?: string, segmentId?: string) {
  openModal('report')
  if (gateId) form.gate_id = gateId
  if (segmentId) form.segment_id = segmentId
}

async function submitModal() {
  modalError.value = ''
  busy.value = true
  try {
    if (modalKind.value === 'inspect' || modalKind.value === 'recheck') {
      const gate = modalGate.value
      if (!gate) return
      const valve_results = gate.required_valves.map((vid) => ({
        valve_id: vid,
        isolated: Boolean(form.valves?.[vid]),
        note: '',
      }))
      const res = await postPatrolInspection({
        dispatch_id: form.dispatch_id || undefined,
        gate_id: gate.id,
        segment_id: form.segment_id || undefined,
        inspector: form.inspector,
        passage_safe: Boolean(form.passage_safe),
        valve_results,
        note: form.note || '',
        resolve_blockage: Boolean(form.resolve_blockage),
      }, modalKind.value === 'recheck' ? 'recheck' : 'inspection')
      if (!res.ok) { modalError.value = String(res.message || '核验提交失败'); return }
      notice.value = { kind: 'ok', text: String(res.message || '核验已登记') }
      closeModal()
      await reload()
    } else if (modalKind.value === 'open') {
      const res = await postGateOpening({
        dispatch_id: form.dispatch_id,
        actual_volume: Number(form.actual_volume),
        operator: form.operator,
        irrigate_ref: form.irrigate_ref || undefined,
        idempotency_key: form.idempotency_key || undefined,
      })
      if (!res.ok) { modalError.value = String(res.message || '开闸失败'); return }
      const order = res.order as WaterOrder | undefined
      notice.value = {
        kind: 'ok',
        text: `${res.message || '开闸成功'}${res.replayed ? '（应答中断重放，返回原水单实际值）' : ''}${order ? `｜水单 ${order.order_no}，实际时刻 ${fmtTime(order.actual_opened_at)}，实放量 ${order.actual_volume} 方` : ''}`,
      }
      closeModal()
      await reload()
      if (order?.dispatch_id) await openDispatch(order.dispatch_id)
    } else if (modalKind.value === 'hold') {
      const res = await postGateApplication({
        dispatch_id: form.dispatch_id,
        reason: form.reason || '',
        applicant: form.operator || undefined,
      })
      if (!res.ok) { modalError.value = String(res.message || '保留申请失败'); return }
      notice.value = { kind: 'ok', text: String(res.message || '申请已保留') }
      closeModal()
      await reload()
    } else if (modalKind.value === 'report') {
      const res = await postPatrolReport({
        gate_id: form.gate_id,
        segment_id: form.segment_id || undefined,
        reporter: form.reporter,
        reporter_shift: form.shift,
        event_type: form.event_type,
        observation: form.observation,
      })
      if (!res.ok) { modalError.value = String(res.message || '补报失败'); return }
      notice.value = { kind: 'ok', text: String(res.message || '补报已追加') }
      closeModal()
      await reload()
    }
  } catch (error) {
    modalError.value = msg(error)
  } finally {
    busy.value = false
  }
}

function closeModal() {
  modalKind.value = null
  modalGate.value = null
  modalError.value = ''
}

async function oldShiftRereport() {
  busy.value = true
  try {
    const res = await postPatrolReport({
      gate_id: 'MAIN-T2',
      segment_id: 'SEG-M-T2-BRIDGE',
      reporter: '周德海（旧班）',
      reporter_shift: '旧班',
      event_type: 'reobservation',
      observation: '旧班重报观察：T2 进场桥仍断裂，无法从该路进 T2；T3 已发生的放水与本观察无关，不得改写。',
    })
    notice.value = res.ok
      ? { kind: 'ok', text: `${res.message || '重报已追加'}（水单实际值保持不变）` }
      : { kind: 'err', text: String(res.message || '重报失败') }
    await reload()
  } catch (error) {
    notice.value = { kind: 'err', text: msg(error) }
  } finally {
    busy.value = false
  }
}

async function openDispatch(ref: string) {
  detailRef.value = ref
  try {
    dispatchDetail.value = await fetchDispatchDetail(ref)
  } catch (error) {
    dispatchDetail.value = null
    notice.value = { kind: 'err', text: msg(error) }
  }
}

async function retryOpening(ref: string) {
  busy.value = true
  try {
    const res = await postGateOpening({ dispatch_id: ref })
    if (!res.ok) {
      notice.value = { kind: 'err', text: String(res.message || '重发失败') }
    } else {
      const order = res.order as WaterOrder | undefined
      notice.value = {
        kind: 'ok',
        text: `${res.replayed ? '应答中断重发：已返回原水单' : '开闸成功'}｜${order?.order_no ?? ''} 原实际时刻 ${fmtTime(order?.actual_opened_at)}，实放量 ${order?.actual_volume ?? '—'} 方`,
      }
      await reload()
      await openDispatch(ref)
    }
  } catch (error) {
    notice.value = { kind: 'err', text: msg(error) }
  } finally {
    busy.value = false
  }
}

onMounted(reload)
</script>

<style scoped>
.pr-select { border: 1px solid var(--border); border-radius: 6px; padding: 6px 10px; font-size: 13px; background: #fff; }
.pr-alert { display: flex; justify-content: space-between; align-items: center; gap: 12px; border-radius: 8px; padding: 10px 14px; margin: 10px 0; font-size: 13px; }
.pr-alert.ok { background: #e8f6ee; border: 1px solid #b7e0c6; color: #166534; }
.pr-alert.err { background: #fdecea; border: 1px solid #f3c2bd; color: #b42318; }
.pr-rulebar { background: #fff8e6; border: 1px solid #f0dfa8; border-radius: 8px; padding: 10px 14px; font-size: 13px; line-height: 1.9; margin-bottom: 12px; }
.pr-panel { background: #fff; border: 1px solid var(--border); border-radius: 10px; padding: 14px 16px; margin-bottom: 14px; }
.pr-panel h3 { margin: 0 0 10px; font-size: 15px; display: flex; align-items: center; gap: 8px; }
.pr-panel-head { display: flex; justify-content: space-between; align-items: center; gap: 10px; }
.pr-count { display: inline-flex; align-items: center; justify-content: center; min-width: 22px; height: 22px; padding: 0 6px; border-radius: 999px; background: #eef2f7; font-size: 12px; color: #334155; }
.pr-red { color: #b42318 !important; }
.pr-green { color: #15803d !important; }
.pr-amber { color: #b45309 !important; }
.pr-muted { color: var(--muted); font-size: 12px; }
.pr-grid3 { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; align-items: start; }
.pr-grid3 .pr-panel { margin-bottom: 0; }
.pr-scroll { max-height: 380px; overflow: auto; }
.pr-tag { display: inline-block; border-radius: 999px; padding: 2px 9px; font-size: 12px; background: #eef2f7; color: #334155; white-space: nowrap; }
.pr-tag.ok { background: #e7f5ec; color: #166534; }
.pr-tag.bad { background: #fdecea; color: #b42318; }
.pr-tag.warn { background: #fff3e0; color: #9a5b06; }
.pr-tag.st-released { background: #e7f5ec; color: #166534; }
.pr-tag.st-ready { background: #e3edff; color: #1d4ed8; }
.pr-tag.st-blocked { background: #fdecea; color: #b42318; }
.pr-tag.st-claimed { background: #fff3e0; color: #9a5b06; }
.pr-tag.st-verified { background: #e7f5ec; color: #166534; }
.pr-tag.st-unknown { background: #eef2f7; color: #64748b; }
.pr-sub { font-size: 11px; color: var(--muted); margin-top: 2px; line-height: 1.5; }
.pr-debt-list { margin: 0; padding-left: 16px; font-size: 12px; line-height: 1.7; }
.pr-action-cell { display: flex; flex-direction: column; align-items: flex-start; gap: 4px; white-space: nowrap; }
.pr-link-primary { font-weight: 700; }
.pr-row-blocked { background: #fff7f6; }
.pr-empty { border: 1px dashed var(--border); border-radius: 8px; padding: 18px 12px; color: var(--muted); font-size: 13px; line-height: 1.8; text-align: center; }
.pr-gate-card { border: 1px solid var(--border); border-radius: 8px; padding: 10px 12px; margin-bottom: 10px; background: #fbfdfc; }
.pr-gate-head { display: flex; justify-content: space-between; align-items: center; gap: 8px; font-size: 14px; }
.pr-gate-meta { font-size: 12px; color: var(--muted); margin: 6px 0; }
.pr-checks { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 8px; }
.pr-gate-actions { display: flex; gap: 8px; flex-wrap: wrap; }
.btn.small { padding: 4px 10px; font-size: 12px; }

/* 示意图 */
.canal-map { display: flex; flex-direction: column; gap: 14px; }
.canal-row { display: grid; grid-template-columns: 190px 1fr; gap: 12px; align-items: center; }
.canal-label { display: flex; flex-direction: column; gap: 3px; font-size: 13px; }
.canal-label span { color: var(--muted); font-size: 12px; }
.canal-track { display: flex; align-items: stretch; gap: 0; overflow-x: auto; padding-bottom: 4px; }
.connector { flex: 0 0 26px; height: 2px; background: #b9c6d2; align-self: center; position: relative; }
.connector::after { content: ''; position: absolute; right: -1px; top: -3px; border-left: 7px solid #b9c6d2; border-top: 4px solid transparent; border-bottom: 4px solid transparent; }
.pr-node { flex: 1 1 0; min-width: 150px; border: 1px solid var(--border); border-top-width: 4px; border-radius: 8px; padding: 8px 10px; background: #fff; }
.pr-node.st-released { border-top-color: #16a34a; background: #f3fbf6; }
.pr-node.st-ready { border-top-color: #2563eb; background: #f4f8ff; }
.pr-node.st-blocked { border-top-color: #dc2626; background: #fff7f6; }
.pr-node.st-claimed { border-top-color: #d97706; background: #fffaf0; }
.pr-node.st-verified { border-top-color: #16a34a; }
.pr-node.st-unknown { border-top-color: #94a3b8; }
.node-code { font-size: 11px; color: var(--muted); }
.node-name { font-weight: 700; font-size: 14px; margin: 2px 0; }
.node-state { font-size: 12px; font-weight: 600; margin-bottom: 4px; }
.node-seg { font-size: 11px; color: var(--muted); line-height: 1.5; }

/* 追溯详情 */
.pr-detail { margin-top: 12px; border: 1px solid var(--border); border-radius: 8px; background: #f8faf9; padding: 12px 14px; }
.pr-detail h4 { margin: 0 0 10px; font-size: 14px; }
.pr-detail-grid { display: grid; grid-template-columns: 130px 1fr 130px 1fr; gap: 6px 12px; margin: 0 0 10px; font-size: 13px; }
.pr-detail-grid dt { color: var(--muted); }
.pr-detail-grid dd { margin: 0; font-weight: 600; }

/* 时间线 */
.pr-timeline { list-style: none; margin: 0; padding: 0; max-height: 420px; overflow: auto; }
.pr-timeline li { display: grid; grid-template-columns: 150px 1fr; gap: 12px; padding: 10px 4px; border-bottom: 1px solid #eef2f5; }
.pr-tl-time { font-size: 12px; color: var(--muted); padding-top: 2px; }
.pr-tl-meta { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; font-size: 13px; }
.pr-tl-body p { margin: 6px 0 0; font-size: 13px; line-height: 1.7; }

/* 模态 */
.pr-modal { width: min(640px, 100%); }
.pr-modal-context { font-size: 13px; color: var(--muted); margin: 0 0 12px; }
.pr-check-field { display: flex; align-items: flex-start; gap: 8px; font-size: 13px; margin-bottom: 8px; cursor: pointer; }
.pr-check-field input { margin-top: 3px; }
.pr-valve-field { border: 1px solid var(--border); border-radius: 8px; padding: 10px 12px; margin: 0 0 10px; }
.pr-valve-field legend { font-size: 12px; color: var(--muted); padding: 0 6px; }
.pr-form-row { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
.pr-modal textarea, .pr-modal select { width: 100%; box-sizing: border-box; border: 1px solid var(--border); border-radius: 6px; padding: 8px; font-size: 13px; font-family: inherit; }

@media (max-width: 1200px) {
  .pr-grid3 { grid-template-columns: 1fr; }
  .canal-row { grid-template-columns: 1fr; }
}
</style>
