"""信息抽取模块（NLU）：从用户口语中提取结构化症状信息。

双通道：
1. 规则 / 词典抽取（正则 + 医学词典）：快速、零成本、可审计；
2. LLM 结构化抽取（可选）：对规则抽不到的复杂描述兜底，需要配真实大模型。

两个通道结果合并去重，置信度低视为"未收集"，留给多轮追问。
"""
import json
import logging
import re
from typing import List, Optional

from ..schemas.models import SymptomInfo

logger = logging.getLogger(__name__)

# 部位词典：口语词 → 规范部位名
# 顺序规则：所有复合词（长词）必须排在单字兜底词之前！
# 反例："屁眼"含"眼"，若"眼"在前会先命中眼部；"手指"含"手"、"额头"含"头"同理。
_PART_MAP = {
    # ---- 复合词（长词）优先 ----
    # 头面部
    "后脑勺": "头部", "脑袋": "头部", "额头": "面部", "下巴": "面部", "腮帮": "面部",
    # 胸/腹
    "右下腹": "右下腹", "左下腹": "左下腹", "右上腹": "右上腹", "左上腹": "左上腹",
    "右侧腹": "右侧腹", "左侧腹": "左侧腹", "下腹": "下腹", "上腹": "上腹",
    "胸部": "胸部", "胸口": "胸部", "心口": "胸部", "心脏": "胸部",
    "乳房": "乳房", "乳腺": "乳房", "乳头": "乳房",
    "腹部": "腹部", "肚子": "腹部",
    # 眼耳鼻喉
    "眼睛": "眼部",
    "耳朵": "耳鼻喉", "嗓子": "咽喉", "咽喉": "咽喉", "喉咙": "咽喉",
    # 关节/骨骼
    "肩膀": "肩膀", "颈椎": "颈椎", "脖子": "颈椎",
    "背部": "腰背",
    # 四肢
    "手臂": "手臂", "手腕": "手腕", "手指": "手指",
    "下肢": "下肢", "脚踝": "脚踝", "脚腕": "脚踝", "脚趾": "脚趾",
    # 皮肤/口腔
    "皮肤": "皮肤", "口腔": "口腔",
    # 泌尿/生殖（含俗语）
    "生殖器": "生殖器", "阴茎": "生殖器", "龟头": "生殖器", "包皮": "生殖器",
    "睾丸": "生殖器", "蛋蛋": "生殖器", "阴囊": "生殖器",
    "阴唇": "生殖器", "外阴": "生殖器", "阴道": "生殖器", "前列腺": "生殖器", "白带": "生殖器",
    "下面": "生殖器", "私处": "生殖器", "裆部": "生殖器", "腹股沟": "腹股沟",
    "肛门": "肛门", "屁眼": "肛门", "痔疮": "肛门", "屁股": "臀部",
    "泌尿": "尿道",
    # ---- 单字兜底（最后） ----
    "头": "头部", "腮": "面部",
    "胸": "胸部", "胃": "腹部", "腹": "腹部",
    "眼": "眼部", "耳": "耳鼻喉", "鼻": "耳鼻喉",
    "关节": "关节", "膝盖": "关节", "肩": "肩膀", "颈": "颈椎", "脖": "颈椎",
    "背": "腰背", "腰": "腰背",
    "手": "手臂", "腿": "下肢", "脚": "下肢",
    "牙": "口腔", "尿": "尿道",
}

# 性质关键词（长词在前，单字兜底在后）
_NATURE_WORDS = {
    "闷": "闷", "胀": "胀", "痛": "痛", "疼": "痛", "烧心": "烧灼", "反酸": "反酸",
    "痒": "痒", "麻": "麻", "头晕": "头晕", "眩晕": "眩晕", "乏力": "乏力", "恶心": "恶心",
    "呕吐": "呕吐", "咳嗽": "咳嗽", "发烧": "发烧", "发热": "发热", "腹泻": "腹泻",
    "心慌": "心慌", "心悸": "心悸", "喘": "气短", "气短": "气短",
    "酸": "酸", "灼": "烧灼", "晕": "头晕", "咳": "咳嗽", "吐": "呕吐", "泻": "腹泻", "烧": "发烧",
    "扭伤": "扭伤", "挫伤": "扭伤", "擦伤": "外伤",
    "拉肚子": "腹泻", "喘不上气": "气短", "没力气": "乏力", "浑身没劲": "乏力",
    "想吐": "呕吐", "作呕": "呕吐", "反胃": "恶心",
}

# 伴随症状
_ACCOMPANY_WORDS = [
    "出冷汗", "大汗", "发绀", "唇紫", "放射", "左肩", "昏厥", "抽搐", "意识不清", "发热",
    "发烧", "腹泻", "呕吐", "恶心", "耳鸣", "失眠", "视物模糊", "消瘦", "多饮多尿",
]

# 时长正则：数字 + 时间单位
_DURATION_RE = re.compile(r"([一二两三四五六七八九十0-9]+(?:天|周|个月|小时|月|年|日))")
_DURATION_HINTS = [
    ("昨天", "1天"), ("前天", "2天"), ("今天", "当天"),
    ("好几天", "几天"), ("半天", "半天"), ("半个月", "半个月"),
    ("一个多月", "1个多月"), ("两三天", "两三天"),
]
# 否定词：用于排除“没有发烧”“肚子不疼”这类被否定的症状
_NEGATION_RE = re.compile(r"(没有|没|无|不|未|否认|并无|从没|从未|并未|不是)[^，。；,;]{0,4}$")
_POPULATION_WORDS = ["成人", "成年人", "老人", "老年人", "儿童", "孩子", "小孩", "孕妇", "婴幼儿", "新生儿"]


class InfoExtractor:
    """信息抽取器。构造时可选传入 LLM 网关做兜底抽取。"""

    def __init__(self, llm_gateway=None):
        self._llm = llm_gateway

    def extract(self, text: str) -> SymptomInfo:
        """从一段用户文本抽取结构化症状信息。"""
        # 通道1：规则抽取
        rule_info = self._rule_extract(text)
        # 通道2：LLM 兜底（仅在配置了真实模型、规则覆盖不足且描述较长时启用）
        llm_info = None
        if self._llm and not self._llm.is_mock and getattr(self._llm, "extract_enabled", True):
            filled = sum(1 for value in (
                rule_info.part, rule_info.nature, rule_info.duration, rule_info.population
            ) if value)
            # 短回答（“3天”“成人”“没有”）和规则已覆盖的句子不调模型，
            # 避免每一轮追问都多等 1–2 秒。
            if filled < 2 and len(text.strip()) >= 12:
                llm_info = self._llm_extract(text)
        # 合并：LLM 结果补充规则未抽到的字段
        merged = self._merge(rule_info, llm_info)
        return merged

    # ---------------- 规则通道 ----------------
    @staticmethod
    def _is_negated(text: str, index: int) -> bool:
        prefix = text[max(0, index - 10):index]
        # 否定只作用于同一分句，不能跨过“但/不过/还有”等转折词
        prefix = re.split(r"[，。；,;]|但|不过|可是|而|却|还有", prefix)[-1]
        return bool(_NEGATION_RE.search(prefix))

    def _first_unnegated(self, text: str, words) -> str:
        for word in words:
            index = text.find(word)
            while index != -1:
                if not self._is_negated(text, index):
                    return word
                index = text.find(word, index + len(word))
        return ""

    def _rule_extract(self, text: str) -> SymptomInfo:
        s = SymptomInfo()
        part_word = self._first_unnegated(text, _PART_MAP.keys())
        if part_word:
            s.part = _PART_MAP[part_word]
        nature_word = self._first_unnegated(text, _NATURE_WORDS.keys())
        if nature_word:
            s.nature = _NATURE_WORDS[nature_word]
        for hint, value in _DURATION_HINTS:
            if hint in text:
                s.duration = value
                break
        if not s.duration:
            m = _DURATION_RE.search(text)
            if m:
                s.duration = m.group(1)
        for word in _ACCOMPANY_WORDS:
            index = text.find(word)
            while index != -1:
                if not self._is_negated(text, index):
                    s.accompanying.append(word)
                    break
                index = text.find(word, index + len(word))
        for word in _POPULATION_WORDS:
            if word in text:
                s.population = word
                break
        return s

    # ---------------- LLM 兜底通道 ----------------
    def _llm_extract(self, text: str) -> SymptomInfo:
        """让模型只做字段抽取，不参与科室判断；任何异常都回退到规则结果。"""
        messages = [
            {
                "role": "system",
                "content": (
                    "你是导诊系统的症状信息抽取器，只抽取用户明确说出的信息，不做诊断、不猜病。"
                    "只返回一个 JSON 对象，不要 Markdown。字段："
                    "part（身体部位，字符串或 null）、nature（症状性质，字符串或 null）、"
                    "duration（持续时长，字符串或 null）、accompanying（伴随症状字符串数组）、"
                    "population（人群，字符串或 null）。没有提到的字段填 null 或 []。"
                    "特别注意否定：如“没有发烧”“肚子不疼”表示没有该症状，不要填入对应字段；"
                    "不确定的内容填 null，禁止推断。"
                ),
            },
            {"role": "user", "content": "用户原话：" + text},
        ]
        try:
            content = self._llm.chat_json(messages, max_tokens=220, timeout=8.0)
            if not content:
                return SymptomInfo()
            start, end = content.find("{"), content.rfind("}")
            if start == -1 or end == -1:
                return SymptomInfo()
            data = json.loads(content[start:end + 1])
            if not isinstance(data, dict):
                return SymptomInfo()
            info = SymptomInfo()
            info.part = self._canonical_part(data.get("part"))
            info.nature = self._canonical_nature(data.get("nature"))
            duration = str(data.get("duration") or "").strip()
            if re.search(r"(小时|天|周|个月|月|年|日)", duration):
                info.duration = duration
            accompanying = data.get("accompanying") or []
            if isinstance(accompanying, str):
                accompanying = [accompanying]
            info.accompanying = [
                str(item).strip() for item in accompanying
                if str(item).strip()
            ][:6]
            info.population = self._canonical_population(data.get("population"))
            return info
        except Exception as exc:  # noqa: BLE001 - 抽取失败必须静默回退
            logger.warning("LLM 症状抽取失败，回退规则：%s: %s", type(exc).__name__, exc)
            return SymptomInfo()

    @staticmethod
    def _canonical_part(value) -> str:
        text = str(value or "").strip()
        if not text:
            return ""
        if text in _PART_MAP.values():
            return text
        for word, norm in _PART_MAP.items():
            if word in text:
                return norm
        return text[:20]

    @staticmethod
    def _canonical_nature(value) -> str:
        text = str(value or "").strip()
        if not text:
            return ""
        if text in _NATURE_WORDS.values():
            return text
        for word, norm in _NATURE_WORDS.items():
            if word in text:
                return norm
        return text[:20]

    @staticmethod
    def _canonical_population(value) -> str:
        text = str(value or "").strip()
        if not text:
            return ""
        for word in _POPULATION_WORDS:
            if word in text:
                return word
        return text[:10]

    # ---------------- 合并 ----------------
    @staticmethod
    def _merge(rule: SymptomInfo, llm: Optional[SymptomInfo]) -> SymptomInfo:
        if not llm:
            return rule
        rule = rule.model_copy(deep=True)
        if not rule.part and llm.part:
            rule.part = llm.part
        if not rule.nature and llm.nature:
            rule.nature = llm.nature
        if not rule.duration and llm.duration:
            rule.duration = llm.duration
        if not rule.population and llm.population:
            rule.population = llm.population
        rule.accompanying = list(dict.fromkeys(rule.accompanying + llm.accompanying))
        return rule


# 供编排层使用的默认实例
def build_extractor(llm_gateway=None) -> InfoExtractor:
    return InfoExtractor(llm_gateway)


