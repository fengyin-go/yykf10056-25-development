#!/usr/bin/env python3
"""巡水路径场景的端到端领域校验脚本（不依赖 pytest / 网络）。

运行：
    cd backend
    .venv/bin/python scripts/verify_patrol_scenario.py

它用临时 SQLite 库完整演练题目叙述的两条路径与全部不变量：
A. 主线：断桥补报已在 → 替班经 T3 独立入口核验安全通行与隔离阀 →
   凭原派单 D-T3 提交开闸 → 水单关联独立检查并回写进度 →
   应答中断重发返回原实际时刻/实放量 → 旧班重报观察不改写放水 →
   T2 仍不可联开、另渠同名 T1 不得作为证据。
B. 备选：保留 T3 开闸申请 → T2 复勘断桥并核实两段隔离 → T2 统一安排开闸。
C. 并发：同一原派单并发提交只产生一张水单，重放返回同一实际值。
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# 必须在导入 app.* 之前指定独立数据库，避免污染交付用 runtime/。
_TMP = Path(tempfile.mkdtemp(prefix="patrol-verify-"))
os.environ["WORKBENCH_DB"] = str(_TMP / "scenario-a.sqlite3")

from app.store import store as generic_store  # noqa: E402
from app.patrol.service import PatrolService  # noqa: E402
from app.patrol.store import PatrolStore, store as patrol_store  # noqa: E402

patrol_store.sync_legacy_rows()

CHECKS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    CHECKS.append((name, bool(condition), detail))
    print(f"[{'PASS' if condition else 'FAIL'}] {name}" + (f" — {detail}" if detail and not condition else ""))
    if not condition:
        print(f"       detail: {detail}")


def section(title: str) -> None:
    print(f"\n=== {title} ===")


def flow_a() -> PatrolService:
    section("流程 A：T3 独立核验后先放水（题目主线路径）")
    svc = PatrolService()  # 使用全局单例仓库（WORKBENCH_DB 指向临时库）
    view0 = svc.view()
    s = view0["summary"]

    check("初始已有 2 条已核路段（主渠 T1 + 西岔渠同名 T1）",
          s["verified_segment_count"] == 2, str(s))
    check("初始有 1 个活跃受阻点（T2 进场桥）",
          s["active_blockage_count"] == 1, str(view0["blocked_points"]))
    blk = view0["blocked_points"][0]
    check("受阻点定位到 MAIN-T2 的断桥路段",
          blk["gate_id"] == "MAIN-T2" and blk["segment_id"] == "SEG-M-T2-BRIDGE",
          str(blk))
    check("初始可办理渠口为空（T3 尚未核验）",
          s["available_gate_count"] == 0, str([g["id"] for g in view0["available_gates"]]))

    t1_main = next(g for g in view0["gates"] if g["id"] == "MAIN-T1")
    check("旧班到过的 MAIN-T1 证据来自本渠检查 INS-M-T1-OLD",
          t1_main["qualification"]["eligible"]
          and "INS-M-T1-OLD" in t1_main["qualification"]["evidence_inspection_ids"],
          str(t1_main["qualification"]))
    other_t1 = next(g for g in view0["gates"] if g["id"] == "OTHER-T1")
    check("西岔渠同名 T1 证据独立（INS-O-T1）",
          other_t1["qualification"]["eligible"]
          and "INS-O-T1" in other_t1["qualification"]["evidence_inspection_ids"])

    try:
        svc.resolve_gate(gate_code="T1")
        check("不带渠系解析同名 T1 必须报歧义", False, "未抛歧义")
    except Exception as exc:  # noqa: BLE001
        check("不带渠系解析同名 T1 必须报歧义", getattr(exc, "code", None) == "AMBIGUOUS_GATE",
              str(exc))
    check("带渠系可精确解析另一条渠的 T1",
          svc.resolve_gate(gate_code="T1", canal="西岔渠")["id"] == "OTHER-T1")

    # 未核验先开 T3 / T2 都必须被资格规则拒绝。
    before_t3 = svc.open_gate({"dispatch_id": "D-T3", "actual_volume": 96.5})
    check("T3 独立核验前提交开闸被拒（NOT_QUALIFIED）",
          before_t3["ok"] is False and before_t3.get("code") == "NOT_QUALIFIED",
          str(before_t3)[:300])
    before_t2 = svc.open_gate({"dispatch_id": "D-T2", "actual_volume": 50})
    check("T2 断桥未复勘、两段隔离未核时开闸被拒",
          before_t2["ok"] is False and "受阻路段未复勘" in "；".join(before_t2["qualification"]["missing"]),
          str(before_t2.get("qualification", {}).get("missing")))

    # 替班走 T3 独立入口，验明安全通行与 T2–T3 分段隔离阀。
    insp = svc.create_inspection({
        "dispatch_id": "D-T3",
        "gate_id": "MAIN-T3",
        "segment_id": "SEG-M-T3-INDEP",
        "inspector": "林岭（替班）",
        "shift": "替班",
        "passage_safe": True,
        "valve_results": [
            {"valve_id": "VAL-SEG-T2T3", "isolated": True,
             "note": "经 T3 独立入口到达，阀位关闭，可阻止本次水进入 T2"}
        ],
        "note": "独立入口安全通行，隔离阀验明",
    })
    check("T3 独立核验通过且资格成立",
          insp["ok"] and insp["qualification"]["eligible"] and not insp["qualification"]["missing"],
          str(insp.get("qualification")))
    view1 = svc.view()
    check("核验后 T3 出现在可办理渠口",
          [g["id"] for g in view1["available_gates"]] == ["MAIN-T3"],
          str([g["id"] for g in view1["available_gates"]]))

    # 已领巡但未开闸时，进度待办仍为未完成、状态不是已放水。
    p3_before = next(r for r in generic_store.rows("progress") if r.get("patrol_gate_id") == "MAIN-T3")
    check("核验后、开闸前 T3 巡点仍记为已领巡未放水（不得记成已放水）",
          p3_before.get("巡水状态") == "已核验待开闸" and p3_before.get("pending") is True,
          str({k: p3_before.get(k) for k in ("巡水状态", "pending", "status")}))

    # 从灌溉安排凭原派单提交开闸。
    opened = svc.open_gate({
        "dispatch_id": "D-T3",
        "actual_volume": 96.5,
        "operator": "林岭（替班）",
        "irrigate_ref": "IRRI-20261211-T3",
        "idempotency_key": "client-k-0001",
    })
    check("T3 凭原派单开闸成功", opened["ok"] is True, str(opened)[:400])
    order = opened["order"]
    check("实办 T3 水单关联本次独立检查",
          order["inspection_id"] == insp["inspection"]["id"],
          f"order.insp={order.get('inspection_id')} insp={insp['inspection']['id']}")
    check("水单记录原实际时刻与实放量",
          bool(order.get("actual_opened_at")) and order.get("actual_volume") == 96.5
          and order.get("实际时刻") == order["actual_opened_at"]
          and order.get("实放量") == 96.5,
          str(order))
    check("开闸结果回写田管进度 1 行、灌溉安排 1 行",
          opened["writeback"] == {"progress_rows": 1, "irrigate_rows": 1},
          str(opened.get("writeback")))

    # 应答中断：重新提交同一原派单（甚至换了放量），只能拿回原水单。
    replay = svc.open_gate({"dispatch_id": "D-T3", "actual_volume": 999.0,
                            "operator": "林岭（替班）"})
    check("中断重发返回幂等重放", replay["ok"] and replay.get("replayed") is True)
    check("重放得到原实际时刻与原实放量（96.5，而非 999）",
          replay["order"]["actual_opened_at"] == order["actual_opened_at"]
          and replay["order"]["actual_volume"] == 96.5
          and replay["order"]["order_no"] == order["order_no"],
          str(replay.get("order")))
    detail = svc.dispatch_detail("D-T3")
    check("重新打开原派单可查到原实际时刻与实放量",
          detail["水单号"] == order["order_no"] and detail["实际时刻"] == order["actual_opened_at"]
          and detail["实放量"] == 96.5 and detail["water_order"] is not None)
    by_dispatch = svc.order_by_dispatch("D-T3")
    check("按派单反查水单接口一致", by_dispatch["order"]["order_no"] == order["order_no"])
    check("同一原派单只有一张水单", len(svc.orders()) == 1, str([o["id"] for o in svc.orders()]))

    # 旧班重报观察：只追加，不得改写已经发生的放水。
    before_order_json = {k: order.get(k) for k in ("actual_opened_at", "actual_volume", "order_no", "inspection_id")}
    rereport = svc.create_report({
        "gate_id": "MAIN-T2",
        "segment_id": "SEG-M-T2-BRIDGE",
        "reporter": "周德海（旧班）",
        "reporter_shift": "旧班",
        "event_type": "reobservation",
        "observation": "旧班重报观察：T2 断桥仍未修复；T3 已经放的水与本观察无关。",
    })
    check("旧班重报观察作为追加记录留痕", rereport["ok"] and rereport["report"]["kind"] == "reobservation")
    after_order = svc.order_by_dispatch("D-T3")["order"]
    after_keys = {k: after_order.get(k) for k in ("actual_opened_at", "actual_volume", "order_no", "inspection_id")}
    check("旧班重报后水单实际时刻/实放量/关联检查均未被改写",
          before_order_json == after_keys, f"before={before_order_json} after={after_keys}")
    check("补报记录数只增不减（种子 3 + 重报 1）", len(svc.reports()) == 4,
          str([r["id"] for r in svc.reports()]))

    # 进度看板：T3 已放水完成；T2 仍欠复勘且未放水；T1/另渠 T1 不混入待办。
    dash = svc.dashboard()
    todos = {t["gate_id"]: t for t in dash["patrol_todos"]}
    check("看板 T3 巡点标记已放水并挂水单",
          todos["MAIN-T3"]["patrol_status"] == "已放水" and todos["MAIN-T3"]["unfinished"] is False
          and todos["MAIN-T3"]["water_order_no"] == order["order_no"])
    check("看板 T2 仍为未完成欠复勘巡点",
          todos["MAIN-T2"]["unfinished"] is True and todos["MAIN-T2"]["patrol_status"] == "欠复勘"
          and any(d["target_id"] == "SEG-M-T2-BRIDGE" for d in todos["MAIN-T2"]["debts"]))
    debt_targets = {d["target_id"] for d in dash["recheck_debts"]}
    check("欠账明确标出 T2 断桥路段与两段隔离阀",
          {"SEG-M-T2-BRIDGE", "VAL-M-T2-UP", "VAL-M-T2-IN"} <= debt_targets,
          str(sorted(debt_targets)))

    # T2 不能照 T3 的检查联开；跨渠同名 T1 也不能充当证据。
    t2_open = svc.open_gate({"dispatch_id": "D-T2", "actual_volume": 50})
    check("T2 仍不可凭 T3 独立检查联开闸",
          t2_open["ok"] is False and t2_open.get("code") == "NOT_QUALIFIED")
    mismatch = svc.open_gate({"dispatch_id": "D-T2", "gate_id": "OTHER-T1", "actual_volume": 50})
    check("用另一条渠同名 T1 渠口提交 T2 派单被渠口-派单一致性拦截",
          mismatch["ok"] is False and mismatch.get("code") == "GATE_DISPATCH_MISMATCH",
          str(mismatch)[:200])

    p2 = next(r for r in generic_store.rows("progress") if r.get("patrol_gate_id") == "MAIN-T2")
    check("T2 进度行保持待确认/异常/未放水",
          p2["status"] == "待确认" and p2["pending"] is True and p2.get("water_order_no") is None,
          str({k: p2.get(k) for k in ("status", "pending", "water_order_no")}))
    return svc


def flow_b() -> None:
    section("流程 B：保留 T3 申请，T2 复勘并核实两段隔离后统一安排")
    repo_b = PatrolStore(str(_TMP / "scenario-b.sqlite3"))
    svc = PatrolService(repo=repo_b)
    # 给 modules 表补一份进度行，验证该路径的回写。
    with repo_b.connect() as db:
        db.execute("INSERT INTO modules(name, records) VALUES('progress', ?)",
                   (__import__("json").dumps([
                       {"id": 102, "status": "待确认", "pending": True, "abnormal": True,
                        "patrol_domain": "patrol_todo", "patrol_gate_id": "MAIN-T2",
                        "巡水状态": "欠复勘", "unfinished": True,
                        "recheck_debts": [{"type": "segment_recheck", "target_id": "SEG-M-T2-BRIDGE"}]}
                   ], ensure_ascii=False),))

    held = svc.create_application({
        "dispatch_id": "D-T3",
        "applicant": "林岭（替班）",
        "reason": "保留本次 T3 开闸申请，等 T2 复勘并核实两段隔离后统一安排。",
    })
    check("保留 T3 开闸申请成功且为 held", held["ok"] and held["application"]["status"] == "held")
    d3 = svc.find_dispatch("D-T3")
    check("保留申请后 D-T3 仍是已领巡（未记成已放水）且无水单",
          d3["status"] == "claimed" and svc.order_by_dispatch("D-T3")["order"] is None)

    recheck = svc.create_inspection({
        "kind": "recheck",
        "dispatch_id": "D-T2",
        "gate_id": "MAIN-T2",
        "segment_id": "SEG-M-T2-BRIDGE",
        "inspector": "复勘班·陈桥",
        "passage_safe": True,
        "resolve_blockage": True,
        "valve_results": [
            {"valve_id": "VAL-M-T2-UP", "isolated": True, "note": "第一段隔离阀核实关闭"},
            {"valve_id": "VAL-M-T2-IN", "isolated": True, "note": "第二段隔离阀核实关闭"},
        ],
        "note": "断桥复勘：便桥可安全通行；两段隔离均核实",
    }, kind="recheck")
    check("T2 复勘登记通过且资格成立（路段+两段隔离）",
          recheck["ok"] and recheck["qualification"]["eligible"],
          str(recheck.get("qualification", {}).get("missing")))
    blk = next(b for b in svc.blockages() if b["id"] == "BLK-M-T2-BRIDGE")
    check("断桥受阻点在复勘后解除", blk["status"] == "resolved", str(blk["status"]))

    t2_open = svc.open_gate({"dispatch_id": "D-T2", "actual_volume": 100,
                             "operator": "复勘班·陈桥"})
    check("T2 复勘后可凭原派单开闸并生成水单", t2_open["ok"], str(t2_open)[:300])
    check("T2 水单关联 T2 复勘检查（不是 T3 检查）",
          t2_open["order"]["inspection_id"] == recheck["inspection"]["id"],
          str(t2_open["order"].get("inspection_id")))
    check("T2 水单实放量为提交值", t2_open["order"]["actual_volume"] == 100)
    p2 = None
    with repo_b.connect() as db:
        import json
        rows = json.loads(db.execute("SELECT records FROM modules WHERE name='progress'").fetchone()["records"])
        p2 = next(r for r in rows if r["patrol_gate_id"] == "MAIN-T2")
    check("流程 B 进度回写 T2 已放水", p2["巡水状态"] == "已放水" and p2["pending"] is False,
          str({k: p2.get(k) for k in ("巡水状态", "pending")}))
    check("流程 B 中 T3 仍无实办水单（保留申请不自动放水）",
          svc.order_by_dispatch("D-T3")["order"] is None)


def flow_c() -> None:
    section("流程 C：并发重复提交同一原派单的幂等性")
    repo_c = PatrolStore(str(_TMP / "scenario-c.sqlite3"))
    svc = PatrolService(repo=repo_c)
    svc.create_inspection({
        "dispatch_id": "D-T3", "gate_id": "MAIN-T3", "segment_id": "SEG-M-T3-INDEP",
        "inspector": "林岭（替班）", "passage_safe": True,
        "valve_results": [{"valve_id": "VAL-SEG-T2T3", "isolated": True}],
    })
    barrier = threading.Barrier(8)

    def submit(i: int) -> dict:
        barrier.wait()
        return svc.open_gate({"dispatch_id": "D-T3", "actual_volume": 77.0 + i,
                              "idempotency_key": f"concurrent-{i}"})

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(submit, range(8)))
    oks = [r for r in results if r.get("ok")]
    orders = svc.orders()
    check("8 个并发提交全部返回成功信封", len(oks) == 8, f"ok count={len(oks)}")
    check("同一原派单只落 1 张水单", len(orders) == 1, str([o["id"] for o in orders]))
    nos = {r["order"]["order_no"] for r in oks}
    times = {r["order"]["actual_opened_at"] for r in oks}
    vols = {r["order"]["actual_volume"] for r in oks}
    winner_volume = orders[0]["actual_volume"]
    check("所有并发响应指向同一水单号/同一原实际时刻/同一实放量",
          len(nos) == 1 and len(times) == 1 and len(vols) == 1
          and vols == {winner_volume} and 77.0 <= winner_volume <= 84.0,
          f"nos={nos} times={times} vols={vols} winner={winner_volume}")
    replay_flags = sum(1 for r in oks if r.get("replayed"))
    check("除首个提交外其余均识别为重放", replay_flags >= 7, f"replayed={replay_flags}")


def main() -> int:
    flow_a()
    flow_b()
    flow_c()
    passed = sum(1 for _, ok, _ in CHECKS if ok)
    total = len(CHECKS)
    print(f"\n==== {passed}/{total} 项校验通过 ====")
    if passed != total:
        print("失败项：")
        for name, ok, detail in CHECKS:
            if not ok:
                print(f" - {name}: {detail}")
        return 1
    print("ALL PATROL SCENARIO CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
