"""就医任务清单接口：/api/v1/visit-plan（马天鸿任务）。

四步流程：报告 → 选医院 → 挂号 → 导航；
勾选状态、选中医院、备注均落 SQLite，刷新页面 / 重启服务后可恢复。

接口一览：
    POST   /api/v1/visit-plan          创建清单（可由导诊报告一键加入）
    GET    /api/v1/visit-plan          清单列表（?limit=&offset=&status=）
    GET    /api/v1/visit-plan/{id}     清单详情（含报告/医院快照）
    PATCH  /api/v1/visit-plan/{id}     局部更新（勾选 / 医院 / 备注 / 状态）
    DELETE /api/v1/visit-plan/{id}     删除单条
    DELETE /api/v1/visit-plan          清空全部
"""
from typing import Optional

from fastapi import APIRouter, HTTPException, Query, Response

from ..db.visit_plan_store import get_visit_plan_store
from ..schemas.models import (
    VisitPlanCreate,
    VisitPlanDetail,
    VisitPlanListResponse,
    VisitPlanUpdate,
)

router = APIRouter(prefix="/api/v1/visit-plan", tags=["就医任务清单"])


@router.post(
    "",
    response_model=VisitPlanDetail,
    status_code=201,
    summary="创建就医任务清单（报告→选医院→挂号→导航）",
)
def create_visit_plan(payload: VisitPlanCreate):
    store = get_visit_plan_store()
    return store.create(
        title=payload.title,
        session_id=payload.session_id,
        department=payload.department,
        report=payload.report,
        hospital=payload.hospital.model_dump() if payload.hospital else None,
        steps=payload.steps.model_dump() if payload.steps else None,
        note=payload.note,
    )


@router.get("", response_model=VisitPlanListResponse, summary="就医任务清单列表")
def list_visit_plans(
    limit: int = Query(20, ge=1, le=100, description="每页条数"),
    offset: int = Query(0, ge=0, description="偏移量"),
    status: Optional[str] = Query(None, max_length=20, description="按状态过滤：active/done"),
):
    store = get_visit_plan_store()
    items = store.list(limit=limit, offset=offset, status=status)
    return VisitPlanListResponse(items=items, total=store.count(status=status))


@router.get("/{plan_id}", response_model=VisitPlanDetail, summary="就医任务清单详情")
def get_visit_plan(plan_id: str):
    plan = get_visit_plan_store().get(plan_id)
    if plan is None:
        raise HTTPException(status_code=404, detail="就医任务清单不存在")
    return plan


@router.patch("/{plan_id}", response_model=VisitPlanDetail, summary="更新清单（勾选步骤/回填医院/备注）")
def update_visit_plan(plan_id: str, payload: VisitPlanUpdate):
    store = get_visit_plan_store()
    data = payload.model_dump(exclude_unset=True)
    # 嵌套 Pydantic 模型转成普通 dict 再交给 store；
    # steps 已是 Dict[str, int]（部分更新），直接透传。
    if "hospital" in data and data["hospital"] is not None:
        data["hospital"] = payload.hospital.model_dump()
    plan = store.update(plan_id, **data)
    if plan is None:
        raise HTTPException(status_code=404, detail="就医任务清单不存在")
    return plan


@router.delete("/{plan_id}", status_code=204, summary="删除单条就医任务清单")
def delete_visit_plan(plan_id: str):
    if not get_visit_plan_store().delete(plan_id):
        raise HTTPException(status_code=404, detail="就医任务清单不存在")
    return Response(status_code=204)


@router.delete("", status_code=204, summary="清空全部就医任务清单")
def clear_visit_plans():
    get_visit_plan_store().clear()
    return Response(status_code=204)
