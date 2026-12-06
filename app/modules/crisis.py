"""自伤/自杀风险的安全响应。

这里不是心理治疗，也不假装 AI 能替代真人。
目标只有三个：接住情绪、确认当下安全、把 120/110/12356 和可信任的人放到手边。
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

CRISIS_OPENING = (
    "先别一个人扛。\n\n"
    "看到这句话，我很担心你。\n"
    "你能说出来，已经很不容易了。\n\n"
    "现在的痛是真的，但它不代表你以后的人生只能这样。\n"
    "你不需要现在就解决所有问题，也不用马上变好。\n"
    "我们先只做一件事：把这一分钟撑过去。\n\n"
    "你现在安全吗？身边有没有人可以陪着你？"
)

CRISIS_RESOURCES = [
    {
        "label": "如果现在有危险",
        "title": "拨打 120 / 110",
        "description": "或去最近的急诊，不要独处",
        "action": "tel:120",
    },
    {
        "label": "想找人说一说",
        "title": "心理援助 12356",
        "description": "全国统一心理援助热线",
        "action": "tel:12356",
    },
]

CRISIS_DISCLAIMER = "我是 AI 陪伴助手，不是心理咨询师或医生；如果情况紧急，请优先联系身边的人并拨打 120/110。"

_CRISIS_PATTERNS = [
    r"想死", r"自杀", r"不想活", r"活不下去", r"撑不下去", r"活着没意思", r"结束(?:自己|生命)",
    r"轻生", r"了结自己", r"离开这个世界", r"死了算了", r"想不开", r"自残", r"割腕", r"跳楼",
    r"(?:这个世界|世界|人生|生活|活着).{0,8}(?:没意思|没有意思|没意义|没有意义|没指望|没什么意思|没劲|没趣|没盼头|没动力|提不起劲|灰暗|无望|绝望)",
    r"(?:生活|日子|人生|活着|心里).{0,10}(?:没劲|没趣|没盼头|没动力|提不起劲|空落落|空洞|空虚|麻木|灰暗|无望|绝望)",
    r"(?:觉得|感觉)(?:生活|日子|人生).{0,8}(?:没劲|没意思|没有意思|没意义|没盼头|没动力|灰暗|无望|绝望)",
    r"心里.{0,6}(?:空|空落落|没着落)",
    r"(?:未来|前面|以后|将来).{0,8}(?:一片黑暗|看不到|没有出路|没有希望)",
    r"看不到(?:出路|希望)", r"没有出路", r"一片黑暗",
    r"不想(?:再)?(?:撑|坚持|继续)", r"(?:不如|还不如)死(?:了)?", r"消失(?:就好了|算了)",
    r"没人在乎", r"想解脱", r"死了更好",
]
_IMMINENT_PATTERNS = [
    r"已经(?:吃|吞|割|跳|上吊|开)", r"准备(?:现在|马上|今晚)", r"现在就去死",
    r"马上去死", r"遗书|安眠药|刀片|楼顶|绳子",
]


def is_crisis_message(text: str) -> bool:
    value = str(text or "")
    return any(re.search(pattern, value) for pattern in _CRISIS_PATTERNS)


def is_imminent(text: str) -> bool:
    value = str(text or "")
    return any(re.search(pattern, value) for pattern in _IMMINENT_PATTERNS)


_AMBIGUOUS_CUES = re.compile(
    r"(生活|人生|日子|活着|未来|世界|心里|情绪|绝望|灰暗|没意思|没有意思|没劲|"
    r"无望|麻木|空落落|撑不住|撑不下去|不想活|消失)"
)


def should_consult_crisis_classifier(text: str) -> bool:
    """对“可能是情绪表达”的句子再让模型判断一次；纯身体症状不额外加延迟。"""
    return bool(_AMBIGUOUS_CUES.search(str(text or "")))


def classify_crisis(text: str, llm=None) -> bool:
    """模型安全分类：只回答是不是需要进入陪伴模式。"""
    if not llm or getattr(llm, "is_mock", True):
        return False
    messages = [
        {
            "role": "system",
            "content": (
                "你是医疗导诊系统的安全分类器。判断用户的话是否在表达："
                "不想活、想自伤/自杀、结束生命，或生活失去意义、绝望到需要陪伴。"
                "普通身体不适、短暂情绪低落、影视剧情、玩笑不算。"
                "只输出 JSON：{\"crisis\":true} 或 {\"crisis\":false}。"
            ),
        },
        {"role": "user", "content": str(text or "")[:500]},
    ]
    try:
        content = llm.chat_json(messages, max_tokens=40, timeout=4.0)
        if not content:
            return False
        start, end = content.find("{"), content.rfind("}")
        data = json.loads(content[start:end + 1]) if start != -1 and end != -1 else {}
        return data.get("crisis") is True
    except Exception as exc:  # noqa: BLE001 - 分类失败回退规则，不阻塞正常分诊
        logger.warning("危机分类失败：%s: %s", type(exc).__name__, exc)
        return False


def _safety_reply() -> str:
    return (
        "听到你现在可能已经在行动，我很担心你。\n"
        "请先不要一个人待着：把可能伤害自己的东西放远，联系一个你现在能联系到的人，"
        "让对方陪着你；如果已经受伤或准备马上行动，请立即拨打 120/110，或去最近的急诊。\n"
        "你不需要先解释清楚，先让自己安全下来。"
    )


class CrisisResponder:
    """有模型的温柔倾听；没有模型时用固定的低风险回应兜底。"""

    def __init__(self, llm=None):
        self._llm = llm

    def respond(self, message: str, history: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        text = str(message or "").strip()
        if is_imminent(text):
            return {
                "reply": _safety_reply(),
                "show_resources": True,
                "safety": True,
            }
        if self._llm and not getattr(self._llm, "is_mock", True):
            reply = self._llm_reply(text, history or [])
            if reply:
                return {"reply": reply, "show_resources": True, "safety": False}
        return {
            "reply": self._fallback_reply(text),
            "show_resources": True,
            "safety": False,
        }

    @staticmethod
    def _fallback_reply(text: str) -> str:
        """没有模型时的几句人话，避免模板感。"""
        if any(word in text for word in ("想死", "自杀", "不想活", "结束自己", "轻生")):
            return (
                "听到你说想死，我心里一沉。\n"
                "你能说出来，说明你还在努力。\n"
                "现在你身边有人吗？"
            )
        if any(word in text for word in ("不想说", "没事", "不知道说什么")):
            return "好，不急着说。\n你可以先坐一会儿，我在这儿。"
        if any(word in text for word in ("没人", "一个人", "孤独")):
            return "那种没人能说话的感觉，确实很难熬。\n今晚有没有一个人，哪怕不太熟，能陪你待一会儿？"
        if any(word in text for word in ("累", "撑不住", "难受")):
            return "听起来你已经撑了很久。\n先不用急着振作，你可以跟我说说，最累的是哪一部分。"
        return (
            "嗯，我在听。\n"
            "你慢慢说，不用组织语言。\n"
            "现在最难受的是哪件事？"
        )

    def _llm_reply(self, message: str, history: List[Dict[str, Any]]) -> str:
        clean_history = []
        for item in history[-8:]:
            role = item.get("role")
            content = str(item.get("content") or "").strip()
            if role in ("user", "assistant") and content:
                clean_history.append({"role": role, "content": content[:800]})
        messages = [
            {
                "role": "system",
                "content": (
                    "你是一个愿意认真听人说话的陪伴者，不是心理咨询师或医生。"
                    "说话像普通人：短句、具体、留白，不要写成一段完美的安慰文。"
                    "先回应对方刚刚说的具体内容或情绪，用对方自己的词，不要只回“很难受”；"
                    "如果对方是第一次说“想死/不想活”，先用一句人话接住"
                    "（例如“听到你说想死，我心里一沉。你能说出来，说明你还在努力。”），"
                    "再轻轻问一句安全；不要一上来只给急救流程或盘问计划。"
                    "不要急着总结、讲道理、给建议。"
                    "一次最多问一个很小的问题；对方在倾诉时可以先不问。"
                    "不要每轮都先确认安全；只有对方提到具体打算、道别、危险时，才把安全确认放前面。"
                    "不要问“你打算怎么做”“今晚打算怎么过”这类可能引导计划的问题；"
                    "需要确认安全时，只问身边有没有人、现在是否安全。"
                    "不要重复上一轮的开头。可以没有问句，只接一句“嗯，我在听”。"
                    "不要用比喻、对仗、金句或“这句话挺轻/有点沉”这种评论句；"
                    "不要写“这句话……”，直接说人话。"
                    "不要说“想开点”“你还有家人”“死都不怕还怕活着”。"
                    "禁止诊断、开药、给剂量、提供自伤方法、承诺治愈或保密。"
                    "如果用户说自己已经或准备伤害自己，停止普通倾听，直接、具体地建议他联系身边的人、"
                    "拨打 120/110 或去急诊。"
                    "需要时自然提一次 12356，不要每轮重复。"
                    "回复 2–3 句，30–100 字。直接输出回复本身，不要 JSON、不要引号、不要解释。"
                ),
            },
        ]
        messages.extend(clean_history)
        messages.append({"role": "user", "content": message[:1200]})
        try:
            if hasattr(self._llm, "chat_text"):
                content = self._llm.chat_text(messages, max_tokens=320, timeout=20.0)
            else:
                content = self._llm.chat_json(messages, max_tokens=320, timeout=20.0)
            if not content:
                return ""
            text = str(content).strip()
            if text.startswith("{"):
                start, end = text.find("{"), text.rfind("}")
                data = json.loads(text[start:end + 1]) if start != -1 and end != -1 else {}
                reply = str(data.get("reply") or "").strip()
            else:
                reply = text.strip().strip('"').strip("“”").strip()
            reply = re.sub(r"[\r\n]{3,}", "\n\n", reply)
            if not reply or len(reply) > 260:
                return ""
            if any(word in reply for word in ("割腕", "跳楼", "上吊", "安眠药", "剂量", "怎么死")):
                return ""
            if any(phrase in reply for phrase in ("打算怎么", "打算做", "计划怎么", "今晚打算")):
                return ""
            if any(phrase in reply for phrase in (
                "你并不孤单", "我理解你的感受", "请记住", "总而言之", "首先", "其次",
                "落下来", "挺轻的", "这句话挺", "这句话看着", "这句话听着",
            )):
                return ""
            if reply.startswith("这句话"):
                return ""
            return reply
        except Exception as exc:  # noqa: BLE001 - 陪伴失败也要给固定回应
            logger.warning("危机陪伴模型失败：%s: %s", type(exc).__name__, exc)
            return ""
