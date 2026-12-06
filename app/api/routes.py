"""API 路由：chat / chat 流式 / session / health / history。"""
import json
import logging

from fastapi import APIRouter, HTTPException, Query, Response
from fastapi.responses import StreamingResponse

from ..schemas.models import (
    ChatRequest,
    ChatResponse,
    CrisisChatRequest,
    CrisisChatResponse,
    HealthResponse,
    HistoryDetail,
    HistoryListResponse,
    HistoryRestoreResponse,
    LocationResolveResponse,
    LocationCandidate,
    LocationCandidatesResponse,
    NearbyHospitalsResponse,
    PrepareRequest,
    PrepareResponse,
    ReportAskRequest,
    ReportAskResponse,
    SavedLocationRequest,
    SavedLocationResponse,
    SessionResponse,
    SessionState,
)
from ..core.config import get_settings
from ..db.database import query_all
from ..db.saved_location_store import (
    clear_saved_location,
    get_saved_location,
    save_saved_location,
)
from ..modules.geo import amap_input_tip, amap_input_tips, amap_nearby, nearby_from_rows
from ..modules.location_llm import normalize_location_query
from ..modules.crisis import CRISIS_RESOURCES, CRISIS_DISCLAIMER, CrisisResponder
from ..modules.prepare import build_checklist
from ..modules.report_qa import answer_report_question
from .deps import get_history_store, get_orchestrator

router = APIRouter()
logger = logging.getLogger(__name__)


def _location_error_detail(exc: Exception) -> str:
    text = str(exc).upper()
    if "CUQPS" in text or "QPS" in text or "LIMIT" in text:
        return "地图服务暂时繁忙，请稍后重试"
    return "没有找到匹配的地点，请换一个更具体的地址"


def _sse(event: str, payload) -> str:
    """按 SSE 规范拼一条事件：event 名 + 单行 JSON 数据 + 空行结束。"""
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


@router.post("/api/v1/chat", response_model=ChatResponse, summary="导诊对话（含执行轨迹）")
def chat(req: ChatRequest):
    orch = get_orchestrator()
    return orch.chat(req.session_id, req.message)


@router.post("/api/v1/crisis/chat", response_model=CrisisChatResponse, summary="自伤风险下的陪伴对话")
def crisis_chat(req: CrisisChatRequest):
    """只做陪伴和求助引导，不走分诊、不生成报告。"""
    responder = CrisisResponder(get_orchestrator().llm)
    result = responder.respond(req.message, req.history)
    return CrisisChatResponse(
        session_id=req.session_id,
        reply=result["reply"],
        show_resources=result["show_resources"],
        safety=result["safety"],
        disclaimer=CRISIS_DISCLAIMER,
    )


@router.post("/api/v1/chat/stream", summary="导诊对话（SSE 流式，逐步推送执行轨迹）")
def chat_stream(req: ChatRequest):
    """流式接口：推送执行轨迹 step 事件，最后推 final 与 done。"""
    orch = get_orchestrator()

    def event_gen():
        yield ": connected\n\n"
        try:
            for event, payload in orch.stream_chat(req.session_id, req.message):
                if event == "final":
                    yield _sse("final", payload.model_dump())
                else:
                    yield _sse(event, payload)
            yield _sse("done", {"total_ms": None})
        except Exception as exc:  # noqa: BLE001 - SSE 已建立连接，不能直接抛 500
            import logging

            logging.getLogger(__name__).exception("流式导诊失败：%s", req.session_id)
            yield _sse(
                "error",
                {
                    "message": "服务处理异常，请稍后重试；如为急症请立即拨打 120。",
                    "error": type(exc).__name__,
                },
            )

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/api/v1/report/ask", response_model=ReportAskResponse, summary="报告后追问")
def ask_report(req: ReportAskRequest):
    """解释当前报告；请求未携带报告时，从同会话的历史快照中读取。"""
    report = req.report
    if report is None:
        store = get_history_store()
        detail = store.get(req.session_id) if store else None
        report = detail.get("result") if detail else None
    if not isinstance(report, dict) or not report.get("recommended_department"):
        raise HTTPException(status_code=404, detail="未找到当前报告，请先生成导诊报告")
    result = answer_report_question(req.question, report, llm=get_orchestrator().llm)
    return ReportAskResponse(
        session_id=req.session_id,
        question=req.question,
        **result,
    )


@router.post("/api/v1/report/prepare", response_model=PrepareResponse, summary="生成就诊准备清单")
def prepare_report(req: PrepareRequest):
    return build_checklist(req)


@router.get("/api/v1/session/{session_id}", response_model=SessionResponse, summary="查询会话状态")
def get_session(session_id: str):
    orch = get_orchestrator()
    state = orch.store.load(session_id)
    if state is None:
        raise HTTPException(status_code=404, detail="会话不存在")
    return SessionResponse(
        session_id=state.session_id,
        status=state.status,
        collected=state.collected,
        turn_count=state.turn_count,
        interrupted=state.interrupted,
        history=state.history,
    )


# ---------------------------------------------------------------
# 会话历史
# ---------------------------------------------------------------
@router.get("/api/v1/history", response_model=HistoryListResponse, summary="历史记录列表")
def list_history(
    limit: int = Query(20, ge=1, le=100, description="每页条数"),
    offset: int = Query(0, ge=0, description="偏移量"),
):
    store = get_history_store()
    if store is None:
        return HistoryListResponse(items=[], total=0)
    return HistoryListResponse(items=store.list(limit=limit, offset=offset), total=store.count())


@router.get("/api/v1/history/{history_id}", response_model=HistoryDetail, summary="历史记录详情")
def get_history(history_id: str):
    store = get_history_store()
    detail = store.get(history_id) if store else None
    if not detail:
        raise HTTPException(status_code=404, detail="历史记录不存在")
    # response_model 会过滤掉内部的 state 字段，只返回展示所需数据
    return HistoryDetail(**detail)


@router.post(
    "/api/v1/history/{history_id}/restore",
    response_model=HistoryRestoreResponse,
    summary="恢复历史会话（继续对话）",
)
def restore_history(history_id: str):
    store = get_history_store()
    detail = store.get(history_id) if store else None
    if not detail:
        raise HTTPException(status_code=404, detail="历史记录不存在")
    state_data = detail.get("state")
    if not state_data:
        raise HTTPException(status_code=409, detail="该历史记录缺少会话状态，无法继续对话")
    try:
        state = SessionState.model_validate(state_data)
    except Exception:
        raise HTTPException(status_code=409, detail="会话状态损坏，无法继续对话")
    orch = get_orchestrator()
    orch.store.save(state)
    return HistoryRestoreResponse(
        session_id=state.session_id,
        status=state.status,
        messages=detail.get("messages") or [],
    )


@router.delete("/api/v1/history/{history_id}", status_code=204, summary="删除单条历史")
def delete_history(history_id: str):
    store = get_history_store()
    if store is None or not store.delete(history_id):
        raise HTTPException(status_code=404, detail="历史记录不存在")
    return Response(status_code=204)


@router.delete("/api/v1/history", status_code=204, summary="清空全部历史")
def clear_history():
    store = get_history_store()
    if store:
        store.clear()
    return Response(status_code=204)


@router.get(
    "/api/v1/hospitals/geocode",
    response_model=LocationResolveResponse,
    summary="解析用户输入的地点",
)
def geocode_location(address: str = Query(..., min_length=1, max_length=100, description="具体地点，如：旗山校区")):
    address = address.strip()
    if not address:
        raise HTTPException(status_code=422, detail="地点不能为空")
    settings = get_settings()
    if not settings.amap_api_key:
        raise HTTPException(status_code=503, detail="未配置 AMAP_API_KEY，无法解析地点；请手动选择区域")
    try:
        result = amap_input_tip(address, settings.amap_api_key)
    except Exception as exc:
        logger.warning("高德地点解析失败：%s", exc)
        raise HTTPException(status_code=404, detail=_location_error_detail(exc))
    return LocationResolveResponse(**result)


@router.get(
    "/api/v1/hospitals/geocode/candidates",
    response_model=LocationCandidatesResponse,
    summary="解析用户输入的地点（返回多个候选，供确认）",
)
def geocode_location_candidates(
    address: str = Query(..., min_length=1, max_length=100, description="具体地点，如：协和医院"),
    limit: int = Query(5, ge=1, le=10, description="最多返回几个候选"),
):
    address = address.strip()
    if not address:
        raise HTTPException(status_code=422, detail="地点不能为空")
    settings = get_settings()
    if not settings.amap_api_key:
        raise HTTPException(status_code=503, detail="未配置 AMAP_API_KEY，无法解析地点；请手动选择区域")
    try:
        items = amap_input_tips(address, settings.amap_api_key, limit=limit)
    except Exception as exc:
        logger.warning("高德地点候选解析失败：%s", exc)
        raise HTTPException(status_code=404, detail=_location_error_detail(exc))
    return LocationCandidatesResponse(
        items=[LocationCandidate(**item) for item in items],
        total=len(items),
    )


@router.get(
    "/api/v1/hospitals/geocode/smart",
    response_model=LocationCandidatesResponse,
    summary="用模型规范化搜索词后解析地点候选",
)
def geocode_location_smart(
    address: str = Query(..., min_length=1, max_length=100, description="用户输入的地点或口语描述"),
    limit: int = Query(5, ge=1, le=10, description="最多返回几个候选"),
):
    address = address.strip()
    if not address:
        raise HTTPException(status_code=422, detail="地点不能为空")
    settings = get_settings()
    if not settings.amap_api_key:
        raise HTTPException(status_code=503, detail="未配置 AMAP_API_KEY，无法解析地点；请手动选择区域")

    normalized, llm_used = normalize_location_query(address, get_orchestrator().llm)
    items = []
    try:
        items = amap_input_tips(normalized, settings.amap_api_key, limit=limit)
    except Exception as first_exc:
        if normalized != address:
            try:
                items = amap_input_tips(address, settings.amap_api_key, limit=limit)
                normalized, llm_used = address, False
            except Exception as exc:
                logger.warning("高德智能地点候选解析失败：%s / %s", first_exc, exc)
                raise HTTPException(status_code=404, detail=_location_error_detail(exc))
        else:
            logger.warning("高德智能地点候选解析失败：%s", first_exc)
            raise HTTPException(status_code=404, detail=_location_error_detail(first_exc))
    return LocationCandidatesResponse(
        items=[LocationCandidate(**item) for item in items],
        total=len(items),
        normalized_query=normalized,
        llm_used=llm_used,
    )


@router.get(
    "/api/v1/preferences/location",
    response_model=SavedLocationResponse,
    summary="读取上次保存的医院推荐位置",
)
def read_saved_location():
    data = get_saved_location()
    if not data:
        return Response(status_code=204)
    return SavedLocationResponse(**data)


@router.put(
    "/api/v1/preferences/location",
    response_model=SavedLocationResponse,
    summary="保存医院推荐位置",
)
def put_saved_location(payload: SavedLocationRequest):
    return SavedLocationResponse(**save_saved_location(
        label=payload.label,
        address=payload.address,
        latitude=payload.latitude,
        longitude=payload.longitude,
    ))


@router.delete(
    "/api/v1/preferences/location",
    status_code=204,
    summary="删除保存的医院推荐位置",
)
def delete_saved_location():
    clear_saved_location()
    return Response(status_code=204)


@router.get(
    "/api/v1/hospitals/nearby",
    response_model=NearbyHospitalsResponse,
    summary="附近医院推荐",
)
def nearby_hospitals(
    lat: float = Query(..., ge=-90, le=90, description="纬度（WGS-84/GCJ-02 近似均可）"),
    lng: float = Query(..., ge=-180, le=180, description="经度"),
    limit: int = Query(6, ge=1, le=20, description="返回条数"),
):
    settings = get_settings()
    if settings.amap_api_key:
        try:
            items = amap_nearby(lat, lng, settings.amap_api_key, limit=limit)
            if items:
                return NearbyHospitalsResponse(
                    origin={"lat": lat, "lng": lng},
                    items=items,
                    source="amap",
                    message="来自高德地图周边检索，距离按地图返回结果排序。",
                )
        except Exception:
            # 高德 Key 未开通/限流/网络异常：回退本地医院表，保证功能可用
            pass

    try:
        rows = query_all(
            "SELECT name, level, address, latitude, longitude,"
            " registration_channel, registration_url FROM hospitals"
        )
    except Exception:
        rows = []
    items = nearby_from_rows(rows, lat, lng, limit=limit)
    message = "" if items else "暂无可用的医院坐标数据，请检查 hospitals 表或配置高德 Key。"
    return NearbyHospitalsResponse(
        origin={"lat": lat, "lng": lng},
        items=items,
        source="local",
        message=message,
    )


@router.get("/api/v1/health", response_model=HealthResponse, summary="健康检查")
def health():
    settings = get_settings()
    llm_ready = bool(
        settings.llm_provider != "mock"
        and settings.llm_base_url
        and settings.llm_api_key
        and settings.llm_model
    )
    return HealthResponse(
        status="ok",
        app=settings.app_name,
        llm_provider=settings.llm_provider,
        llm_model=settings.llm_model,
        llm_ready=llm_ready,
        session_store=settings.session_store,
        retriever=settings.retriever,
        history_enabled=bool(settings.history_enabled),
    )
