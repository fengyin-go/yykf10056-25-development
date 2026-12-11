# 农田托管调度台

农技员编排托管田块、分配农机与作业时序，各方签收农事后按统一作业计划执行。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/views/PatrolRouteView.vue    巡水路径视图（/patrol，已核路段/受阻点/可办理渠口）
│   ├── src/data/modules.ts              20个业务模块配置
│   ├── src/api/              统一请求封装（含 patrol.ts 巡水链路）
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/routers/business.py  跨模块业务链路（含 /api/business/patrol-* 别名）
│   ├── app/routers/patrol.py    巡水路径专用接口 /api/patrol/*
│   ├── app/patrol/             巡水域：种子场景、SQLite 仓库、资格引擎与开闸幂等
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   ├── app/store.py          内存数据仓库与示例数据（SQLite JSON 模块表）
│   └── scripts/              巡水场景领域与 HTTP 验收脚本
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 田块登记 | `field` | 田块 | 田块编号、面积亩、土壤类型 |
| 农时编排 | `season` | 农时 | 农时名称、起止日期、作物类型 |
| 农机调度 | `machine` | 农机 | 农机编号、农机类型、驾驶员 |
| 作业通知 | `task` | 作业单 | 作业日期、作业类型、田块编号 |
| 耕耘记录 | `tillage` | 耕耘记录 | 作业日期、耕地深度、旋耕次数 |
| 播种记录 | `seed` | 播种记录 | 播种日期、种子品种、播种量斤 |
| 灌溉安排 | `irrigate` | 灌溉安排 | 灌溉日期、灌溉方式、水量方 |
| 施肥记录 | `fertilize` | 施肥记录 | 施肥日期、肥料种类、用量公斤 |
| 植保记录 | `pesticide` | 植保记录 | 施药日期、药剂名称、用量毫升 |
| 收获安排 | `harvest` | 收获安排 | 收获日期、预计产量、收割方式 |
| 烘干批次 | `drying` | 烘干批次 | 批次编号、进粮日期、水分率 |
| 仓储记录 | `storage` | 仓储记录 | 入库日期、仓号柜号、入库重量 |
| 品质检测 | `quality` | 品质检测 | 检测日期、样本编号、检测项目 |
| 变更签收 | `change` | 变更单 | 变更事项、影响田块、生效日期 |
| 田管进度 | `progress` | 田管进度 | 田块编号、当前阶段、完成率 |
| 农事笔记 | `note` | 农事笔记 | 记录日期、田块编号、观察内容 |
| 农技交接 | `handover` | 交接单 | 交出人员、接班农技、遗留事项 |
| 季末计划 | `seasonplan` | 季末计划 | 季度名称、耕种方案、植保方案 |
| 产量记录 | `cropyield` | 产量记录 | 田块编号、实收产量、亩产公斤 |
| 测土配方 | `soil` | 测土配方 | 采样日期、氮含量、磷含量 |

## 巡水路径视图（渠口巡水 → 凭派单开闸 → 进度回写）

田管进度看板原来只汇总各模块待办数量，缺少各田渠口的待巡水段。
本次新增独立的「巡水路径」视图（前端路由 `/patrol`，侧边栏「巡水路径」），
后端领域包 `backend/app/patrol/` 与专用路由 `backend/app/routers/patrol.py`，
并在 `/api/business/patrol-*`、`/api/business/gate-openings` 提供同构别名。

### 视图口径

`GET /api/patrol/view`（别名 `GET /api/business/patrol-route`）一次返回：

- `verified_segments` / 中文块 `巡水路径视图.已核路段`：已核到安全通行的路段（含核验人、时刻、证据检查）。
- `blocked_points` / `受阻点`：活跃受阻点（如青峰主渠 T2 进场桥断裂）及其补报来源。
- `available_gates` / `可办理渠口`：**同时**满足「同渠同口核到安全通行」与「该渠口要求的隔离阀全部核到已隔离」、
  且持有在办原派单、尚无实办水单的渠口。
- `recheck_debts` / `欠复勘账`、`patrol_todos` / `未完成巡点`：逐条标出欠哪段复勘、欠哪个隔离阀核验。

### 场景数据（启动即种子化）

- 青峰主渠 `MAIN` 上有同名编号的 `T1 / T2 / T3` 三个支渠口；西岔渠 `OTHER` 上另有一个同名 `T1`（`OTHER-T1`）。
  证据严格按 `(canal_id, gate_id)` 绑定：不带渠系解析 `T1` 会返回 `AMBIGUOUS_GATE`；
  西岔渠 T1 的检查永远不能作为青峰主渠 T1/T2/T3 的证据。
- 旧班周德海已到 `MAIN-T1`（路段 `SEG-M-T1-ROAD` 与阀 `VAL-M-T1-IN` 均有核验），
  随后补报 `MAIN-T2` 进场桥 `SEG-M-T2-BRIDGE` 断裂（受阻点 `BLK-M-T2-BRIDGE`）。
- 替班林岭已领取 `MAIN-T3` 原派单 `D-T3`（派单号 `XP-20261211-M-T3`，状态＝已领巡）。
  T3 有与断桥道路不连通的独立入口 `SEG-M-T3-INDEP`；分段隔离阀 `VAL-SEG-T2T3`
  可阻止本次 T3 放水进入 T2。
- T2 若要统一安排，必须复勘断桥（或备用便道 `SEG-M-T2-ALT`）并核实
  `VAL-M-T2-UP`、`VAL-M-T2-IN` 两段隔离。

### 关键接口（请求体同时兼容英文键与中文键）

| 用途 | 方法与路径 | 说明 |
| --- | --- | --- |
| 路径视图 | `GET /api/patrol/view?canal_id=MAIN` | 三类清单 + 资格矩阵 + 待办 + 水单 |
| 巡水看板 | `GET /api/patrol/dashboard` | 未完成巡点与欠账；也嵌入 `GET /api/business/progress-dashboard` 的 `patrol` 字段 |
| 巡查补报/重报 | `POST /api/patrol/reports`（别名 `/api/business/patrol-reports`） | 只追加事件；`event_type=reobservation` 的旧班重报不改写水单 |
| 独立核验 | `POST /api/patrol/inspections`（别名 `/api/business/patrol-inspections`） | `passage_safe` + `valve_results[{valve_id,isolated}]`，通过即更新路段/阀门状态 |
| T2 复勘 | `POST /api/patrol/rechecks`（别名 `/api/business/patrol-rechecks`） | `kind=recheck`，可解除受阻点并登记两段隔离 |
| 保留申请 | `POST /api/patrol/gate-applications` | 保留开闸申请等待统一安排；不生成水单、不记放水 |
| 凭原派单开闸 | `POST /api/patrol/gate-openings`（别名 `POST /api/business/gate-openings`） | 见下方不变量 |
| 原派单追溯 | `GET /api/patrol/dispatches/{id}`、`GET /api/patrol/orders/by-dispatch/{id}` | 返回原水单 `actual_opened_at`（实际时刻）与 `actual_volume`（实放量） |

开闸请求示例：

```json
{
  "dispatch_id": "D-T3",
  "actual_volume": 96.5,
  "operator": "林岭（替班）",
  "irrigate_ref": "IRRI-20261211-T3",
  "idempotency_key": "可选-客户端请求键"
}
```

也接受 `原派单/实放量/提交人/灌溉安排编号` 等中文键。

### 业务不变量

1. **资格门槛**：补报与开闸同时提交时，资格在开闸事务内按最新已提交状态复核；
   只有安全通行与阀门隔离都核到的支渠返回 `ok:true`，否则 HTTP 200 + `{ok:false,code:"NOT_QUALIFIED",missing:[...]}`。
2. **证据绑定**：核验、水单都绑定具体渠系+渠口；T3 的独立检查只关联 T3 水单，
   T2 不能照此联开；另一条渠的同名 T1 不构成证据。
3. **幂等与中断恢复**：水单以原派单 `dispatch_id` 为唯一锚点（数据库唯一索引 + `BEGIN IMMEDIATE`）。
   应答中断后无论重发 POST 还是重新打开原派单，都拿回同一张水单的原实际时刻与实放量，
   并发重复提交也只落一张水单。
4. **回写**：开闸成功在同一事务内把水单结果回写到通用模块 `progress` 的巡水待办行
   （状态→已确认、巡水状态→已放水、挂水单号/实际时刻/实放量/检查编号）与 `irrigate`
   对应灌溉安排；仅「已领巡」而无实办水单的 T3 在开闸前始终是未完成待办。
5. **不可改写**：补报/观察是只追加记录，任何重报都不会更新已生成水单的实际值。

### 校验脚本

```bash
cd backend
.venv/bin/python scripts/verify_patrol_scenario.py   # 44 项领域/并发/不变量断言（临时库）
# 起服务后再跑 HTTP 契约（默认 http://127.0.0.1:8000）：
WORKBENCH_DB=/tmp/patrol-check.sqlite3 .venv/bin/python -m uvicorn app.main:app --port 8124 &
.venv/bin/python scripts/verify_patrol_http.py http://127.0.0.1:8124
```

前端 `npm run build`（含 `vue-tsc` 类型检查）通过；`/patrol` 视图内置
`data-testid`（`patrol-view`、`inspect-MAIN-T3`、`open-gate-MAIN-T3`、
`form-passage`、`form-valve-VAL-SEG-T2T3`、`modal-submit`、`detail-actual-time`、
`detail-actual-volume`、`old-shift-rereport` 等）便于验收脚本操作。

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。
