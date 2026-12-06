"""语言理解回归测试：否定、口语词、时长和部位细节。"""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.modules.nlu import build_extractor


def test_negated_symptom_not_extracted():
    info = build_extractor().extract("我没有发烧但咳嗽")
    assert info.nature == "咳嗽"
    assert "发烧" not in info.accompanying


def test_negated_nature_is_skipped():
    info = build_extractor().extract("肚子不疼，就是胀")
    assert info.part == "腹部"
    assert info.nature == "胀"


def test_colloquial_and_duration():
    info = build_extractor().extract("昨天开始拉肚子")
    assert info.nature == "腹泻"
    assert info.duration == "1天"


def test_side_and_ambiguous_duration():
    info = build_extractor().extract("右下腹疼了两三天")
    assert info.part == "右下腹"
    assert info.nature == "痛"
    assert info.duration == "两三天"
