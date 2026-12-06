"""Agent 执行轨迹 / 流式接口的冒烟测试。"""
from fastapi.testclient import TestClient

from app.main import app


def test_chat_returns_trace():
    with TestClient(app) as client:
        resp = client.post(
            "/api/v1/chat",
            json={"session_id": "trace-smoke", "message": "肚子疼两天，偶尔反酸"},
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["type"] in {"question", "result", "urgent"}
    assert len(body["trace"]) >= 3
    assert {"加载会话", "急症拦截", "信息抽取"}.issubset({s["name"] for s in body["trace"]})
    assert body["total_ms"] >= 0


def test_chat_stream_emits_steps_and_final():
    with TestClient(app) as client:
        resp = client.post(
            "/api/v1/chat/stream",
            json={"session_id": "trace-stream", "message": "肚子疼两天，偶尔反酸"},
        )
    assert resp.status_code == 200
    text = resp.text
    assert "event: step" in text
    assert "event: final" in text
    assert "event: done" in text


def test_compare_requires_two_to_three_hospitals():
    with TestClient(app) as client:
        ok = client.get(
            "/api/v1/hospitals/compare",
            params=[("names", "福建省立医院"), ("names", "福建医科大学附属协和医院")],
        )
        bad = client.get("/api/v1/hospitals/compare", params=[("names", "福建省立医院")])
    assert ok.status_code == 200
    assert len(ok.json()["items"]) == 2
    assert bad.status_code == 422
