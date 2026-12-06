"""就医任务清单存储（SQLite）。

马天鸿任务（团队分工 2026-11-21）：
    新增 visit_plan 报告 → 选医院 → 挂号 → 导航，四步可勾选、可保存、可恢复；
    对应 SQLite 表与 CRUD，接口前缀 /api/v1/visit-plan。

设计说明：
- 每条清单对应一次导诊报告：report_json 保存报告快照（科室/依据/话术等），
  即使后续对话历史被清理，清单仍可回看；
- 四步状态用四个 0/1 字段保存：step_report / step_hospital /
  step_registration / step_navigation，勾选即落库，刷新/重启后可恢复；
- 选中医院以 hospital_json 快照保存（名称/等级/地址/坐标/挂号渠道/链接），
  避免 hospitals 表后续变动影响历史清单；
- 每个方法独立连接，避免跨线程共享 sqlite3 连接（与 history_store 一致）；
- 表由本模块 ensure_schema 自建（CREATE TABLE IF NOT EXISTS），
  旧库启动时平滑升级，不依赖手工执行 schema.sql。

隐私：只保存用户主动加入清单的报告与医院信息，不保存姓名/手机号/身份证号。
"""
from __future__ import annotations

import json
import os
import sqlite3
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from .database import DB_PATH

# 四步清单的字段顺序（前端按此顺序渲染时间线）
STEP_FIELDS = (
    "step_report",
    "step_hospital",
    "step_registration",
    "step_navigation",
)
STEP_LABELS = {
    "step_report": "生成导诊报告",
    "step_hospital": "选择医院",
    "step_registration": "完成挂号",
    "step_navigation": "院内导航",
}

_CREATE_SQL = """
CREATE TABLE IF NOT EXISTS visit_plan (
    id                 TEXT PRIMARY KEY,
    title              TEXT NOT NULL,
    session_id         TEXT,
    department         TEXT,
    report_json        TEXT,
    hospital_json      TEXT,
    step_report        INTEGER NOT NULL DEFAULT 1,
    step_hospital      INTEGER NOT NULL DEFAULT 0,
    step_registration  INTEGER NOT NULL DEFAULT 0,
    step_navigation    INTEGER NOT NULL DEFAULT 0,
    note               TEXT NOT NULL DEFAULT '',
    status             TEXT NOT NULL DEFAULT 'active',
    created_at         TEXT NOT NULL,
    updated_at         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_visit_plan_updated ON visit_plan(updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_visit_plan_status ON visit_plan(status);
"""

# update() 允许写入的标量字段白名单（防止任意列名注入）
_SCALAR_FIELDS = ("title", "session_id", "department", "note", "status")
# 允许写入的 JSON 字段
_JSON_FIELDS = ("report", "hospital")


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _loads(value: Any, default: Any) -> Any:
    if value is None or value == "":
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def _steps_from_row(row: sqlite3.Row) -> Dict[str, int]:
    return {field: int(row[field] or 0) for field in STEP_FIELDS}


def _decorate(data: Dict[str, Any]) -> Dict[str, Any]:
    """把数据库行装饰成接口返回结构：解析 JSON、计算进度。"""
    data["report"] = _loads(data.pop("report_json", None), None)
    data["hospital"] = _loads(data.pop("hospital_json", None), None)
    steps = {field: int(data.get(field, 0) or 0) for field in STEP_FIELDS}
    data["steps"] = steps
    data["progress"] = sum(steps.values())
    data["completed"] = data["progress"] >= len(STEP_FIELDS)
    # 列表卡片常用的医院名快捷字段
    hospital = data.get("hospital") or {}
    data["hospital_name"] = hospital.get("name") if isinstance(hospital, dict) else None
    return data


class VisitPlanStore:
    """就医任务清单读写。每个方法独立连接。"""

    def __init__(self, db_path: Optional[str] = None, max_items: int = 200):
        self.db_path = os.path.abspath(db_path or DB_PATH)
        self.max_items = max(1, int(max_items))
        parent = os.path.dirname(self.db_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        self.ensure_schema()

    # ------------------------------------------------------------------
    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=5)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA busy_timeout = 5000;")
        return conn

    def ensure_schema(self) -> None:
        conn = self._connect()
        try:
            conn.executescript(_CREATE_SQL)
            conn.commit()
        finally:
            conn.close()

    # ------------------------------------------------------------------
    def create(
        self,
        title: str,
        *,
        plan_id: Optional[str] = None,
        session_id: Optional[str] = None,
        department: Optional[str] = None,
        report: Optional[Dict[str, Any]] = None,
        hospital: Optional[Dict[str, Any]] = None,
        steps: Optional[Dict[str, int]] = None,
        note: str = "",
        status: str = "active",
    ) -> Dict[str, Any]:
        """新建一条清单。默认“报告”步已完成（清单由报告生成）。"""
        plan_id = plan_id or ("vp-" + uuid.uuid4().hex[:16])
        now = _now()
        step_values = {field: 0 for field in STEP_FIELDS}
        step_values["step_report"] = 1
        if steps:
            for field in STEP_FIELDS:
                if field in steps and steps[field] is not None:
                    step_values[field] = 1 if int(steps[field]) else 0
        report_json = json.dumps(report, ensure_ascii=False) if report is not None else None
        hospital_json = json.dumps(hospital, ensure_ascii=False) if hospital is not None else None
        conn = self._connect()
        try:
            conn.execute(
                """
                INSERT INTO visit_plan
                    (id, title, session_id, department, report_json, hospital_json,
                     step_report, step_hospital, step_registration, step_navigation,
                     note, status, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    plan_id,
                    (title or "就医任务清单").strip()[:80] or "就医任务清单",
                    session_id,
                    department,
                    report_json,
                    hospital_json,
                    step_values["step_report"],
                    step_values["step_hospital"],
                    step_values["step_registration"],
                    step_values["step_navigation"],
                    note or "",
                    status or "active",
                    now,
                    now,
                ),
            )
            conn.commit()
            self._trim(conn)
        finally:
            conn.close()
        detail = self.get(plan_id)
        assert detail is not None
        return detail

    # ------------------------------------------------------------------
    def list(
        self,
        limit: int = 20,
        offset: int = 0,
        status: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """清单列表（按更新时间倒序）。列表不返回完整 report 快照，减小传输。"""
        limit = max(1, min(int(limit), 100))
        offset = max(0, int(offset))
        sql = (
            "SELECT id, title, session_id, department, hospital_json, "
            "step_report, step_hospital, step_registration, step_navigation, "
            "note, status, created_at, updated_at "
            "FROM visit_plan"
        )
        params: List[Any] = []
        if status:
            sql += " WHERE status = ?"
            params.append(status)
        sql += " ORDER BY updated_at DESC, rowid DESC LIMIT ? OFFSET ?"
        params.extend([limit, offset])
        conn = self._connect()
        try:
            rows = conn.execute(sql, params).fetchall()
        finally:
            conn.close()
        items = []
        for row in rows:
            data = dict(row)
            data["report"] = None  # 列表不携带报告大对象
            data["hospital"] = _loads(data.pop("hospital_json", None), None)
            steps = {field: int(data.get(field, 0) or 0) for field in STEP_FIELDS}
            data["steps"] = steps
            data["progress"] = sum(steps.values())
            data["completed"] = data["progress"] >= len(STEP_FIELDS)
            hospital = data.get("hospital") or {}
            data["hospital_name"] = hospital.get("name") if isinstance(hospital, dict) else None
            items.append(data)
        return items

    def count(self, status: Optional[str] = None) -> int:
        conn = self._connect()
        try:
            if status:
                return int(
                    conn.execute(
                        "SELECT COUNT(1) FROM visit_plan WHERE status = ?", (status,)
                    ).fetchone()[0]
                )
            return int(conn.execute("SELECT COUNT(1) FROM visit_plan").fetchone()[0])
        finally:
            conn.close()

    def get(self, plan_id: str) -> Optional[Dict[str, Any]]:
        if not plan_id:
            return None
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM visit_plan WHERE id = ?", (plan_id,)).fetchone()
        finally:
            conn.close()
        if not row:
            return None
        return _decorate(dict(row))

    # ------------------------------------------------------------------
    def update(self, plan_id: str, **fields: Any) -> Optional[Dict[str, Any]]:
        """局部更新清单。

        支持：title / session_id / department / note / status /
              report(dict) / hospital(dict) / steps(dict)。
        未传入的字段保持不变；steps 只更新传入的步骤键。
        """
        if not plan_id:
            return None
        sets: List[str] = []
        params: List[Any] = []

        for name in _SCALAR_FIELDS:
            if name in fields and fields[name] is not None:
                value = fields[name]
                if name == "title":
                    value = str(value).strip()[:80] or "就医任务清单"
                elif name == "note":
                    value = str(value)[:2000]
                elif name == "status":
                    value = str(value)[:20]
                else:
                    value = str(value)[:120] if value is not None else None
                sets.append(f"{name} = ?")
                params.append(value)

        for name in _JSON_FIELDS:
            if name in fields and fields[name] is not None:
                column = f"{name}_json"
                sets.append(f"{column} = ?")
                params.append(json.dumps(fields[name], ensure_ascii=False))

        steps = fields.get("steps")
        if isinstance(steps, dict):
            for field in STEP_FIELDS:
                if field in steps and steps[field] is not None:
                    sets.append(f"{field} = ?")
                    params.append(1 if int(steps[field]) else 0)

        if not sets:
            return self.get(plan_id)

        sets.append("updated_at = ?")
        params.append(_now())
        params.append(plan_id)
        conn = self._connect()
        try:
            cur = conn.execute(f"UPDATE visit_plan SET {', '.join(sets)} WHERE id = ?", params)
            conn.commit()
            if cur.rowcount == 0:
                return None
        finally:
            conn.close()
        return self.get(plan_id)

    def set_steps(self, plan_id: str, steps: Dict[str, int]) -> Optional[Dict[str, Any]]:
        """便捷方法：只更新四步勾选状态。"""
        return self.update(plan_id, steps=steps)

    # ------------------------------------------------------------------
    def delete(self, plan_id: str) -> bool:
        conn = self._connect()
        try:
            cur = conn.execute("DELETE FROM visit_plan WHERE id = ?", (plan_id,))
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()

    def clear(self) -> int:
        conn = self._connect()
        try:
            cur = conn.execute("DELETE FROM visit_plan")
            conn.commit()
            return int(cur.rowcount or 0)
        finally:
            conn.close()

    # ------------------------------------------------------------------
    def _trim(self, conn: sqlite3.Connection) -> None:
        """只保留最近 max_items 条，防止演示库无限膨胀。"""
        conn.execute(
            """
            DELETE FROM visit_plan
            WHERE id NOT IN (
                SELECT id FROM visit_plan
                ORDER BY updated_at DESC, rowid DESC
                LIMIT ?
            )
            """,
            (self.max_items,),
        )
        conn.commit()


# ----------------------------------------------------------------------
# 模块级单例（路由层懒加载；测试可 monkeypatch get_visit_plan_store）
# ----------------------------------------------------------------------
_store: Optional[VisitPlanStore] = None


def get_visit_plan_store() -> VisitPlanStore:
    global _store
    if _store is None:
        _store = VisitPlanStore()
    return _store
