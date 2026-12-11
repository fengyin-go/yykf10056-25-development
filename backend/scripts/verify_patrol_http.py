#!/usr/bin/env python3
"""巡水链路 HTTP 契约校验：对已启动的后端（默认 http://127.0.0.1:8000）
按题目叙述顺序走一遍，验证路由、中文/英文双契约、幂等与回写。

用法：
    cd backend
    ./run.sh &            # 或用临时 WORKBENCH_DB 起 8124
    .venv/bin/python scripts/verify_patrol_http.py http://127.0.0.1:8124
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request

BASE = sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "http://127.0.0.1:8000"
CHECKS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    CHECKS.append((name, bool(condition), detail))
    print(f"[{'PASS' if condition else 'FAIL'}] {name}" + (f" — {detail}" if detail and not condition else ""))


def call(method: str, path: str, body: dict | None = None, *, expect_status: int | None = None):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        f"{BASE}{path}", data=data, method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read().decode("utf-8")
            status = resp.status
    except urllib.error.HTTPError as exc:
        status = exc.code
        raw = exc.read().decode("utf-8")
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        payload = {"_raw": raw}
    if expect_status is not None:
        check(f"HTTP {method} {path} 状态码 {expect_status}", status == expect_status, f"got {status}: {raw[:200]}")
    return status, payload


def main() -> int:
    print(f"HTTP 校验目标：{BASE}")
    status, health = call("GET", "/api/health")
    check("健康检查 200", status == 200 and health.get("ok") is True, str(health))

    _, view = call("GET", "/api/patrol/view")
    check("视图含三个题目口径列表",
          all(k in view for k in ("verified_segments", "blocked_points", "available_gates"))
          and "巡水路径视图" in view, str(view.get("summary")))
    check("初始已核路段含 MAIN-T1 与西岔 T1",
          {s["id"] for s in view["verified_segments"]} == {"SEG-M-T1-ROAD", "SEG-O-T1-ROAD"})
    check("初始受阻点为 T2 断桥",
          [b["id"] for b in view["blocked_points"]] == ["BLK-M-T2-BRIDGE"])

    # 中文契约：未核验先开 T3 被拒。
    _, rejected = call("POST", "/api/patrol/gate-openings", {
        "原派单": "D-T3", "实放量": 96.5, "提交人": "林岭（替班）",
    })
    check("中文键提交：T3 核验前开闸被拒",
          rejected.get("ok") is False and rejected.get("code") == "NOT_QUALIFIED",
          str(rejected)[:300])

    # 用 /api/business 别名 + 中文键提交 T3 独立检查。
    _, insp = call("POST", "/api/business/patrol-inspections", {
        "原派单": "D-T3",
        "渠口编号": "MAIN-T3",
        "路段编号": "SEG-M-T3-INDEP",
        "核验人": "林岭（替班）",
        "班次": "替班",
        "安全通行": True,
        "阀门核验结果": [
            {"阀门编号": "VAL-SEG-T2T3", "隔离": True, "备注": "独立入口验明，可阻止水进入 T2"}
        ],
        "核验说明": "走独立入口验明隔离阀",
    })
    check("业务别名路由 + 中文键登记独立核验成功",
          insp.get("ok") is True and insp.get("qualification", {}).get("eligible") is True,
          str(insp)[:400])
    inspection_id = insp.get("inspection", {}).get("id")

    _, view2 = call("GET", "/api/business/patrol-route?canal_id=MAIN")
    check("青峰主渠视图中 T3 成为可办理渠口",
          [g["id"] for g in view2["available_gates"]] == ["MAIN-T3"],
          str([g["id"] for g in view2.get("available_gates", [])]))
    check("中文视图块「可办理渠口」含 T3",
          any(g.get("渠口编号") == "MAIN-T3" for g in view2["巡水路径视图"]["可办理渠口"]))

    # 从灌溉安排凭原派单提交开闸（英文契约 + 幂等键）。
    _, opened = call("POST", "/api/business/gate-openings", {
        "dispatch_id": "D-T3",
        "actual_volume": 96.5,
        "operator": "林岭（替班）",
        "irrigate_ref": "IRRI-20261211-T3",
        "idempotency_key": "http-client-k-1",
    })
    check("开闸成功", opened.get("ok") is True, str(opened)[:500])
    order = opened.get("order", {})
    check("水单关联本次独立检查", order.get("inspection_id") == inspection_id,
          f"{order.get('inspection_id')} != {inspection_id}")
    check("水单含原实际时刻与实放量",
          bool(order.get("actual_opened_at")) and order.get("actual_volume") == 96.5
          and order.get("实际时刻") and order.get("实放量") == 96.5)
    order_no = order.get("order_no")
    opened_at = order.get("actual_opened_at")

    # 应答中断后重发：换了实放量也必须返回原单。
    _, replay = call("POST", "/api/patrol/gate-openings", {
        "dispatch_id": "D-T3", "actual_volume": 888.0,
    })
    check("中断重发幂等且返回原实际值",
          replay.get("ok") is True and replay.get("replayed") is True
          and replay["order"]["order_no"] == order_no
          and replay["order"]["actual_opened_at"] == opened_at
          and replay["order"]["actual_volume"] == 96.5,
          str(replay)[:400])

    _, detail = call("GET", "/api/patrol/dispatches/D-T3")
    check("重新打开原派单可查原实际时刻与实放量",
          detail.get("水单号") == order_no and detail.get("实放量") == 96.5
          and detail.get("实际时刻") == opened_at)

    _, by_dispatch = call("GET", "/api/business/patrol-orders/by-dispatch/D-T3")
    check("业务别名按派单反查水单", by_dispatch.get("order", {}).get("order_no") == order_no)

    # 旧班重报观察（HTTP），不得改写水单。
    _, rereport = call("POST", "/api/patrol/reports", {
        "gate_id": "MAIN-T2",
        "segment_id": "SEG-M-T2-BRIDGE",
        "reporter": "周德海（旧班）",
        "reporter_shift": "旧班",
        "event_type": "reobservation",
        "observation": "旧班重报：T2 断桥仍在；已发生的 T3 放水记录不得改写。",
    })
    check("旧班重报追加成功", rereport.get("ok") is True and rereport["report"]["kind"] == "reobservation")
    _, after = call("GET", "/api/patrol/orders/by-dispatch/D-T3")
    check("重报后水单实际值不变",
          after["order"]["actual_opened_at"] == opened_at and after["order"]["actual_volume"] == 96.5)

    # T2 仍不可联开。
    _, t2 = call("POST", "/api/patrol/gate-openings", {"dispatch_id": "D-T2", "actual_volume": 50})
    check("T2 凭 T3 证据联开被拒", t2.get("ok") is False and t2.get("code") == "NOT_QUALIFIED",
          str(t2)[:300])

    # 进度看板（含 /api/business/progress-dashboard 嵌入巡水块）。
    _, dash = call("GET", "/api/patrol/dashboard")
    todos = {t["gate_id"]: t for t in dash["patrol_todos"]}
    check("巡水看板 T3 已放水挂单、T2 欠复勘未完成",
          todos["MAIN-T3"]["water_order_no"] == order_no and todos["MAIN-T3"]["unfinished"] is False
          and todos["MAIN-T2"]["unfinished"] is True)
    _, prog = call("GET", "/api/business/progress-dashboard")
    check("田管进度总看板嵌入巡水待办",
          len(prog.get("patrol_todos", [])) == 4 and prog["patrol"]["summary"]["released_order_count"] == 1)

    # 通用资源接口仍能看到回写后的进度行。
    _, prog_list = call("GET", "/api/progress?size=200")
    p3 = next(i for i in prog_list["items"] if i.get("patrol_gate_id") == "MAIN-T3")
    check("通用田管进度列表中 T3 行已回写为已确认/已放水",
          p3["status"] == "已确认" and p3.get("巡水状态") == "已放水"
          and p3.get("water_order_no") == order_no and p3.get("actual_volume") == 96.5)

    # 404 与歧义处理。
    status404, missing = call("GET", "/api/patrol/dispatches/NO-SUCH-DISPATCH")
    check("不存在派单返回 404", status404 == 404 and missing.get("ok") is False)
    _, ambig = call("GET", "/api/patrol/gates/T1/qualification")
    check("同名 T1 不带渠系返回歧义规则信封",
          ambig.get("ok") is False and ambig.get("code") == "AMBIGUOUS_GATE", str(ambig)[:200])

    passed = sum(1 for _, ok, _ in CHECKS if ok)
    print(f"\n==== HTTP 校验 {passed}/{len(CHECKS)} 通过 ====")
    return 0 if passed == len(CHECKS) else 1


if __name__ == "__main__":
    sys.exit(main())
