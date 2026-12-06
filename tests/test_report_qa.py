"""报告后追问：推荐依据、挂号、导航、引用与安全边界。"""
import pytest
from fastapi.testclient import TestClient

from app.api import routes
from app.main import app
from app.modules.report_qa import ReportQA


def _report():
    return {
        "recommended_department": "消化内科",
        "alternative_departments": ["全科"],
        "basis": ["腹痛、恶心等症状与消化内科就诊规则匹配"],
        "booking_guide": "可通过医院官方挂号平台选择「消化内科」。",
        "navigation": "挂号后请根据院内导视前往消化内科，必要时询问导诊台。",
        "reminders": ["建议携带既往病历和检查报告", "如症状加重请及时就医"],
        "disclaimer": "仅供参考，不替代医生诊断",
        "evidence": ["腹痛、胃肠不适就诊提示：建议挂消化内科。"],
    }


def test_why_department_uses_report_and_knowledge_with_citations():
    qa = ReportQA(knowledge_docs=[{
        "source": "symptoms_guide.txt",
        "text": "腹痛、胃肠不适就诊提示：腹痛、恶心建议挂消化内科。",
    }])
    result = qa.ask("为什么推荐这个科？", _report())
    assert "消化内科" in result["answer"]
    assert "[1]" in result["answer"] and "[2]" in result["answer"]
    assert result["citations"][0]["source"] == "当前导诊报告 · 判断依据"
    assert result["citations"][1]["source"] == "知识库 · symptoms_guide.txt"
    assert result["disclaimer"]


@pytest.mark.parametrize("question,field,marker", [
    ("挂号注意什么？", "可通过医院官方挂号平台", "[2]"),
    ("怎么走？", "院内导视", "[1]"),
])
def test_booking_and_navigation(question, field, marker):
    result = ReportQA(knowledge_docs=[]).ask(question, _report())
    assert field in result["answer"]
    assert marker in result["answer"]
    assert result["citations"]


@pytest.mark.parametrize("question", ["我得了什么病？", "给我开药", "应该怎么治疗？"])
def test_medical_request_is_refused(question):
    result = ReportQA(knowledge_docs=[]).ask(question, _report())
    assert "不能" in result["answer"]
    assert "药物" in result["answer"] or "疾病" in result["answer"]
    assert result["citations"][0]["source"] == "当前导诊报告 · 免责声明"


def test_report_and_department_are_required():
    with pytest.raises(ValueError, match="问题不能为空"):
        ReportQA(knowledge_docs=[]).ask(" ", _report())
    with pytest.raises(ValueError, match="推荐科室"):
        ReportQA(knowledge_docs=[]).ask("为什么？", {"basis": ["无科室"]})


def test_report_ask_api_with_explicit_report():
    with TestClient(app) as client:
        resp = client.post("/api/v1/report/ask", json={
            "session_id": "report-qa-1",
            "question": "为什么推荐这个科？",
            "report": _report(),
        })
    assert resp.status_code == 200
    body = resp.json()
    assert body["session_id"] == "report-qa-1"
    assert body["question"] == "为什么推荐这个科？"
    assert "消化内科" in body["answer"]
    assert body["citations"]
    assert all(item["source"] and item["text"] for item in body["citations"])


def test_report_ask_api_reads_history_when_report_omitted(monkeypatch):
    class FakeHistory:
        def get(self, session_id):
            assert session_id == "history-report"
            return {"result": _report()}

    monkeypatch.setattr(routes, "get_history_store", lambda: FakeHistory())
    with TestClient(app) as client:
        resp = client.post("/api/v1/report/ask", json={
            "session_id": "history-report",
            "question": "挂号注意什么？",
        })
    assert resp.status_code == 200
    assert "医院官方挂号平台" in resp.json()["answer"]


def test_report_ask_api_returns_404_without_report(monkeypatch):
    monkeypatch.setattr(routes, "get_history_store", lambda: None)
    with TestClient(app) as client:
        resp = client.post("/api/v1/report/ask", json={
            "session_id": "missing-report",
            "question": "为什么推荐这个科？",
        })
    assert resp.status_code == 404
    assert "先生成导诊报告" in resp.json()["detail"]


@pytest.mark.parametrize("payload", [
    {},
    {"session_id": "a", "question": "   ", "report": _report()},
    {"session_id": " ", "question": "为什么？", "report": _report()},
    {"session_id": "a", "question": "长" * 501, "report": _report()},
])
def test_report_ask_api_validates_input(payload):
    with TestClient(app) as client:
        resp = client.post("/api/v1/report/ask", json=payload)
    assert resp.status_code == 422
