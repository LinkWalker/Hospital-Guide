"""就医任务清单（visit_plan）存储与 API 测试。

覆盖马天鸿任务：报告 → 选医院 → 挂号 → 导航，
四步可勾选、可保存、可恢复；SQLite 表 CRUD + /api/v1/visit-plan 接口。
"""
import shutil
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api import visit_plan_routes
from app.db.visit_plan_store import VisitPlanStore
from app.main import app


@pytest.fixture
def tmp_dir():
    """项目内临时目录：避免 pytest 默认临时目录在受限环境不可写。"""
    path = Path(f"visit-plan-test-{uuid.uuid4().hex[:10]}")
    path.mkdir()
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def _hospital(name="福建省立医院"):
    return {
        "name": name,
        "level": "三甲",
        "address": "福州市鼓楼区东街134号",
        "latitude": 26.0813,
        "longitude": 119.2986,
        "distance_km": 0.8,
        "registration_channel": "114预约挂号平台/医院公众号",
        "registration_url": "",
        "map_url": "https://uri.amap.com/marker?position=119.2986,26.0813",
        "source": "local",
    }


def test_visit_plan_store_crud_steps_and_progress(tmp_dir):
    store = VisitPlanStore(db_path=str(tmp_dir / "vp.db"), max_items=10)

    # 创建：默认“报告”步已完成
    plan = store.create(
        title="胸痛就医清单",
        session_id="s-1",
        department="心血管内科",
        report={"recommended_department": "心血管内科", "basis": ["胸闷"]},
    )
    assert plan["id"].startswith("vp-")
    assert plan["steps"]["step_report"] == 1
    assert plan["steps"]["step_hospital"] == 0
    assert plan["progress"] == 1
    assert plan["completed"] is False
    assert plan["report"]["recommended_department"] == "心血管内科"
    assert plan["hospital"] is None

    # 勾选“选医院”并回填医院快照
    updated = store.update(
        plan["id"],
        hospital=_hospital(),
        steps={"step_hospital": 1},
    )
    assert updated["steps"]["step_hospital"] == 1
    assert updated["progress"] == 2
    assert updated["hospital"]["name"] == "福建省立医院"
    assert updated["hospital_name"] == "福建省立医院"

    # 勾选挂号、导航 → 全部完成
    done = store.set_steps(
        plan["id"],
        {"step_registration": 1, "step_navigation": 1},
    )
    assert done["progress"] == 4
    assert done["completed"] is True

    # 列表摘要：不含 report 大对象，但带医院名与进度
    items = store.list()
    assert len(items) == 1
    assert items[0]["id"] == plan["id"]
    assert items[0]["hospital_name"] == "福建省立医院"
    assert items[0]["progress"] == 4
    assert "report" not in items[0] or items[0]["report"] is None

    # 详情可恢复全部字段
    detail = store.get(plan["id"])
    assert detail["report"]["basis"] == ["胸闷"]
    assert detail["hospital"]["address"].startswith("福州市")

    # 备注更新
    noted = store.update(plan["id"], note="周六上午去")
    assert noted["note"] == "周六上午去"

    # 删除 / 不存在
    assert store.delete(plan["id"]) is True
    assert store.get(plan["id"]) is None
    assert store.delete("missing") is False
    assert store.clear() == 0


def test_visit_plan_store_list_order_and_status_filter(tmp_dir):
    store = VisitPlanStore(db_path=str(tmp_dir / "vp2.db"))
    p1 = store.create(title="清单一", status="active")
    p2 = store.create(title="清单二", status="done")
    store.update(p2["id"], steps={"step_report": 1, "step_hospital": 1,
                                 "step_registration": 1, "step_navigation": 1})

    assert store.count() == 2
    assert store.count(status="done") == 1
    active = store.list(status="active")
    assert [x["id"] for x in active] == [p1["id"]]
    # 默认按更新时间倒序：p2 后更新，排在最前
    assert store.list()[0]["id"] == p2["id"]


@pytest.fixture
def client(tmp_dir, monkeypatch):
    store = VisitPlanStore(db_path=str(tmp_dir / "api-vp.db"))
    monkeypatch.setattr(visit_plan_routes, "get_visit_plan_store", lambda: store)
    with TestClient(app) as c:
        yield c, store


def test_visit_plan_api_end_to_end(client):
    c, store = client

    # 创建
    r = c.post("/api/v1/visit-plan", json={
        "title": "腹痛就医清单",
        "session_id": "h-1",
        "department": "消化内科",
        "report": {"recommended_department": "消化内科"},
    })
    assert r.status_code == 201, r.text
    plan = r.json()
    pid = plan["id"]
    assert plan["steps"]["step_report"] == 1
    assert plan["progress"] == 1

    # 列表
    lst = c.get("/api/v1/visit-plan").json()
    assert lst["total"] == 1
    assert lst["items"][0]["id"] == pid

    # 详情
    detail = c.get(f"/api/v1/visit-plan/{pid}").json()
    assert detail["department"] == "消化内科"
    assert detail["report"]["recommended_department"] == "消化内科"

    # PATCH：选医院 + 勾选
    r = c.patch(f"/api/v1/visit-plan/{pid}", json={
        "hospital": _hospital("福建医科大学附属第一医院"),
        "steps": {"step_hospital": 1},
        "note": "带医保卡",
    })
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["hospital"]["name"] == "福建医科大学附属第一医院"
    assert body["steps"]["step_hospital"] == 1
    assert body["note"] == "带医保卡"

    # PATCH：挂号 + 导航
    r = c.patch(f"/api/v1/visit-plan/{pid}", json={
        "steps": {"step_registration": 1, "step_navigation": 1},
    })
    assert r.status_code == 200
    assert r.json()["completed"] is True

    # 404
    assert c.get("/api/v1/visit-plan/nope").status_code == 404
    assert c.patch("/api/v1/visit-plan/nope", json={"note": "x"}).status_code == 404
    assert c.delete("/api/v1/visit-plan/nope").status_code == 404

    # 删除单条
    assert c.delete(f"/api/v1/visit-plan/{pid}").status_code == 204
    assert c.get(f"/api/v1/visit-plan/{pid}").status_code == 404


def test_visit_plan_api_clear_and_validation(client):
    c, _ = client
    c.post("/api/v1/visit-plan", json={"title": "清单A"})
    c.post("/api/v1/visit-plan", json={"title": "清单B"})
    assert c.get("/api/v1/visit-plan").json()["total"] == 2

    # 标题为空字符串时由 store 兜底为默认标题（schema 仅限制最大长度）
    r = c.post("/api/v1/visit-plan", json={"title": "   "})
    assert r.status_code == 201
    assert r.json()["title"] == "就医任务清单"

    # 非法经纬度被 Pydantic 拒绝（422）
    r = c.post("/api/v1/visit-plan", json={
        "hospital": {"name": "测试医院", "latitude": 999, "longitude": 0},
    })
    assert r.status_code == 422

    # 清空
    assert c.delete("/api/v1/visit-plan").status_code == 204
    assert c.get("/api/v1/visit-plan").json()["total"] == 0
