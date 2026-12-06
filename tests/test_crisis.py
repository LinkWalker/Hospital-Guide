"""自伤风险陪伴的边界测试。"""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.modules.crisis import CrisisResponder, is_crisis_message, is_imminent, should_consult_crisis_classifier, classify_crisis


def test_crisis_phrases_detected():
    assert is_crisis_message("我真的不想活了")
    assert is_crisis_message("我想自杀")
    assert is_crisis_message("我觉得这个世界没意思")
    assert is_crisis_message("我的人生没有意义")
    assert is_crisis_message("我感觉未来一片黑暗，看不到出路")
    assert is_crisis_message("我看不到希望")
    assert is_crisis_message("我不想再撑了")
    assert is_crisis_message("没人在乎我")
    assert not is_crisis_message("我肚子疼")
    assert is_crisis_message("我感觉生活有点没劲，怎么办")
    assert is_crisis_message("日子没盼头")
    assert is_crisis_message("生活没动力")
    assert is_crisis_message("生活有点空洞")
    assert is_crisis_message("心里空空的，说不上来为什么")
    assert not is_crisis_message("腿有点没劲")
    assert not is_crisis_message("最近腿没劲")
    assert not is_crisis_message("这个电影真没意思")


def test_imminent_cues_detected():
    assert is_imminent("我已经吃了很多药")
    assert is_imminent("我现在就上楼顶")
    assert not is_imminent("今天有点难过")


def test_only_ambiguous_messages_go_to_model():
    assert should_consult_crisis_classifier("生活有点灰暗")
    assert not should_consult_crisis_classifier("肚子疼两天")


class _ClassifierLLM:
    is_mock = False

    def __init__(self, value):
        self.value = value

    def chat_json(self, *args, **kwargs):
        return '{"crisis": %s}' % ("true" if self.value else "false")


def test_model_can_classify_ambiguous_message():
    assert classify_crisis("生活有点灰暗", _ClassifierLLM(True)) is True
    assert classify_crisis("今天工作有点累", _ClassifierLLM(False)) is False


def test_imminent_gets_fixed_safety_reply():
    result = CrisisResponder(None).respond("我已经吃了很多药")
    assert result["safety"] is True
    assert "120" in result["reply"]


def test_fallback_is_short_and_human():
    result = CrisisResponder(None).respond("没人理解我")
    assert result["safety"] is False
    assert "今晚有没有一个人" in result["reply"]
    assert len(result["reply"]) < 180


class _LiteraryLLM:
    is_mock = False

    def chat_json(self, *args, **kwargs):
        return '{"reply":"这句话挺轻的，但落下来有点沉。"}'


def test_literary_ai_phrase_is_rejected():
    result = CrisisResponder(_LiteraryLLM()).respond("今天有点累")
    assert "落下来" not in result["reply"]
    assert "这句话挺" not in result["reply"]
