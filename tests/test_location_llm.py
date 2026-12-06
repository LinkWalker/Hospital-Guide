"""位置搜索词规范化的回退测试。"""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.modules.location_llm import normalize_location_query


class FakeLLM:
    is_mock = False

    def __init__(self, content):
        self.content = content

    def chat_json(self, *args, **kwargs):
        return self.content


def test_normalize_alias():
    query, used = normalize_location_query("协和旗山", FakeLLM('{"query":"福建医科大学附属协和医院旗山院区","confidence":0.9}'))
    assert used is True
    assert query == "福建医科大学附属协和医院旗山院区"


def test_bad_json_falls_back():
    query, used = normalize_location_query("福大", FakeLLM("not json"))
    assert query == "福大"
    assert used is False


def test_unsafe_query_falls_back():
    query, used = normalize_location_query("省立", FakeLLM('{"query":"<script>alert(1)</script>","confidence":0.9}'))
    assert query == "省立"
    assert used is False
