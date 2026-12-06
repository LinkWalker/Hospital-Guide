"""就诊准备清单的接口契约和规则分支。"""

import pytest
from fastapi.testclient import TestClient

from app.main import app


ENDPOINT = "/api/v1/report/prepare"
INITIAL_VISIT = {
    "department": "心血管内科",
    "visit_type": "initial",
    "patient_type": "general",
}


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as test_client:
        yield test_client


def checklist(client, **changes):
    response = client.post(ENDPOINT, json={**INITIAL_VISIT, **changes})
    assert response.status_code == 200
    return response.json()


def category_details(result):
    return {item["category"]: item["details"] for item in result["items"]}


def test_prepare_contract_and_department_alias(client):
    result = checklist(client, department="  心内科  ")
    assert result == checklist(client)
    assert result["department"] == "心血管内科"
    assert result["visit_type"] == "initial"
    assert result["patient_type"] == "general"
    assert result["disclaimer"].strip()
    assert len(result["items"]) == 6
    assert set(category_details(result)) == {
        "identification", "insurance", "records", "fasting", "companion", "questions"
    }
    for item in result["items"]:
        assert item["title"].strip()
        assert item["details"] and all(detail.strip() for detail in item["details"])


def test_followup_and_elderly_rules_compose(client):
    initial = category_details(checklist(client))
    followup = category_details(checklist(client, visit_type="followup"))
    elderly_followup = checklist(client, visit_type="followup", patient_type="elderly")
    tailored = category_details(elderly_followup)
    assert elderly_followup["visit_type"] == "followup"
    assert elderly_followup["patient_type"] == "elderly"
    assert followup["records"] != initial["records"]
    assert followup["questions"] != initial["questions"]
    assert tailored["records"] != initial["records"]
    assert tailored["companion"] != followup["companion"]


def test_department_preparation_and_unknown_department_fallback(client):
    gastro = category_details(checklist(client, department="消化内科"))
    unknown = checklist(client, department="  跨学科特色门诊  ")
    assert unknown["department"] == "跨学科特色门诊"
    general = category_details(unknown)
    assert gastro["records"] != general["records"]
    assert gastro["questions"] != general["questions"]
    assert gastro["fasting"] != general["fasting"]
    fasting = "".join(gastro["fasting"])
    assert "预约" in fasting and "确认" in fasting


@pytest.mark.parametrize("field", INITIAL_VISIT)
def test_required_preparation_fields(client, field):
    payload = INITIAL_VISIT.copy()
    del payload[field]
    assert client.post(ENDPOINT, json=payload).status_code == 422


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("department", " \t "),
        ("department", "科" * 81),
        ("department", None),
        ("visit_type", "无"),
        ("patient_type", "无"),
    ],
)
def test_invalid_preparation_fields(client, field, value):
    payload = {**INITIAL_VISIT, field: value}
    assert client.post(ENDPOINT, json=payload).status_code == 422
