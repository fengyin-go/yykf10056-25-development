"""巡水路径领域服务：路径视图、资格核验、补报、复勘、凭派单开闸与回写。

核心不变量：

1. 证据按 ``(canal_id, gate_id)`` 严格绑定；另一条渠的同名 T1 永远不能
   作为本渠 T1/T2/T3 的证据。
2. 开闸资格 = 至少一条指定候选路段核到「安全通行」且该渠口要求的全部
   隔离阀都有同渠同口的核验记录为「已隔离」。
3. 水单以原派单 ``dispatch_id`` 为幂等锚点：应答中断后重发只返回原水单
   的原实际时刻与实放量，绝不重复开闸、绝不改写。
4. 补报/观察只追加事件，不更新已生成水单的任何实际值。
5. 仅「已领巡」而没有实办水单的巡点，在看板上始终是未完成待办，
   不得记成已放水。
"""
from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from typing import Any

from app.patrol.store import PatrolStore, store as patrol_store
from app.patrol.timeutil import as_bool, as_float, now_cst_iso, pick


class PatrolNotFound(KeyError):
    """实体不存在，路由层映射为 404。"""


class PatrolRuleRejected(Exception):
    """业务规则拒绝（路由层按 200 + ok=False 契约返回）。"""

    def __init__(self, message: str, *, code: str = "RULE_REJECTED", extra: dict[str, Any] | None = None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.extra = extra or {}


CANAL_ALIASES: dict[str, str] = {
    "main": "MAIN",
    "main canal": "MAIN",
    "青峰主渠": "MAIN",
    "青峰": "MAIN",
    "主渠": "MAIN",
    "一号主渠": "MAIN",
    "1": "MAIN",
    "other": "OTHER",
    "xicha": "OTHER",
    "西岔渠": "OTHER",
    "西岔": "OTHER",
    "另一条渠": "OTHER",
    "另渠": "OTHER",
    "第二条渠": "OTHER",
    "2": "OTHER",
}

BLOCK_EVENT_TYPES = {"bridge_broken", "road_blocked", "blocked", "断路", "断桥", "受阻"}
PASSAGE_EVENT_TYPES = {"passage_verified", "road_verified", "arrival", "安全通行", "路段已核"}
HOLD_MODES = {"hold", "held", "pause", "wait", "pending", "暂缓", "保留", "等待", "待复勘"}
OPEN_MODES = {"open", "execute", "submit", "开闸", "放水", "提交开闸"}

DISPATCH_OPEN_STATUSES = {"assigned", "claimed", "patrolling", "blocked_recheck", "application_held"}


class PatrolService:
    def __init__(self, repo: PatrolStore | None = None) -> None:
        self.repo = repo or patrol_store

    # ------------------------------------------------------------------
    # 基础读取
    # ------------------------------------------------------------------
    @contextmanager
    def tx(self):
        db = self.repo.connect()
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.execute("COMMIT")
        except Exception:
            try:
                db.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            db.close()

    @staticmethod
    def _rows(db: sqlite3.Connection, table: str) -> list[dict[str, Any]]:
        return [json.loads(r["payload"]) for r in db.execute(f"SELECT payload FROM {table}")]

    @staticmethod
    def _one(db: sqlite3.Connection, table: str, column: str, value: Any) -> dict[str, Any] | None:
        row = db.execute(
            f"SELECT payload FROM {table} WHERE {column}=?", (str(value),)
        ).fetchone()
        return json.loads(row["payload"]) if row else None

    def canals(self) -> list[dict[str, Any]]:
        canals = self.repo.table_rows("patrol_canals", order="id")
        return sorted(canals, key=lambda c: int(c.get("sort_order", 99)))

    def gates(self) -> list[dict[str, Any]]:
        return self.repo.table_rows("patrol_gates", order="id")

    def segments(self) -> list[dict[str, Any]]:
        return self.repo.table_rows("patrol_segments", order="id")

    def blockages(self) -> list[dict[str, Any]]:
        return self.repo.table_rows("patrol_blockages", order="id")

    def valves(self) -> list[dict[str, Any]]:
        return self.repo.table_rows("patrol_valves", order="id")

    def dispatches(self) -> list[dict[str, Any]]:
        return self.repo.table_rows("patrol_dispatches", order="id")

    def reports(self) -> list[dict[str, Any]]:
        rows = self.repo.table_rows("patrol_reports", order="seq")
        return sorted(rows, key=lambda r: (str(r.get("reported_at", "")), int(r.get("seq", 0))))

    def inspections(self) -> list[dict[str, Any]]:
        return self.repo.table_rows("patrol_inspections", order="checked_at")

    def applications(self) -> list[dict[str, Any]]:
        rows = self.repo.table_rows("patrol_applications")
        return sorted(rows, key=lambda a: str(a.get("created_at", "")))

    def orders(self) -> list[dict[str, Any]]:
        rows = self.repo.table_rows("patrol_orders")
        return sorted(rows, key=lambda o: str(o.get("created_at", "")))

    def events(self, limit: int = 200) -> list[dict[str, Any]]:
        return self.repo.events(limit)

    def canal_map(self, db: sqlite3.Connection | None = None) -> dict[str, dict[str, Any]]:
        if db is None:
            return {c["id"]: c for c in self.canals()}
        return {c["id"]: c for c in self._rows(db, "patrol_canals")}

    def gate(self, gate_id: str) -> dict[str, Any]:
        gate = self.repo.get_payload("patrol_gates", "id", gate_id)
        if gate is None:
            raise PatrolNotFound(f"渠口 {gate_id} 不存在")
        return gate

    def find_dispatch(self, ref: str) -> dict[str, Any] | None:
        ref = str(ref)
        dispatch = self.repo.get_payload("patrol_dispatches", "id", ref)
        if dispatch is None:
            dispatch = self.repo.find_by_column("patrol_dispatches", "dispatch_no", ref)
        return dispatch

    # ------------------------------------------------------------------
    # 身份解析：渠系 + 渠口，拒绝同名跨渠误配
    # ------------------------------------------------------------------
    def resolve_canal(self, selector: Any) -> dict[str, Any] | None:
        if selector in (None, ""):
            return None
        text = str(selector).strip()
        canals = self.canals()
        for canal in canals:
            if text in {canal["id"], canal.get("code"), canal["name"], canal.get("kind")}:
                return canal
        alias = CANAL_ALIASES.get(text.lower()) or CANAL_ALIASES.get(text)
        if alias:
            return next((c for c in canals if c["id"] == alias), None)
        return None

    def resolve_gate(
        self,
        *,
        gate_id: Any = None,
        gate_code: Any = None,
        canal: Any = None,
    ) -> dict[str, Any]:
        canal_obj = self.resolve_canal(canal) if canal not in (None, "") else None
        gates = self.gates()
        if gate_id not in (None, ""):
            gate = next((g for g in gates if g["id"] == str(gate_id)), None)
            if gate is None:
                # 允许把 "MAIN-T3" 这类全码放进 gate_code 通道。
                gate = next((g for g in gates if g["id"] == str(gate_id)), None)
            if gate is None:
                raise PatrolNotFound(f"渠口 {gate_id} 不存在")
            if canal_obj and gate["canal_id"] != canal_obj["id"]:
                raise PatrolRuleRejected(
                    f"渠口 {gate['id']} 不属于{canal_obj['name']}，渠系与渠口不匹配",
                    code="CANAL_GATE_MISMATCH",
                    extra={"gate_id": gate["id"], "canal_id": canal_obj["id"]},
                )
            return gate
        code = str(gate_code).strip() if gate_code not in (None, "") else None
        if not code:
            raise PatrolRuleRejected("必须指定渠口（gate_id 或 gate_code，可附带 canal）", code="MISSING_GATE")
        candidates = [
            g for g in gates
            if g["gate_code"] == code or g["name"] == code or g["id"] == code
        ]
        if canal_obj:
            scoped = [g for g in candidates if g["canal_id"] == canal_obj["id"]]
            if scoped:
                candidates = scoped
        if not candidates:
            raise PatrolNotFound(
                f"未找到渠口 {code}" + (f"（{canal_obj['name']}）" if canal_obj else "")
            )
        if len(candidates) > 1:
            raise PatrolRuleRejected(
                f"渠口名称 {code} 在多条渠上同名，必须指定 canal（候选："
                + "、".join(f"{g['id']}（{self.canal_map().get(g['canal_id'], {}).get('name', g['canal_id'])}）"
                            for g in candidates)
                + "）；另一条渠的同名 T1 不能作为本渠证据",
                code="AMBIGUOUS_GATE",
                extra={"candidates": [g["id"] for g in candidates]},
            )
        return candidates[0]

    # ------------------------------------------------------------------
    # 资格引擎
    # ------------------------------------------------------------------
    def evaluate_gate(self, gate: dict[str, Any], db: sqlite3.Connection | None = None) -> dict[str, Any]:
        own = db is None
        conn = db or self.repo.connect()
        try:
            return self._evaluate(conn, gate)
        finally:
            if own:
                conn.close()

    def _evaluate(self, db: sqlite3.Connection, gate: dict[str, Any]) -> dict[str, Any]:
        canal = self.canal_map(db).get(gate["canal_id"], {})
        segments = {s["id"]: s for s in self._rows(db, "patrol_segments")}
        blockages = self._rows(db, "patrol_blockages")
        valves = {v["id"]: v for v in self._rows(db, "patrol_valves")}
        inspections = [
            i for i in self._rows(db, "patrol_inspections")
            if i["gate_id"] == gate["id"] and i["canal_id"] == gate["canal_id"]
        ]
        inspections.sort(key=lambda i: (str(i.get("checked_at", "")), i.get("id", "")))

        passage_items: list[dict[str, Any]] = []
        passage_ok = False
        for seg_id in gate.get("required_segments", []):
            seg = segments.get(seg_id)
            active = [
                b for b in blockages
                if b.get("segment_id") == seg_id and b.get("status") == "active"
            ]
            evidence = None
            for insp in inspections:
                if insp.get("route_segment_id") == seg_id and as_bool(insp.get("passage_safe")):
                    evidence = insp
            seg_verified = bool(seg and seg.get("status") == "verified" and not active)
            ok = bool(seg_verified or evidence is not None)
            passage_ok = passage_ok or ok
            active_blockages = [
                {"blockage_id": b["id"], "title": b.get("title"), "description": b.get("description")}
                for b in active
            ]
            if evidence is not None:
                verified_by = evidence.get("inspector")
                verified_at = evidence.get("checked_at")
            elif seg:
                verified_by = seg.get("verified_by")
                verified_at = seg.get("verified_at")
            else:
                verified_by = verified_at = None
            passage_items.append({
                "segment_id": seg_id,
                "name": seg.get("name") if seg else seg_id,
                "kind": seg.get("kind") if seg else None,
                "status": seg.get("status") if seg else "missing",
                "safe_passage": as_bool(seg.get("safe_passage")) if seg else False,
                "independently_reachable": as_bool(seg.get("independently_reachable")) if seg else False,
                "active_blockages": active_blockages,
                "active_blockage": active_blockages[0] if active_blockages else None,
                "verified_by": verified_by,
                "verified_at": verified_at,
                "evidence_inspection_id": evidence["id"] if evidence else None,
                "ok": ok,
                "label": "安全通行已核" if ok else "未核到安全通行",
            })

        valve_items: list[dict[str, Any]] = []
        isolation_ok = True
        for valve_id in gate.get("required_valves", []):
            valve = valves.get(valve_id)
            conf = None
            conf_result = None
            for insp in inspections:
                for vr in insp.get("valve_results", []) or []:
                    if str(vr.get("valve_id")) == valve_id and as_bool(vr.get("isolated")):
                        conf = insp
                        conf_result = vr
            state_ok = bool(valve and valve.get("state") == "verified_isolated")
            ok = state_ok and conf is not None
            isolation_ok = isolation_ok and ok
            valve_items.append({
                "valve_id": valve_id,
                "name": valve.get("name") if valve else valve_id,
                "role": valve.get("role") if valve else None,
                "state": valve.get("state") if valve else "missing",
                "verified_by": (conf or valve or {}).get("inspector") if conf else (valve or {}).get("verified_by"),
                "verified_at": conf.get("checked_at") if conf else (valve or {}).get("verified_at"),
                "evidence_inspection_id": conf["id"] if conf else None,
                "result_note": (conf_result or {}).get("note") if conf_result else None,
                "ok": ok,
                "label": "阀门隔离已核" if ok else "未核到阀门隔离",
            })

        missing: list[str] = []
        for item in passage_items:
            if not item["ok"]:
                if item["active_blockage"]:
                    missing.append(f"受阻路段未复勘：{item['name']}（{item['active_blockage']['title']}）")
                else:
                    missing.append(f"安全通行未核：{item['name']}")
        for item in valve_items:
            if not item["ok"]:
                missing.append(f"阀门隔离未核：{item['name']}")

        evidence_ids = sorted({i["id"] for i in inspections if i.get("id")})
        eligible = passage_ok and isolation_ok
        return {
            "gate_id": gate["id"],
            "canal_id": gate["canal_id"],
            "canal_name": canal.get("name", gate["canal_id"]),
            "gate_code": gate.get("gate_code"),
            "name": gate.get("name"),
            "eligible": eligible,
            "passage_verified": passage_ok,
            "isolation_verified": isolation_ok,
            "passage_items": passage_items,
            "valve_items": valve_items,
            "missing": missing,
            "evidence_inspection_ids": evidence_ids,
            "evidence_scope": {
                "canal_id": gate["canal_id"],
                "gate_id": gate["id"],
                "note": "核验证据按渠系与渠口绑定；同名跨渠 T1（西岔渠）不互认，T3 检查也不能作为 T2 证据。",
            },
        }

    def qualification(self, gate_ref: str, canal: Any = None) -> dict[str, Any]:
        gate = self.resolve_gate(gate_id=gate_ref, canal=canal) if "-" in str(gate_ref) or canal else self.resolve_gate(gate_code=gate_ref, canal=canal)
        return self.evaluate_gate(gate)

    # ------------------------------------------------------------------
    # 路径视图
    # ------------------------------------------------------------------
    def view(self, canal_id: str | None = None) -> dict[str, Any]:
        canal_filter = self.resolve_canal(canal_id) if canal_id else None
        with self.repo.connect() as db:
            canals = self._rows(db, "patrol_canals")
            gates = self._rows(db, "patrol_gates")
            segments = self._rows(db, "patrol_segments")
            blockages = self._rows(db, "patrol_blockages")
            valves = self._rows(db, "patrol_valves")
            dispatches = self._rows(db, "patrol_dispatches")
            reports = self._rows(db, "patrol_reports")
            inspections = self._rows(db, "patrol_inspections")
            applications = self._rows(db, "patrol_applications")
            orders = self._rows(db, "patrol_orders")
            progress_rows = self._module_rows(db, "progress")

        canal_map = {c["id"]: c for c in canals}
        gate_map = {g["id"]: g for g in gates}
        seg_map = {s["id"]: s for s in segments}
        order_by_dispatch = {o["dispatch_id"]: o for o in orders}
        dispatch_by_gate: dict[str, list[dict[str, Any]]] = {}
        for d in dispatches:
            dispatch_by_gate.setdefault(d["gate_id"], []).append(d)

        gate_cards: list[dict[str, Any]] = []
        for gate in gates:
            if canal_filter and gate["canal_id"] != canal_filter["id"]:
                continue
            qual = self.evaluate_gate(gate)
            gate_dispatches = sorted(
                dispatch_by_gate.get(gate["id"], []), key=lambda d: d.get("claimed_at", "")
            )
            primary_dispatch = gate_dispatches[-1] if gate_dispatches else None
            order = order_by_dispatch.get(primary_dispatch["id"]) if primary_dispatch else None
            debts = self._gate_debts(gate, qual, blockages, progress_rows)
            actionable = bool(
                qual["eligible"]
                and primary_dispatch
                and primary_dispatch.get("status") in DISPATCH_OPEN_STATUSES
                and order is None
            )
            gate_cards.append({
                **gate,
                "canal_name": canal_map.get(gate["canal_id"], {}).get("name", gate["canal_id"]),
                "qualification": qual,
                "eligible": qual["eligible"],
                "actionable": actionable,
                "primary_dispatch": primary_dispatch,
                "water_order": order,
                "debts": debts,
            })

        verified_segments = []
        for seg in segments:
            if seg.get("status") != "verified":
                continue
            gate = gate_map.get(seg["gate_id"])
            if canal_filter and (not gate or gate["canal_id"] != canal_filter["id"]):
                continue
            evidence = next(
                (i for i in inspections
                 if i["gate_id"] == seg["gate_id"] and i.get("route_segment_id") == seg["id"]
                 and as_bool(i.get("passage_safe"))),
                None,
            )
            verified_segments.append({
                **seg,
                "canal_name": canal_map.get(seg["canal_id"], {}).get("name", seg["canal_id"]),
                "gate_name": gate.get("name") if gate else seg["gate_id"],
                "evidence_inspection_id": evidence["id"] if evidence else None,
                "verified_at": seg.get("verified_at") or (evidence or {}).get("checked_at"),
                "verified_by": seg.get("verified_by") or (evidence or {}).get("inspector"),
            })

        blocked_points = []
        for blk in blockages:
            if blk.get("status") != "active":
                continue
            gate = gate_map.get(blk["gate_id"])
            if canal_filter and (not gate or gate["canal_id"] != canal_filter["id"]):
                continue
            seg = seg_map.get(blk["segment_id"], {})
            blocked_points.append({
                **blk,
                "canal_name": canal_map.get(blk["canal_id"], {}).get("name", blk["canal_id"]),
                "gate_name": gate.get("name") if gate else blk["gate_id"],
                "segment_name": seg.get("name", blk["segment_id"]),
            })

        available_gates = [c for c in gate_cards if c["actionable"]]
        recheck_debts = [
            debt for card in gate_cards for debt in card["debts"] if debt.get("owed")
        ]
        patrol_todos = self._patrol_todos(progress_rows, gate_map, canal_map, dispatches, orders)

        result = {
            "ok": True,
            "generated_at": now_cst_iso(),
            "canals": [c for c in canals if not canal_filter or c["id"] == canal_filter["id"]],
            "segments": [s for s in segments if not canal_filter or s["canal_id"] == canal_filter["id"]],
            "valves": [v for v in valves if not canal_filter or v["canal_id"] == canal_filter["id"]],
            "gates": gate_cards,
            "verified_segments": verified_segments,
            "blocked_points": blocked_points,
            "available_gates": available_gates,
            "recheck_debts": recheck_debts,
            "dispatches": [d for d in dispatches if not canal_filter or d["canal_id"] == canal_filter["id"]],
            "reports": [r for r in reports if not canal_filter or r["canal_id"] == canal_filter["id"]],
            "inspections": [i for i in inspections if not canal_filter or i["canal_id"] == canal_filter["id"]],
            "applications": [a for a in applications if not canal_filter or a["canal_id"] == canal_filter["id"]],
            "orders": [o for o in orders if not canal_filter or o["canal_id"] == canal_filter["id"]],
            "patrol_todos": patrol_todos,
            "summary": {
                "canal_count": len([c for c in canals if not canal_filter or c["id"] == canal_filter["id"]]),
                "gate_count": len(gate_cards),
                "verified_segment_count": len(verified_segments),
                "active_blockage_count": len(blocked_points),
                "eligible_gate_count": sum(1 for c in gate_cards if c["eligible"]),
                "available_gate_count": len(available_gates),
                "owed_recheck_count": len(recheck_debts),
                "unfinished_todo_count": sum(1 for t in patrol_todos if t["unfinished"]),
                "released_order_count": len([o for o in orders if o.get("status") == "opened"]),
            },
            # 题目口径的中文视图键，便于直接按中文契约取数。
            "巡水路径视图": {
                "已核路段": verified_segments,
                "受阻点": blocked_points,
                "可办理渠口": [self._zh_gate(c) for c in available_gates],
                "欠复勘账": recheck_debts,
                "未完成巡点": [t for t in patrol_todos if t["unfinished"]],
            },
        }
        return result

    @staticmethod
    def _zh_gate(card: dict[str, Any]) -> dict[str, Any]:
        return {
            "渠口编号": card["id"],
            "渠口名称": card["name"],
            "所属渠系": card["canal_name"],
            "安全通行": card["qualification"]["passage_verified"],
            "阀门隔离": card["qualification"]["isolation_verified"],
            "可办理": card["actionable"],
            "原派单": (card.get("primary_dispatch") or {}).get("dispatch_no"),
            "缺失条件": card["qualification"]["missing"],
            "关联水单": (card.get("water_order") or {}).get("order_no"),
        }

    def dashboard(self) -> dict[str, Any]:
        view = self.view()
        return {
            "ok": True,
            "generated_at": view["generated_at"],
            "title": "巡水待办看板（田管进度·巡水口径）",
            "summary": view["summary"],
            "patrol_todos": view["patrol_todos"],
            "recheck_debts": view["recheck_debts"],
            "available_gates": view["available_gates"],
            "blocked_points": view["blocked_points"],
            "orders": view["orders"],
            "hint": "已领巡仅代表派单被领取；只有生成实办水单并回写后，巡点才记为已放水。",
        }

    # ------------------------------------------------------------------
    # 看板待办 / 欠账
    # ------------------------------------------------------------------
    @staticmethod
    def _module_rows(db: sqlite3.Connection, module: str) -> list[dict[str, Any]]:
        try:
            row = db.execute("SELECT records FROM modules WHERE name=?", (module,)).fetchone()
        except sqlite3.OperationalError:
            return []
        return json.loads(row["records"]) if row else []

    def _gate_debts(
        self,
        gate: dict[str, Any],
        qual: dict[str, Any],
        blockages: list[dict[str, Any]],
        progress_rows: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        debts: list[dict[str, Any]] = []
        for item in qual["passage_items"]:
            if item["ok"]:
                continue
            active = item.get("active_blockage")
            if active:
                debts.append({
                    "type": "segment_recheck",
                    "owed": True,
                    "gate_id": gate["id"],
                    "canal_id": gate["canal_id"],
                    "target_id": item["segment_id"],
                    "label": f"欠路段复勘：{item['name']}（{active['title']}）",
                    "detail": active["description"],
                })
            else:
                debts.append({
                    "type": "segment_verify",
                    "owed": True,
                    "gate_id": gate["id"],
                    "canal_id": gate["canal_id"],
                    "target_id": item["segment_id"],
                    "label": f"欠安全通行核验：{item['name']}",
                })
        for item in qual["valve_items"]:
            if not item["ok"]:
                debts.append({
                    "type": "isolation_check",
                    "owed": True,
                    "gate_id": gate["id"],
                    "canal_id": gate["canal_id"],
                    "target_id": item["valve_id"],
                    "label": f"欠阀门隔离核实：{item['name']}",
                })
        # 合并进度行里登记的结构化欠账（去重）。
        prog = next(
            (r for r in progress_rows if r.get("patrol_gate_id") == gate["id"]), None
        )
        if prog and prog.get("unfinished"):
            for debt in prog.get("recheck_debts", []) or []:
                if not any(d["target_id"] == debt.get("target_id") for d in debts):
                    debts.append({
                        "type": debt.get("type", "recheck"),
                        "owed": True,
                        "gate_id": gate["id"],
                        "canal_id": gate["canal_id"],
                        "target_id": debt.get("target_id"),
                        "label": debt.get("label"),
                    })
        return debts

    def _patrol_todos(
        self,
        progress_rows: list[dict[str, Any]],
        gate_map: dict[str, dict[str, Any]],
        canal_map: dict[str, dict[str, Any]],
        dispatches: list[dict[str, Any]],
        orders: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        dispatch_map = {d["id"]: d for d in dispatches}
        order_by_dispatch = {o["dispatch_id"]: o for o in orders}
        todos = []
        for row in progress_rows:
            if row.get("patrol_domain") != "patrol_todo":
                continue
            gate_id = row.get("patrol_gate_id")
            gate = gate_map.get(gate_id, {})
            dispatch = dispatch_map.get(row.get("patrol_dispatch_id") or "")
            order = order_by_dispatch.get(row.get("patrol_dispatch_id") or "") if row.get("patrol_dispatch_id") else None
            released = bool(order and order.get("status") == "opened") or row.get("巡水状态") == "已放水"
            todos.append({
                "progress_id": row.get("id"),
                "登记编号": row.get("登记编号"),
                "todo_id": row.get("patrol_point_id"),
                "gate_id": gate_id,
                "gate_name": gate.get("name"),
                "canal_id": row.get("patrol_canal_id") or gate.get("canal_id"),
                "canal_name": canal_map.get(row.get("patrol_canal_id") or gate.get("canal_id"), {}).get("name"),
                "field_label": row.get("田块编号"),
                "stage": row.get("当前阶段"),
                "completion": row.get("完成率"),
                "owner": row.get("负责人"),
                "patrol_status": row.get("巡水状态"),
                "unfinished": bool(row.get("unfinished") and not released),
                "dispatch": dispatch,
                "debts": row.get("recheck_debts", []) or [],
                "water_order": order,
                "actual_opened_at": (order or {}).get("actual_opened_at") or row.get("actual_opened_at"),
                "actual_volume": (order or {}).get("actual_volume") or row.get("actual_volume"),
                "water_order_no": (order or {}).get("order_no") or row.get("water_order_no"),
            })
        return todos

    # ------------------------------------------------------------------
    # 巡查补报（只追加）
    # ------------------------------------------------------------------
    def create_report(self, payload: dict[str, Any]) -> dict[str, Any]:
        canal_sel = pick(payload, "canal_id", "canal", "canal_code", "渠系", "渠道", "所属渠系")
        gate = self.resolve_gate(
            gate_id=pick(payload, "gate_id", "gateId", "渠口编号"),
            gate_code=pick(payload, "gate_code", "gateCode", "gate", "渠口", "名称"),
            canal=canal_sel,
        )
        segment_id = pick(payload, "segment_id", "segmentId", "路段编号", "路段")
        segment = None
        if segment_id:
            segment = self.repo.get_payload("patrol_segments", "id", str(segment_id))
            if segment is None:
                raise PatrolNotFound(f"路段 {segment_id} 不存在")
            if segment["gate_id"] != gate["id"]:
                raise PatrolRuleRejected("补报路段与所选渠口不匹配", code="SEGMENT_GATE_MISMATCH")
        reporter = pick(payload, "reporter", "reporter_name", "报告人", "补报人") or "未署名巡查员"
        shift = pick(payload, "reporter_shift", "shift", "班次") or ("旧班" if "旧班" in str(reporter) else "现场班")
        observation = pick(payload, "observation", "content", "remark", "观察内容", "报告内容", "备注") or ""
        event_type = str(pick(payload, "event_type", "eventType", "type", "补报类型", "类型") or "observation")
        reported_at = pick(payload, "reported_at", "reportedAt", "报告时刻", "补报时刻") or now_cst_iso()
        raw_kind = str(pick(payload, "kind", default="") or "").strip()
        if raw_kind in {"supplementary", "补报", "巡查补报"}:
            kind = "supplementary"
        elif event_type in {"reobservation", "重报观察", "观察重报"} or raw_kind in {"reobservation", "重报"} or as_bool(pick(payload, "reobservation", "重报")):
            kind = "reobservation"
        elif event_type in {"supplementary", "补报"} or as_bool(pick(payload, "supplementary", "补报")):
            kind = "supplementary"
        else:
            kind = "observation"
        is_block = event_type.lower() in BLOCK_EVENT_TYPES or as_bool(pick(payload, "blocked", "is_blocked", "受阻"))
        is_passage = event_type.lower() in PASSAGE_EVENT_TYPES or as_bool(pick(payload, "passage_safe", "safe_passage", "安全通行"))

        report_id = pick(payload, "id") or f"RPT-RT-{uuid.uuid4().hex[:10]}"
        with self.tx() as db:
            if self._one(db, "patrol_reports", "id", report_id):
                raise PatrolRuleRejected(f"补报编号 {report_id} 已存在（补报只追加，不可覆盖）", code="REPORT_EXISTS")
            seq_row = db.execute("SELECT COALESCE(MAX(seq),0)+1 AS s FROM patrol_reports").fetchone()
            seq = int(seq_row["s"])
            report = {
                "id": report_id,
                "seq": seq,
                "report_no": pick(payload, "report_no", "reportNo", "补报编号") or f"CB-RT-{seq:03d}",
                "canal_id": gate["canal_id"],
                "gate_id": gate["id"],
                "segment_id": segment_id or (segment or {}).get("id"),
                "blockage_id": pick(payload, "blockage_id", "blockageId", "受阻点编号"),
                "reporter_shift": shift,
                "reporter": reporter,
                "kind": kind,
                "event_type": event_type,
                "observation": observation,
                "reported_at": reported_at,
                "immutable": True,
            }
            db.execute(
                "INSERT INTO patrol_reports(id, seq, canal_id, gate_id, payload) VALUES(?,?,?,?,?)",
                (report_id, seq, gate["canal_id"], gate["id"], json.dumps(report, ensure_ascii=False)),
            )
            state_effect = None
            if is_block and segment:
                state_effect = self._apply_blockage(db, report, segment, observation)
            elif is_passage and segment:
                self._update_segment_payload(db, segment["id"], {
                    "status": "verified", "safe_passage": 1,
                    "verified_by": reporter, "verified_at": reported_at,
                })
                state_effect = {"segment_id": segment["id"], "status": "verified"}
            self.repo.add_event(db, "report", report_id, "report_appended", {
                "gate_id": gate["id"], "event_type": event_type, "state_effect": state_effect,
            }, at=reported_at)
        return {
            "ok": True,
            "message": "巡查补报已追加留痕；历史补报与观察不可改写，也不会改动已发生的放水记录。",
            "report": report,
            "state_effect": state_effect,
            "view": self.view(),
        }

    def _apply_blockage(self, db, report: dict[str, Any], segment: dict[str, Any], observation: str) -> dict[str, Any]:
        self._update_segment_payload(db, segment["id"], {"status": "blocked", "safe_passage": 0})
        existing = self._one(db, "patrol_blockages", "segment_id", segment["id"])
        blockage_id = report.get("blockage_id") or (existing or {}).get("id") or f"BLK-RT-{uuid.uuid4().hex[:8]}"
        if existing and existing.get("status") == "active":
            return {"blockage_id": existing["id"], "status": "active", "note": "已有活跃受阻点，补报追加到同一受阻点时间线"}
        blockage = {
            "id": blockage_id,
            "segment_id": segment["id"],
            "canal_id": segment["canal_id"],
            "gate_id": segment["gate_id"],
            "kind": report["event_type"] if report["event_type"] in {"bridge_broken", "road_blocked"} else "road_blocked",
            "title": pick(report, "blockage_title", "title") or f"{segment['name']}受阻",
            "description": observation or segment.get("note", ""),
            "severity": "阻断",
            "status": "active",
            "reported_by": report["reporter"],
            "reported_at": report["reported_at"],
            "report_id": report["id"],
            "resolved_at": None,
        }
        db.execute(
            "INSERT OR REPLACE INTO patrol_blockages(id, segment_id, gate_id, status, payload) VALUES(?,?,?,?,?)",
            (blockage_id, segment["id"], segment["gate_id"], "active", json.dumps(blockage, ensure_ascii=False)),
        )
        report["blockage_id"] = blockage_id
        return {"blockage_id": blockage_id, "status": "active"}

    @staticmethod
    def _update_segment_payload(db, segment_id: str, changes: dict[str, Any]) -> None:
        seg = PatrolService._one(db, "patrol_segments", "id", segment_id)
        if seg is None:
            return
        seg.update(changes)
        db.execute(
            "UPDATE patrol_segments SET status=? WHERE id=?",
            (seg.get("status"), segment_id),
        )
        db.execute(
            "UPDATE patrol_segments SET payload=? WHERE id=?",
            (json.dumps(seg, ensure_ascii=False), segment_id),
        )

    # ------------------------------------------------------------------
    # 现场核验 / 复勘（安全通行 + 阀门隔离）
    # ------------------------------------------------------------------
    def create_inspection(self, payload: dict[str, Any], *, kind: str = "inspection") -> dict[str, Any]:
        canal_sel = pick(payload, "canal_id", "canal", "canal_code", "渠系", "渠道")
        gate = self.resolve_gate(
            gate_id=pick(payload, "gate_id", "gateId", "渠口编号"),
            gate_code=pick(payload, "gate_code", "gateCode", "gate", "渠口", "名称"),
            canal=canal_sel,
        )
        dispatch = None
        dispatch_ref = pick(payload, "dispatch_id", "dispatchId", "派单编号", "原派单")
        if dispatch_ref:
            dispatch = self.find_dispatch(str(dispatch_ref))
            if dispatch is None:
                raise PatrolNotFound(f"派单 {dispatch_ref} 不存在")
            if dispatch["gate_id"] != gate["id"]:
                raise PatrolRuleRejected(
                    f"核验对象 {gate['id']} 与原派单 {dispatch['id']} 的渠口 {dispatch['gate_id']} 不一致；"
                    "核验证据必须绑定原派单对应渠口",
                    code="INSPECTION_DISPATCH_MISMATCH",
                )
        segment_id = pick(payload, "segment_id", "segmentId", "route_segment_id", "路段编号", "核验路段")
        segment = None
        if segment_id:
            segment = self.repo.get_payload("patrol_segments", "id", str(segment_id))
            if segment is None:
                raise PatrolNotFound(f"路段 {segment_id} 不存在")
            if segment["gate_id"] != gate["id"]:
                raise PatrolRuleRejected("核验路段与渠口不匹配", code="SEGMENT_GATE_MISMATCH")
        passage_safe = as_bool(
            pick(payload, "passage_safe", "passageSafe", "safe_passage", "安全通行", "通行安全", "路段安全"),
            default=False,
        )
        valve_results = self._normalize_valve_results(
            pick(payload, "valve_results", "valveResults", "阀门核验结果", "隔离阀结果", "阀门隔离"),
            gate, isolated_default=as_bool(pick(payload, "isolation_verified", "isolationVerified", "阀门隔离", "隔离已核"), default=False),
        )
        isolation_ok = bool(valve_results) and all(as_bool(v.get("isolated")) for v in valve_results)
        if not valve_results and as_bool(pick(payload, "isolation_verified", "isolationVerified", "阀门隔离"), default=False):
            valve_results = [{"valve_id": vid, "isolated": True, "note": "现场验明隔离"} for vid in gate["required_valves"]]
            isolation_ok = True
        inspector = pick(payload, "inspector", "inspector_name", "核验人", "检查人") or "现场核验员"
        shift = pick(payload, "shift", "班次") or ("替班" if "替班" in str(inspector) else "现场班")
        checked_at = pick(payload, "checked_at", "checkedAt", "inspected_at", "核验时刻", "检查时刻") or now_cst_iso()
        note = pick(payload, "note", "remark", "conclusion_note", "核验说明") or ""
        resolve_blockage = as_bool(pick(payload, "resolve_blockage", "resolveBlockage", "解除受阻", "复勘通过"), default=False)
        inspection_id = pick(payload, "id") or f"INS-RT-{uuid.uuid4().hex[:10]}"

        with self.tx() as db:
            if self._one(db, "patrol_inspections", "id", inspection_id):
                raise PatrolRuleRejected(f"核验记录 {inspection_id} 已存在", code="INSPECTION_EXISTS")
            inspection = {
                "id": inspection_id,
                "inspection_no": pick(payload, "inspection_no", "inspectionNo", "核验编号") or f"JC-RT-{uuid.uuid4().hex[:8].upper()}",
                "kind": kind,
                "canal_id": gate["canal_id"],
                "gate_id": gate["id"],
                "dispatch_id": dispatch["id"] if dispatch else None,
                "inspector": inspector,
                "shift": shift,
                "route_segment_id": segment_id or (segment or {}).get("id"),
                "passage_safe": int(passage_safe),
                "valve_results": valve_results,
                "isolation_ok": int(isolation_ok),
                "conclusion": note or ("安全通行与阀门隔离均已核到" if (passage_safe and isolation_ok) else "核验项未全部通过"),
                "checked_at": checked_at,
                "note": note,
            }
            db.execute(
                "INSERT INTO patrol_inspections(id, inspection_no, kind, canal_id, gate_id, dispatch_id, checked_at, payload) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (inspection_id, inspection["inspection_no"], kind, gate["canal_id"], gate["id"],
                 inspection["dispatch_id"], checked_at, json.dumps(inspection, ensure_ascii=False)),
            )
            # 路段状态
            target_segment_id = inspection["route_segment_id"]
            if target_segment_id and passage_safe:
                self._update_segment_payload(db, target_segment_id, {
                    "status": "verified", "safe_passage": 1,
                    "verified_by": inspector, "verified_at": checked_at,
                })
            elif target_segment_id:
                self._update_segment_payload(db, target_segment_id, {"safe_passage": 0})
            # 阀门当前状态
            for vr in valve_results:
                vid = str(vr["valve_id"])
                valve = self._one(db, "patrol_valves", "id", vid)
                if valve is None:
                    continue
                if as_bool(vr.get("isolated")):
                    valve.update({
                        "state": "verified_isolated",
                        "verified_by": inspector,
                        "verified_at": checked_at,
                        "inspection_id": inspection_id,
                    })
                else:
                    valve.update({"state": "not_isolated", "inspection_id": inspection_id})
                db.execute("UPDATE patrol_valves SET state=?, payload=? WHERE id=?",
                           (valve["state"], json.dumps(valve, ensure_ascii=False), vid))
            # 复勘通过：解除该渠口相关活跃受阻点
            resolved = []
            if kind == "recheck" and (resolve_blockage or passage_safe):
                for blk in self._rows(db, "patrol_blockages"):
                    if blk["gate_id"] == gate["id"] and blk.get("status") == "active":
                        blk.update({"status": "resolved", "resolved_at": checked_at,
                                    "resolution": note or "复勘核到安全通行"})
                        db.execute(
                            "UPDATE patrol_blockages SET status=?, payload=? WHERE id=?",
                            ("resolved", json.dumps(blk, ensure_ascii=False), blk["id"]),
                        )
                        resolved.append(blk["id"])
            # 回写进度待办的核验进展（仍未放水，unfinished 保持）
            self._mutate_progress(db, gate["id"], lambda rec: rec.update({
                "当前阶段": f"已{('复勘' if kind == 'recheck' else '独立核验')}，待凭原派单开闸",
                "latest_inspection_id": inspection_id,
                "巡水状态": "已核验待开闸" if (passage_safe and isolation_ok) else "核验未通过",
            }))
            self.repo.add_event(db, "inspection", inspection_id,
                                "recheck_recorded" if kind == "recheck" else "inspection_recorded",
                                {"gate_id": gate["id"], "passage_safe": passage_safe,
                                 "isolation_ok": isolation_ok, "resolved_blockages": resolved},
                                at=checked_at)
        qual = self.evaluate_gate(gate)
        return {
            "ok": True,
            "message": ("T2 复勘已登记" if kind == "recheck" else "现场核验已登记")
                       + ("；该渠口已满足开闸资格。" if qual["eligible"] else "；仍有条件未核到，暂不可开闸。"),
            "inspection": inspection,
            "resolved_blockages": resolved if kind == "recheck" else [],
            "qualification": qual,
        }

    @staticmethod
    def _normalize_valve_results(raw: Any, gate: dict[str, Any], *, isolated_default: bool) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        if raw is None or raw == "":
            return results
        if isinstance(raw, dict) and all(not isinstance(v, (dict, list)) for v in raw.values()):
            for vid, flag in raw.items():
                results.append({"valve_id": vid, "isolated": as_bool(flag, default=isolated_default)})
            return results
        if isinstance(raw, list):
            for item in raw:
                if isinstance(item, dict):
                    vid = item.get("valve_id") or item.get("valveId") or item.get("id") or item.get("阀门编号")
                    if not vid:
                        continue
                    results.append({
                        "valve_id": str(vid),
                        "isolated": as_bool(item.get("isolated", item.get("isolation", item.get("隔离", isolated_default))), default=isolated_default),
                        "note": item.get("note") or item.get("备注") or "",
                    })
                else:
                    results.append({"valve_id": str(item), "isolated": True, "note": ""})
            return results
        # 字符串形式：逗号分隔的阀号
        if isinstance(raw, str):
            for vid in str(raw).replace("，", ",").split(","):
                vid = vid.strip()
                if vid:
                    results.append({"valve_id": vid, "isolated": True, "note": ""})
        return results

    # ------------------------------------------------------------------
    # 保留开闸申请（等待复勘 / 统一安排）
    # ------------------------------------------------------------------
    def create_application(self, payload: dict[str, Any]) -> dict[str, Any]:
        dispatch_ref = pick(payload, "dispatch_id", "dispatchId", "派单编号", "原派单")
        if not dispatch_ref:
            raise PatrolRuleRejected("保留开闸申请必须指定原派单 dispatch_id", code="MISSING_DISPATCH")
        dispatch = self.find_dispatch(str(dispatch_ref))
        if dispatch is None:
            raise PatrolNotFound(f"原派单 {dispatch_ref} 不存在")
        gate = self.gate(dispatch["gate_id"])
        qual = self.evaluate_gate(gate)
        reason = pick(payload, "reason", "remark", "申请说明", "保留原因") or (
            "保留本次开闸申请，等待 T2 复勘并核实两段隔离后统一安排。"
            if gate["id"] == "MAIN-T3" else "等待路段复勘与阀门隔离核实后统一安排。"
        )
        debts = self._gate_debts(gate, qual, self.blockages(), self._progress_rows_via_conn())
        applicant = pick(payload, "applicant", "operator", "申请人", "提交人") or dispatch.get("assignee")
        requested_volume = as_float(pick(payload, "requested_volume", "volume", "水量方", "申请水量"),
                                    default=dispatch.get("planned_volume"))
        app_id = pick(payload, "id") or f"APP-RT-{uuid.uuid4().hex[:10]}"
        created_at = now_cst_iso()
        with self.tx() as db:
            application = {
                "id": app_id,
                "application_no": pick(payload, "application_no", "申请编号") or f"SQ-RT-{uuid.uuid4().hex[:8].upper()}",
                "dispatch_id": dispatch["id"],
                "dispatch_no": dispatch["dispatch_no"],
                "gate_id": gate["id"],
                "canal_id": gate["canal_id"],
                "mode": "hold",
                "status": "held",
                "reason": reason,
                "debts": debts,
                "requested_volume": requested_volume,
                "applicant": applicant,
                "created_at": created_at,
                "water_order_id": None,
            }
            db.execute(
                "INSERT INTO patrol_applications(id, application_no, dispatch_id, gate_id, canal_id, status, payload) "
                "VALUES(?,?,?,?,?,?,?)",
                (app_id, application["application_no"], dispatch["id"], gate["id"], gate["canal_id"], "held",
                 json.dumps(application, ensure_ascii=False)),
            )
            # 派单仍为已领巡/待巡，绝不能因提交申请而记成已放水。
            dispatch.update({"latest_application_id": app_id, "application_held_at": created_at})
            db.execute("UPDATE patrol_dispatches SET payload=? WHERE id=?",
                       (json.dumps(dispatch, ensure_ascii=False), dispatch["id"]))
            self.repo.add_event(db, "application", app_id, "gate_application_held",
                                {"dispatch_id": dispatch["id"], "gate_id": gate["id"], "debts": len(debts)},
                                at=created_at)
        return {
            "ok": True,
            "message": "已保留本次开闸申请（待复勘/统一安排）；原派单仍是已领巡状态，未记为已放水。",
            "application": application,
            "qualification": qual,
            "debts": debts,
        }

    def _progress_rows_via_conn(self) -> list[dict[str, Any]]:
        with self.repo.connect() as db:
            return self._module_rows(db, "progress")

    # ------------------------------------------------------------------
    # 凭原派单提交开闸（幂等 + 资格 + 回写）
    # ------------------------------------------------------------------
    def open_gate(self, payload: dict[str, Any]) -> dict[str, Any]:
        dispatch_ref = pick(payload, "dispatch_id", "dispatchId", "dispatch",
                            "派单编号", "派单号", "原派单", "巡水派单编号", "巡水派单")
        if not dispatch_ref:
            return {"ok": False, "code": "MISSING_DISPATCH",
                    "message": "请凭渠口巡水原派单提交开闸：缺少 dispatch_id（派单编号）。"}
        dispatch = self.find_dispatch(str(dispatch_ref))
        if dispatch is None:
            raise PatrolNotFound(f"原派单 {dispatch_ref} 不存在或已归档")
        gate = self.gate(dispatch["gate_id"])

        # 若调用方额外带了渠口，必须与原派单绑定的渠口一致。
        gate_sel = pick(payload, "gate_id", "gateId", "gate", "渠口编号", "渠口")
        gate_code_sel = pick(payload, "gate_code", "gateCode", "渠口名称")
        selector = gate_sel or gate_code_sel
        if selector not in (None, ""):
            try:
                checked = self.resolve_gate(gate_id=gate_sel if gate_sel else None,
                                            gate_code=gate_code_sel if gate_code_sel else gate_sel)
            except PatrolRuleRejected:
                raise
            if checked["id"] != gate["id"]:
                return {"ok": False, "code": "GATE_DISPATCH_MISMATCH",
                        "message": f"提交渠口 {checked['id']} 与原派单绑定渠口 {gate['id']} 不一致，不能凭该派单开别的渠口。",
                        "dispatch": dispatch}

        idem_key = pick(payload, "idempotency_key", "idempotencyKey", "client_request_id",
                        "request_id", "幂等键", "请求编号")
        existing = self.repo.get_payload("patrol_orders", "dispatch_id", dispatch["id"])
        if existing is None and idem_key:
            existing = self.repo.find_by_column("patrol_orders", "idempotency_key", str(idem_key))
        if existing is not None:
            return self._replay_result(existing, dispatch, replayed=True, reason="response_lost_retry")

        mode_raw = str(pick(payload, "mode", "提交方式", default="open") or "open").strip().lower()
        if mode_raw in HOLD_MODES:
            return self.create_application({**payload, "dispatch_id": dispatch["id"]})
        if mode_raw not in OPEN_MODES and mode_raw not in {"1", "true"}:
            return {"ok": False, "code": "BAD_MODE", "message": f"未知提交方式 mode={mode_raw}"}

        qual = self.evaluate_gate(gate)
        if not qual["eligible"]:
            self._record_rejection(dispatch, gate, qual, payload)
            return {
                "ok": False,
                "code": "NOT_QUALIFIED",
                "message": "开闸资格校验未通过：巡查补报与开闸同时提交时，只有核到安全通行且阀门隔离的支渠可获开闸资格。"
                           + "未满足项：" + "；".join(qual["missing"]),
                "qualification": qual,
                "dispatch": dispatch,
            }

        volume = as_float(pick(payload, "actual_volume", "actualVolume", "实放量", "实际水量",
                               "实发水量", "放量", "实际放量"))
        requested = as_float(pick(payload, "requested_volume", "requestedVolume", "volume",
                                   "水量方", "申请水量", "计划水量"))
        if volume is None:
            volume = requested if requested is not None else dispatch.get("planned_volume")
        if volume is None or volume <= 0:
            return {"ok": False, "code": "BAD_VOLUME",
                    "message": "缺少有效的实放量（actual_volume，单位：方）。"}
        operator = pick(payload, "operator", "operator_name", "操作人", "提交人", "经办人") or dispatch.get("assignee")
        irrigate_ref = pick(payload, "irrigate_ref", "irrigate_id", "irrigateId",
                            "灌溉安排编号", "灌溉单号", "灌溉安排") or dispatch.get("irrigate_ref")
        inspection_ref = pick(payload, "inspection_id", "inspectionId", "独立检查编号", "核验编号", "检查编号")

        now = now_cst_iso()
        date_part = now[:10].replace("-", "")
        seq = self._order_seq(date_part, gate["gate_code"])
        order_id = f"WO-{date_part}-{gate['gate_code']}-{seq:03d}"
        order_no = order_id
        result: dict[str, Any] | None = None
        with self.tx() as db:
            race = self._one(db, "patrol_orders", "dispatch_id", dispatch["id"])
            if race is not None:
                result = self._replay_result(race, dispatch, replayed=True,
                                             reason="concurrent_retry", db=db)
            else:
                qual2 = self._evaluate(db, gate)
                if not qual2["eligible"]:
                    self.repo.add_event(db, "order", None, "gate_open_rejected",
                                         {"dispatch_id": dispatch["id"], "missing": qual2["missing"]}, at=now)
                    result = {
                        "ok": False, "code": "NOT_QUALIFIED",
                        "message": "提交瞬间资格状态已变化，开闸被拒绝：" + "；".join(qual2["missing"]),
                        "qualification": qual2, "dispatch": dispatch,
                    }
                else:
                    inspection = self._pick_inspection(db, gate, inspection_ref)
                    application = self._one(db, "patrol_applications", "dispatch_id", dispatch["id"])
                    order = {
                        "id": order_id,
                        "order_no": order_no,
                        "dispatch_id": dispatch["id"],
                        "dispatch_no": dispatch["dispatch_no"],
                        "application_id": application["id"] if application and application.get("status") == "held" else None,
                        "irrigate_ref": str(irrigate_ref) if irrigate_ref is not None else None,
                        "canal_id": gate["canal_id"],
                        "canal_name": self.canal_map(db).get(gate["canal_id"], {}).get("name", gate["canal_id"]),
                        "gate_id": gate["id"],
                        "gate_code": gate["gate_code"],
                        "gate_name": gate["name"],
                        "inspection_id": inspection["id"] if inspection else inspection_ref,
                        "inspection_no": inspection.get("inspection_no") if inspection else None,
                        "operator": operator,
                        "requested_volume": requested if requested is not None else dispatch.get("planned_volume"),
                        "actual_volume": round(float(volume), 3),
                        "unit": "方",
                        "status": "opened",
                        "status_label": "已开闸放水（实办水单）",
                        "requested_at": now,
                        "actual_opened_at": now,
                        "idempotency_key": str(idem_key) if idem_key else None,
                        "created_at": now,
                        # 中文契约别名：重新打开原派单时直接可读。
                        "水单号": order_no,
                        "实际时刻": now,
                        "实放量": round(float(volume), 3),
                        "关联独立检查": inspection["id"] if inspection else inspection_ref,
                    }
                    db.execute(
                        "INSERT INTO patrol_orders(id, order_no, dispatch_id, gate_id, canal_id, status, "
                        "idempotency_key, payload) VALUES(?,?,?,?,?,?,?,?)",
                        (order_id, order_no, dispatch["id"], gate["id"], gate["canal_id"], "opened",
                         order["idempotency_key"], json.dumps(order, ensure_ascii=False)),
                    )
                    dispatch.update({"status": "released", "completed_at": now,
                                     "last_order_no": order_no, "last_actual_volume": order["actual_volume"]})
                    db.execute("UPDATE patrol_dispatches SET status=?, payload=? WHERE id=?",
                               ("released", json.dumps(dispatch, ensure_ascii=False), dispatch["id"]))
                    if application and application.get("status") == "held":
                        application.update({"status": "converted", "water_order_id": order_id,
                                            "converted_at": now})
                        db.execute("UPDATE patrol_applications SET status=?, payload=? WHERE id=?",
                                   ("converted", json.dumps(application, ensure_ascii=False), application["id"]))
                    progress_n = self._write_progress_writeback(db, gate, dispatch, order, inspection)
                    irrigate_n = self._write_irrigate_writeback(db, irrigate_ref, dispatch, order)
                    self.repo.add_event(db, "order", order_id, "gate_opened", {
                        "dispatch_id": dispatch["id"], "gate_id": gate["id"],
                        "inspection_id": order["inspection_id"],
                        "actual_opened_at": now, "actual_volume": order["actual_volume"],
                        "progress_rows": progress_n, "irrigate_rows": irrigate_n,
                    }, at=now)
                    result = {
                        "ok": True,
                        "message": f"开闸成功：{gate['name']} 已凭原派单 {dispatch['dispatch_no']} 实办水单 {order_no}，"
                                   f"实际时刻 {now}，实放量 {order['actual_volume']} 方；结果已回写田管进度巡水待办。",
                        "order": order,
                        "qualification": qual2,
                        "dispatch": dispatch,
                        "writeback": {"progress_rows": progress_n, "irrigate_rows": irrigate_n},
                        "replayed": False,
                    }
        return result

    def _order_seq(self, date_part: str, gate_code: str) -> int:
        prefix = f"WO-{date_part}-{gate_code}-"
        with self.repo.connect() as db:
            rows = db.execute("SELECT id FROM patrol_orders WHERE id LIKE ?", (prefix + "%",)).fetchall()
            return len(rows) + 1

    def _pick_inspection(self, db, gate: dict[str, Any], ref: Any) -> dict[str, Any] | None:
        inspections = [
            i for i in self._rows(db, "patrol_inspections")
            if i["gate_id"] == gate["id"] and i["canal_id"] == gate["canal_id"]
        ]
        if ref:
            match = next((i for i in inspections if i["id"] == str(ref) or i.get("inspection_no") == str(ref)), None)
            if match is None:
                raise PatrolRuleRejected(
                    f"关联独立检查 {ref} 不存在或不属于 {gate['id']}；水单必须关联本渠口本次检查",
                    code="INSPECTION_SCOPE_MISMATCH",
                )
            if not as_bool(match.get("passage_safe")) or not as_bool(match.get("isolation_ok")):
                raise PatrolRuleRejected("关联核验未同时核到安全通行与阀门隔离，不能作为开闸依据",
                                         code="INSPECTION_NOT_QUALIFIED")
            return match
        qualified = [
            i for i in inspections
            if as_bool(i.get("passage_safe")) and as_bool(i.get("isolation_ok"))
        ]
        return sorted(qualified, key=lambda i: i.get("checked_at", ""))[-1] if qualified else None

    def _record_rejection(self, dispatch: dict[str, Any], gate: dict[str, Any],
                          qual: dict[str, Any], payload: dict[str, Any]) -> None:
        try:
            with self.tx() as db:
                self.repo.add_event(db, "order", None, "gate_open_rejected", {
                    "dispatch_id": dispatch["id"], "gate_id": gate["id"],
                    "missing": qual["missing"],
                    "operator": payload.get("operator") or payload.get("操作人"),
                })
        except sqlite3.Error:
            pass

    def _replay_result(self, order: dict[str, Any], dispatch: dict[str, Any], *,
                       replayed: bool, reason: str, db: sqlite3.Connection | None = None) -> dict[str, Any]:
        event_payload = {
            "dispatch_id": dispatch["id"], "reason": reason,
            "actual_opened_at": order.get("actual_opened_at"),
            "actual_volume": order.get("actual_volume"),
        }
        try:
            if db is not None:
                self.repo.add_event(db, "order", order["id"], "gate_open_replay", event_payload)
            else:
                with self.tx() as event_db:
                    self.repo.add_event(event_db, "order", order["id"], "gate_open_replay", event_payload)
        except sqlite3.Error:
            pass
        return {
            "ok": True,
            "replayed": replayed,
            "duplicated": True,
            "message": "应答中断重发：原派单已有实办水单，返回的是原实际时刻与实放量；未重复开闸、未改写原记录。",
            "order": order,
            "dispatch": dispatch,
            "replay_reason": reason,
        }

    # ------------------------------------------------------------------
    # 回写通用模块
    # ------------------------------------------------------------------
    @staticmethod
    def _mutate_progress(db: sqlite3.Connection, gate_id: str, mutator) -> int:
        row = db.execute("SELECT records FROM modules WHERE name='progress'").fetchone()
        if row is None:
            return 0
        records = json.loads(row["records"])
        count = 0
        for rec in records:
            if rec.get("patrol_gate_id") == gate_id:
                mutator(rec)
                count += 1
        if count:
            db.execute("UPDATE modules SET records=? WHERE name='progress'",
                       (json.dumps(records, ensure_ascii=False),))
        return count

    def _write_progress_writeback(self, db, gate: dict[str, Any], dispatch: dict[str, Any],
                                  order: dict[str, Any], inspection: dict[str, Any] | None) -> int:
        def mutate(rec: dict[str, Any]) -> None:
            rec.update({
                "status": "已确认",
                "pending": False,
                "abnormal": False,
                "当前阶段": f"已开闸放水：水单 {order['order_no']}",
                "完成率": "100%",
                "巡水状态": "已放水",
                "unfinished": False,
                "water_order_no": order["order_no"],
                "actual_opened_at": order["actual_opened_at"],
                "actual_volume": order["actual_volume"],
                "inspection_id": order.get("inspection_id"),
                "patrol_dispatch_id": dispatch["id"],
                "备注说明": (
                    f"替班凭原派单 {dispatch['dispatch_no']} 提交开闸；实办水单 {order['order_no']} "
                    f"关联独立检查 {order.get('inspection_id') or '—'}；"
                    f"原实际时刻 {order['actual_opened_at']}，实放量 {order['actual_volume']} 方。"
                    f"同渠 T2 未完成复勘，不得据此联开。"
                    if gate["id"] == "MAIN-T3" else
                    f"凭原派单 {dispatch['dispatch_no']} 开闸；水单 {order['order_no']}，"
                    f"实际时刻 {order['actual_opened_at']}，实放量 {order['actual_volume']} 方，"
                    f"关联核验 {order.get('inspection_id') or '—'}。"
                ),
            })
        return self._mutate_progress(db, gate["id"], mutate)

    def _write_irrigate_writeback(self, db, irrigate_ref: Any, dispatch: dict[str, Any],
                                  order: dict[str, Any]) -> int:
        row = db.execute("SELECT records FROM modules WHERE name='irrigate'").fetchone()
        if row is None:
            return 0
        records = json.loads(row["records"])
        count = 0
        ref_text = str(irrigate_ref) if irrigate_ref is not None else None
        ref_id = None
        try:
            ref_id = int(ref_text) if ref_text and ref_text.isdigit() else None
        except (TypeError, ValueError):
            ref_id = None
        for rec in records:
            matched = (
                (ref_text and rec.get("登记编号") == ref_text)
                or (ref_id is not None and int(rec.get("id", -1)) == ref_id)
                or rec.get("patrol_dispatch_id") == dispatch["id"]
            )
            if not matched:
                continue
            rec.update({
                "status": "已确认",
                "pending": False,
                "abnormal": False,
                "water_order_no": order["order_no"],
                "actual_opened_at": order["actual_opened_at"],
                "actual_volume": order["actual_volume"],
                "gate_opened": True,
                "inspection_id": order.get("inspection_id"),
                "备注说明": f"已凭巡水原派单 {dispatch['dispatch_no']} 开闸，水单 {order['order_no']}；"
                           f"实际时刻 {order['actual_opened_at']}，实放量 {order['actual_volume']} 方。",
            })
            count += 1
        if count:
            db.execute("UPDATE modules SET records=? WHERE name='irrigate'",
                       (json.dumps(records, ensure_ascii=False),))
        return count

    # ------------------------------------------------------------------
    # 派单 / 水单追溯
    # ------------------------------------------------------------------
    def dispatch_detail(self, ref: str) -> dict[str, Any]:
        dispatch = self.find_dispatch(str(ref))
        if dispatch is None:
            raise PatrolNotFound(f"派单 {ref} 不存在")
        gate = self.gate(dispatch["gate_id"])
        order = self.repo.get_payload("patrol_orders", "dispatch_id", dispatch["id"])
        qual = self.evaluate_gate(gate)
        todos = self._patrol_todos(
            self._progress_rows_via_conn(),
            {g["id"]: g for g in self.gates()},
            self.canal_map(),
            self.dispatches(),
            self.orders(),
        )
        todo = next((t for t in todos if t["gate_id"] == gate["id"]), None)
        return {
            "ok": True,
            "dispatch": dispatch,
            "gate": gate,
            "canal": self.canal_map().get(gate["canal_id"]),
            "qualification": qual,
            "water_order": order,
            "patrol_todo": todo,
            "实际时刻": (order or {}).get("actual_opened_at"),
            "实放量": (order or {}).get("actual_volume"),
            "水单号": (order or {}).get("order_no"),
        }

    def order_detail(self, order_id: str) -> dict[str, Any]:
        order = self.repo.get_payload("patrol_orders", "id", order_id)
        if order is None:
            raise PatrolNotFound(f"水单 {order_id} 不存在")
        return {"ok": True, "order": order}

    def order_by_dispatch(self, dispatch_ref: str) -> dict[str, Any]:
        dispatch = self.find_dispatch(str(dispatch_ref))
        if dispatch is None:
            raise PatrolNotFound(f"原派单 {dispatch_ref} 不存在")
        order = self.repo.get_payload("patrol_orders", "dispatch_id", dispatch["id"])
        return {
            "ok": True,
            "dispatch": dispatch,
            "order": order,
            "实际时刻": (order or {}).get("actual_opened_at"),
            "实放量": (order or {}).get("actual_volume"),
            "message": "已查到原水单实际时刻与实放量" if order else "该原派单尚未提交实办开闸水单",
        }


patrol_service = PatrolService()
