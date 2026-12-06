"""Pydantic 数据模型：前后端契约 + 模块间传递的结构化数据。"""
from typing import List, Optional, Dict, Any, Annotated, Literal
from pydantic import StringConstraints
from pydantic import BaseModel, Field, field_validator


# ---------------------------------------------------------------
# 会话状态
# ---------------------------------------------------------------
class SymptomInfo(BaseModel):
    """信息抽取模块的输出：从口语中提取的结构化症状信息。"""
    part: Optional[str] = None            # 部位：胸部 / 腹部 / 头部 / 咽喉 / 关节 / 皮肤 ...
    nature: Optional[str] = None          # 性质：闷 / 痛 / 胀 / 烧灼 / 痒 / 麻 / 头晕 ...
    duration: Optional[str] = None        # 时长：几小时 / 几天 / 一周 / 一个月 ...
    accompanying: List[str] = Field(default_factory=list)  # 伴随症状
    population: Optional[str] = None      # 人群特征：成人 / 老人 / 儿童 / 孕妇 ...


class SessionState(BaseModel):
    """一次对话会话的持久化状态。"""
    session_id: str
    collected: SymptomInfo = Field(default_factory=SymptomInfo)  # 已收集字段
    turn_count: int = 0                    # 已发生的追问轮数
    interrupted: bool = False              # 是否命中急症拦截
    last_question: Optional[str] = None    # 上一轮追问的问题
    asked: List[str] = Field(default_factory=list)  # 已经问过的问题（去重用）
    history: List[Dict] = Field(default_factory=list)  # 对话历史
    status: str = "collecting"             # collecting | interrupted | ready


# ---------------------------------------------------------------
# 对话请求 / 响应
# ---------------------------------------------------------------
class ChatRequest(BaseModel):
    session_id: str = Field(description="会话 ID，前端生成或首次返回")
    message: str = Field(min_length=1, max_length=4000, description="用户输入，最多4000字符")

    @field_validator("session_id", "message")
    @classmethod
    def reject_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("不能为空或仅含空白")
        return value


class TraceStep(BaseModel):
    """Agent 执行轨迹中的一步。

    让前端/答辩能看清 Agent 到底做了什么：调了哪个工具、传了什么、花了多久、得到什么。
    """
    step: int = Field(description="步骤序号，从 1 开始")
    name: str = Field(description="这一步在做什么（中文名，便于展示）")
    tool: str = Field(description="实际调用的模块/函数，如 nlu.extract")
    status: str = Field(default="ok", description="ok | skipped | error")
    duration_ms: float = Field(default=0.0, description="本步耗时（毫秒）")
    params: Optional[Dict] = None          # 入参（已裁剪长文本）
    result: Optional[Dict] = None          # 出参摘要（已裁剪）
    note: str = ""                         # 补充说明（例如降级提示）


class ChatResponse(BaseModel):
    session_id: str
    type: str = Field(description="question | result | urgent")
    message: str = Field(description="返回给用户的主文案")
    data: Optional[Dict] = None            # 结构化数据（result 时填充科室等）
    trace: List[TraceStep] = Field(default_factory=list, description="Agent 执行轨迹")
    total_ms: float = Field(default=0.0, description="端到端总耗时（毫秒）")


class HealthResponse(BaseModel):
    status: str = "ok"
    app: str
    llm_provider: str
    llm_model: str = ""
    llm_ready: bool = False
    session_store: str
    retriever: str
    history_enabled: bool = True


class SessionResponse(BaseModel):
    session_id: str
    status: str
    collected: SymptomInfo
    turn_count: int
    interrupted: bool
    history: List[Dict]


# ---------------------------------------------------------------
# 历史记录
# ---------------------------------------------------------------
class HistoryItem(BaseModel):
    """历史列表中的一条会话摘要。"""
    id: str
    title: str
    status: str = "collecting"          # collecting | ready | interrupted
    department: Optional[str] = None
    urgent_level: Optional[str] = None
    message_count: int = 0
    created_at: str
    updated_at: str


class HistoryListResponse(BaseModel):
    items: List[HistoryItem]
    total: int


class HistoryDetail(HistoryItem):
    """历史详情：前端回看用，不暴露内部 SessionState。"""
    messages: List[Dict] = Field(default_factory=list)
    result: Optional[Dict] = None


class HistoryRestoreResponse(BaseModel):
    """恢复历史会话后返回的会话信息。"""
    session_id: str
    status: str
    messages: List[Dict] = Field(default_factory=list)


# ---------------------------------------------------------------
# 医院推荐
# ---------------------------------------------------------------
class HospitalItem(BaseModel):
    name: str
    level: str = ""
    address: str = ""
    latitude: float
    longitude: float
    distance_km: Optional[float] = None
    registration_channel: str = ""
    registration_url: str = ""
    map_url: str = ""
    source: str = "local"


class HospitalListResponse(BaseModel):
    items: List[HospitalItem]
    total: int


class NearbyHospitalsResponse(BaseModel):
    origin: Dict[str, float]
    items: List[HospitalItem]
    source: str = "local"
    message: str = ""


class LocationResolveResponse(BaseModel):
    """用户输入具体地点后解析出的坐标。"""
    label: str
    address: str = ""
    latitude: float
    longitude: float
    source: str = "amap"


class LocationCandidate(BaseModel):
    """高德地点候选，供用户确认院区/同名地点。"""
    label: str
    address: str = ""
    latitude: float
    longitude: float
    source: str = "amap"


class LocationCandidatesResponse(BaseModel):
    items: List[LocationCandidate]
    total: int
    normalized_query: str = ""
    llm_used: bool = False


class CrisisChatRequest(BaseModel):
    session_id: str = Field(min_length=1, max_length=80)
    message: str = Field(min_length=1, max_length=2000)
    history: List[Dict[str, Any]] = Field(default_factory=list)


class CrisisChatResponse(BaseModel):
    session_id: str
    reply: str
    show_resources: bool = True
    safety: bool = False
    disclaimer: str = ""


class SavedLocationRequest(BaseModel):
    """保存上次使用的医院推荐位置。"""
    label: str = Field(min_length=1, max_length=80)
    address: str = Field(default="", max_length=200)
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)


class SavedLocationResponse(SavedLocationRequest):
    updated_at: str = ""


# ---------------------------------------------------------------
# 结构化生成结果（LLM 输出，受 Schema 约束）
# ---------------------------------------------------------------
class TriageResult(BaseModel):
    """最终导诊结果。科室名必须来自规则库枚举，防 LLM 编造。"""
    recommended_department: str = Field(description="主推科室")
    alternative_departments: List[str] = Field(default_factory=list)
    basis: List[str] = Field(default_factory=list)          # 判断依据
    booking_guide: str = ""                                 # 挂号指引
    navigation: str = ""                                    # 院内导航
    dialogue_script: str = ""                               # 沟通话术
    reminders: List[str] = Field(default_factory=list)      # 就医提醒
    disclaimer: str = "仅供参考，不替代医生诊断"

    # 生成来源元数据：让前端/答辩能说清楚“这次是真实模型还是降级”
    llm_provider: str = "mock"                              # mock | openai
    llm_model: str = ""                                     # 实际模型名
    degraded: bool = False                                  # 真实模型失败后是否降级
    fallback_reason: str = ""                               # 降级原因（脱敏后的异常类型/短信息）


# ---------------------------------------------------------------
# 检索结果
# ---------------------------------------------------------------
class RetrievedDoc(BaseModel):
    """知识检索返回的一条证据。"""
    text: str
    source: str = ""
    score: float = 0.0


# ---------------------------------------------------------------
# 新增：就诊准备清单（Prepare）
# ---------------------------------------------------------------
class PrepareRequest(BaseModel):
    department: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)] = Field(
        description="报告推荐科室，如消化内科"
    )
    visit_type: Literal["initial", "followup"] = Field(description="初诊或复诊")
    patient_type: Literal["general", "elderly"] = Field(description="普通或老年就诊人")

class PrepareItem(BaseModel):
    category: Literal["identification", "insurance", "records", "fasting", "companion", "questions"]
    title: str
    details: list[str]

class PrepareResponse(PrepareRequest):
    items: list[PrepareItem]
    disclaimer: str


# ---------------------------------------------------------------
# 新增：就医任务清单（VisitPlan）
# ---------------------------------------------------------------
class VisitPlanHospital(BaseModel):
    """清单中选中医院的快照（与 /hospitals/nearby 返回项兼容）。"""
    name: str = Field(min_length=1, max_length=120)
    level: str = ""
    address: str = ""
    latitude: Optional[float] = Field(default=None, ge=-90, le=90)
    longitude: Optional[float] = Field(default=None, ge=-180, le=180)
    distance_km: Optional[float] = None
    registration_channel: str = ""
    registration_url: str = ""
    map_url: str = ""
    source: str = "local"

class VisitPlanSteps(BaseModel):
    """四步勾选状态：报告 / 选医院 / 挂号 / 导航。"""
    step_report: int = 0
    step_hospital: int = 0
    step_registration: int = 0
    step_navigation: int = 0

class VisitPlanCreate(BaseModel):
    """从导诊报告创建一条就医任务清单。"""
    title: str = Field(default="就医任务清单", max_length=80)
    session_id: Optional[str] = Field(default=None, max_length=64)
    department: Optional[str] = Field(default=None, max_length=80)
    report: Optional[Dict] = None                       # 导诊报告 data 快照
    hospital: Optional[VisitPlanHospital] = None        # 可选：创建时已选医院
    steps: Optional[VisitPlanSteps] = None
    note: str = Field(default="", max_length=2000)

class VisitPlanUpdate(BaseModel):
    """局部更新：勾选步骤、回填医院、修改备注/状态等；未传字段不变。"""
    title: Optional[str] = Field(default=None, max_length=80)
    session_id: Optional[str] = Field(default=None, max_length=64)
    department: Optional[str] = Field(default=None, max_length=80)
    note: Optional[str] = Field(default=None, max_length=2000)
    status: Optional[str] = Field(default=None, max_length=20)
    report: Optional[Dict] = None
    hospital: Optional[VisitPlanHospital] = None
    # 局部更新：只允许包含需要修改的步骤键（如 {"step_hospital": 1}），
    # 用 Dict 而非 VisitPlanSteps，避免未传键被默认值 0 覆盖。
    steps: Optional[Dict[str, int]] = None

class VisitPlanItem(BaseModel):
    """清单列表摘要（不含报告大对象）。"""
    id: str
    title: str
    session_id: Optional[str] = None
    department: Optional[str] = None
    hospital_name: Optional[str] = None
    steps: Dict[str, int] = Field(default_factory=dict)
    progress: int = 0
    completed: bool = False
    note: str = ""
    status: str = "active"
    created_at: str
    updated_at: str

class VisitPlanDetail(VisitPlanItem):
    """清单详情：携带报告快照与医院快照。"""
    report: Optional[Dict] = None
    hospital: Optional[VisitPlanHospital] = None

class VisitPlanListResponse(BaseModel):
    items: List[VisitPlanItem]
    total: int


# ---------------------------------------------------------------
# 新增：报告后追问（Report QA）
# ---------------------------------------------------------------
class ReportAskRequest(BaseModel):
    session_id: str = Field(min_length=1, max_length=100, description="生成报告的会话 ID")
    question: str = Field(min_length=1, max_length=500, description="针对当前报告的问题")
    report: Optional[Dict] = Field(
        default=None,
        description="当前报告；不传时按 session_id 从历史记录读取",
    )

    @field_validator("session_id", "question")
    @classmethod
    def reject_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("不能为空或仅含空白")
        return value.strip()

class ReportCitation(BaseModel):
    source: str = Field(description="报告字段或知识库资料名称")
    text: str = Field(description="支持回答的原文/依据")

class ReportAskResponse(BaseModel):
    session_id: str
    question: str
    answer: str
    citations: List[ReportCitation] = Field(default_factory=list)
    disclaimer: str
