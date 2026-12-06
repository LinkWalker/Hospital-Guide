"""报告后追问：只依据当前导诊报告与内置知识库作答。

支持解释科室推荐、补充挂号注意事项和院内导航。回答中的 ``[1]``、``[2]``
与返回的 citations 顺序一一对应；不调用模型自由发挥，避免诊断、开药或编造路线。
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional

from ..knowledge.loader import load_medical_docs


_DISCLAIMER = "本回答仅用于解释导诊报告，不构成疾病诊断、药物或治疗建议。"
_MEDICAL_REQUEST_RE = re.compile(
    r"什么病|确诊|诊断|开药|吃什么药|用药|药量|剂量|治疗方案|怎么治疗|如何根治|能否治愈"
)


def _text(value: Any) -> str:
    return str(value or "").strip()


def _string_list(value: Any) -> List[str]:
    if not isinstance(value, list):
        return []
    return [_text(item) for item in value if _text(item)]


def _citation(source: str, text: Any) -> Dict[str, str]:
    return {"source": source, "text": _text(text)}


def _compact(text: str, limit: int = 180) -> str:
    value = " ".join(text.split())
    return value if len(value) <= limit else value[: limit - 1] + "…"


class ReportQA:
    """基于报告字段和知识库条目的可解释问答器。"""

    def __init__(self, knowledge_docs: Optional[List[dict]] = None, llm=None):
        # 允许测试注入小型知识库；正常运行时仍走项目统一的数据加载器。
        self._docs = load_medical_docs() if knowledge_docs is None else knowledge_docs
        self._llm = llm

    def ask(self, question: str, report: Dict[str, Any]) -> Dict[str, Any]:
        question = _text(question)
        department = _text(report.get("recommended_department"))
        if not question:
            raise ValueError("问题不能为空")
        if not department:
            raise ValueError("当前报告缺少推荐科室")

        if _MEDICAL_REQUEST_RE.search(question):
            return self._medical_boundary(report)
        if re.search(r"为什么|依据|原因|哪个科|什么科|推荐.*科|科室.*理由", question):
            fallback = self._why_department(report)
        elif re.search(r"挂号|预约|证件|医保|准备|注意什么|注意事项", question):
            fallback = self._booking(report)
        elif re.search(r"怎么走|如何走|导航|路线|在哪|哪里|楼层|位置", question):
            fallback = self._navigation(report)
        else:
            fallback = self._summary(question, report)
        if self._llm and not self._llm.is_mock:
            answer = self._llm_answer(question, report)
            if answer:
                return self._result([answer], fallback.get("citations") or [])
        return fallback

    def _llm_answer(self, question: str, report: Dict[str, Any]) -> str:
        """让模型把报告解释得自然一些，但只允许使用报告内已有事实。"""
        context = {
            "推荐科室": report.get("recommended_department"),
            "备选科室": report.get("alternative_departments"),
            "判断依据": report.get("basis"),
            "挂号指引": report.get("booking_guide"),
            "院内导航": report.get("navigation"),
            "就医提醒": report.get("reminders"),
        }
        messages = [
            {
                "role": "system",
                "content": (
                    "你是导诊报告解释助手。只能依据给定报告字段回答，不能诊断疾病、"
                    "不能开药/给剂量/给治疗方案、不能编造报告没有的楼层或路线。"
                    "回答控制在两句以内、80 个汉字以内，直接说结论。"
                    "只输出 JSON：{\"answer\":\"...\"}。"
                ),
            },
            {
                "role": "user",
                "content": "报告：" + json.dumps(context, ensure_ascii=False) + "\n问题：" + question,
            },
        ]
        try:
            content = self._llm.chat_json(messages, max_tokens=180, timeout=8.0)
            if not content:
                return ""
            start, end = content.find("{"), content.rfind("}")
            data = json.loads(content[start:end + 1]) if start != -1 and end != -1 else {}
            answer = _text(data.get("answer") if isinstance(data, dict) else "")
            answer = re.sub(r"\[\d+\]", "", answer).strip()
            if not answer or len(answer) > 160:
                return ""
            if _MEDICAL_REQUEST_RE.search(answer):
                return ""
            return answer
        except Exception:  # noqa: BLE001 - 解释失败直接回退模板
            return ""

    def _why_department(self, report: Dict[str, Any]) -> Dict[str, Any]:
        department = _text(report.get("recommended_department"))
        basis = _string_list(report.get("basis"))
        basis_text = "；".join(basis) if basis else "当前报告未列出更多判断依据"
        citations = [_citation("当前导诊报告 · 判断依据", basis_text)]
        answer = [f"报告建议优先挂【{department}】，依据是：{basis_text}[1]。"]

        docs = self._department_docs(department)
        for index, doc in enumerate(docs[:2], start=2):
            excerpt = _compact(_text(doc.get("text")))
            if not excerpt:
                continue
            answer.append(f"知识库补充提示：{excerpt}[{index}]")
            citations.append(_citation(f"知识库 · {doc.get('source') or '内置资料'}", doc.get("text")))

        if not docs:
            # 数据库知识条目暂时缺失时，报告已保存的检索证据仍可追溯。
            evidence = _string_list(report.get("evidence"))
            if evidence:
                answer.append(f"报告检索证据补充：{_compact(evidence[0])}[2]")
                citations.append(_citation("当前导诊报告 · 检索证据", evidence[0]))

        alternatives = _string_list(report.get("alternative_departments"))
        if alternatives:
            answer.append("报告同时列出备选科室：" + "、".join(alternatives) + "。")
        answer.append("科室推荐只用于诊前分诊，不代表已经确诊。")
        return self._result(answer, citations)

    def _booking(self, report: Dict[str, Any]) -> Dict[str, Any]:
        guide = _text(report.get("booking_guide"))
        department = _text(report.get("recommended_department"))
        citations = [_citation("当前导诊报告 · 挂号指引", guide or f"推荐科室：{department}")]
        if guide:
            answer = [guide + "[1]"]
        else:
            answer = ["当前报告没有更具体的挂号渠道说明，请以医院官方平台或现场导诊台信息为准[1]。"]

        reminders = _string_list(report.get("reminders"))
        if reminders:
            answer.append("报告中的就医提醒包括：" + "；".join(reminders) + "[2]。")
            citations.append(_citation("当前导诊报告 · 就医提醒", "；".join(reminders)))
        answer.append("报告未提供的放号时间、号源和费用，不作推测，请以医院官方公告为准。")
        return self._result(answer, citations)

    def _navigation(self, report: Dict[str, Any]) -> Dict[str, Any]:
        navigation = _text(report.get("navigation"))
        department = _text(report.get("recommended_department"))
        citations = [_citation("当前导诊报告 · 院内导航", navigation or f"推荐科室：{department}")]
        if navigation:
            answer = [navigation + "[1]"]
        else:
            answer = ["当前报告未包含详细路线，请到院后查看院内导视或询问导诊台[1]。"]
        answer.append("我不会编造报告之外的楼层、诊室或路线；选择医院后可继续查看对应导航。")
        return self._result(answer, citations)

    def _medical_boundary(self, report: Dict[str, Any]) -> Dict[str, Any]:
        disclaimer = _text(report.get("disclaimer")) or _DISCLAIMER
        citations = [_citation("当前导诊报告 · 免责声明", disclaimer)]
        return self._result(
            [
                "不能根据这份报告判断具体疾病，也不能提供药物、剂量或治疗方案。"
                "当前报告仅用于诊前分诊和就医导航[1]。请向接诊医生说明症状并遵循医嘱；"
                "如症状明显加重或出现紧急情况，请及时就医。"
            ],
            citations,
        )

    def _summary(self, question: str, report: Dict[str, Any]) -> Dict[str, Any]:
        department = _text(report.get("recommended_department"))
        basis = _string_list(report.get("basis"))
        overview = f"推荐科室：{department}"
        if basis:
            overview += "；判断依据：" + "；".join(basis)
        citations = [_citation("当前导诊报告 · 摘要", overview)]
        answer = [f"关于“{question}”，当前报告能确认的是：建议挂【{department}】[1]。"]
        if basis:
            answer.append("报告依据为：" + "；".join(basis) + "。")
        answer.append("如果问题超出报告和知识库，我不会自行补充医学结论；你也可以继续问推荐依据、挂号注意事项或院内导航。")
        return self._result(answer, citations)

    def _department_docs(self, department: str) -> List[dict]:
        """优先取明确包含推荐科室的知识条目，避免无关症状资料串答。"""
        return [doc for doc in self._docs if department and department in _text(doc.get("text"))]

    @staticmethod
    def _result(answer_parts: List[str], citations: List[Dict[str, str]]) -> Dict[str, Any]:
        return {
            "answer": "\n".join(part for part in answer_parts if part),
            "citations": citations,
            "disclaimer": _DISCLAIMER,
        }


def answer_report_question(question: str, report: Dict[str, Any], llm=None) -> Dict[str, Any]:
    """供 API 调用的无状态入口。"""
    return ReportQA(llm=llm).ask(question, report)
