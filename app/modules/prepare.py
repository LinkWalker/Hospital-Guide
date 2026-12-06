"""按科室、初复诊和就诊人群生成门诊准备清单。"""
from ..schemas.models import PrepareItem, PrepareRequest, PrepareResponse
from .dept_matcher import load_alias_config


# 有相关资料时携带，方便医生了解以往检查和症状变化。
DEPARTMENT_RECORDS = {
    "消化内科": "如做过胃肠镜、腹部影像或病理检查，带上已有报告。",
    "心血管内科": "如有血压、心率记录，或既往心电图、心脏超声报告，可一并带上。",
    "呼吸内科": "如有胸部影像和肺功能报告，可一并带上。",
    "内分泌科": "如有居家血糖记录、血糖或甲状腺相关检查报告，可一并带上。",
    "骨科": "如做过 X 光、CT 或磁共振，带上已有报告及影像或电子阅片入口。",
    "神经内科": "如有既往头部影像和报告，可一并带上。",
    "眼科": "如有既往验光或眼底检查报告，可一并带上。",
    "皮肤科": "如皮肤表现时轻时重，可带上以往清晰照片和已经用过的药品名称。",
    "耳鼻喉科": "如有听力检查或耳鼻咽喉内镜报告，可一并带上。",
}

DEPARTMENT_FASTING = {
    "消化内科": "如已预约胃肠镜或腹部超声，向预约科室确认是否需要空腹、能否饮水及常用药如何安排。",
    "内分泌科": "如已预约空腹血糖等检验，提前确认饮食、饮水和常用药的具体安排。",
}

DEPARTMENT_QUESTIONS = {
    "消化内科": "这次有哪些检查需要提前预约？分别要做什么准备？",
    "心血管内科": "接下来需要记录血压或心率吗？哪些变化需要及时联系医生？",
    "呼吸内科": "如需做肺功能检查，检查当天如何安排平时使用的吸入药？",
    "内分泌科": "在家需要记录哪些指标？下次就诊带哪些记录？",
    "骨科": "日常活动有哪些需要调整的地方？什么时候可以恢复？",
    "神经内科": "如果症状再出现，需要记录哪些情况？何时应尽快就医？",
    "眼科": "如果需要散瞳检查，当天返程有哪些注意事项？",
    "皮肤科": "如果症状反复，需要记录哪些变化或接触物？",
    "耳鼻喉科": "如果需要进一步检查，怎么预约？需要提前做什么准备？",
}

DISCLAIMER = (
    "本清单仅供就诊准备参考。证件、检查、用药和陪诊要求以接诊医院及医生通知为准。"
    "急重症请立即就医，切勿因准备清单耽误。"
)


def build_checklist(request: PrepareRequest) -> PrepareResponse:
    department = load_alias_config()["aliases"].get(request.department, request.department)
    followup = request.visit_type == "followup"
    elderly = request.patient_type == "elderly"

    records = [
        "带上上次就诊记录、复查单及近期报告，记下症状变化、当前用药和用药后的反应。"
        if followup
        else "如有既往病历、检查报告或影像，可一并带上，并整理症状时间线、当前用药和已知过敏史。"
    ]
    if department in DEPARTMENT_RECORDS:
        records.append(DEPARTMENT_RECORDS[department])

    fasting = ["如已预约检查，请按检查项目向医院确认是否需要空腹。请勿自行禁食、禁水或调整用药。"]
    if department in DEPARTMENT_FASTING:
        fasting.append(DEPARTMENT_FASTING[department])

    companion = [
        "如行动、听力或沟通有困难，可请熟悉情况的亲友陪同，协助取号并记录医生交代的事项。"
        if elderly
        else "可按个人需要安排陪同。已预约特殊检查或操作时，请向医院确认是否需要陪同和接送。"
    ]

    questions = [
        "与上次相比有哪些变化？下一步如何随访？" if followup else "这次需要评估哪些问题？后续怎么安排？",
        "什么情况下需要提前就医？",
    ]
    if department in DEPARTMENT_QUESTIONS:
        questions.append(DEPARTMENT_QUESTIONS[department])
    if elderly:
        questions.append("我目前在用的药和保健品，有哪些需要让医生一起核对？")

    return PrepareResponse(
        department=department,
        visit_type=request.visit_type,
        patient_type=request.patient_type,
        items=[
            PrepareItem(category="identification", title="证件", details=[
                "带就诊人本人有效身份证件及预约信息。",
                "如已办过就诊卡或电子就诊码，可一并备好。"
                if followup
                else "首次在这家医院就诊，可提前查看实名建档和取号方式。",
            ]),
            PrepareItem(category="insurance", title="医保凭证", details=[
                "使用医保时，备好本人医保电子凭证或社保卡，可提前确认结算方式。",
            ]),
            PrepareItem(category="records", title="既往检查及病历", details=records),
            PrepareItem(category="fasting", title="空腹要求", details=fasting),
            PrepareItem(category="companion", title="陪护安排", details=companion),
            PrepareItem(category="questions", title="可以问医生的问题", details=questions),
        ],
        disclaimer=DISCLAIMER,
    )
