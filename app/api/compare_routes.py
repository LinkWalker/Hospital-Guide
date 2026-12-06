"""医院对比接口：GET / POST `/api/v1/hospitals/compare`。

对比逻辑、请求/响应模型、放号时间数据都在 `app/modules/hospital_compare.py`；
本文件只做 HTTP 适配，保证接口路径与分工表一致。
"""
from typing import List, Optional

from fastapi import APIRouter, HTTPException, Query

from ..modules.hospital_compare import (
    CompareError,
    HospitalCompareRequest,
    HospitalCompareResponse,
    HospitalNotFoundError,
    compare_hospitals,
    fetch_hospital_rows,
)

router = APIRouter()


def _run_compare(
    names: List[str],
    latitude: Optional[float],
    longitude: Optional[float],
    origin_label: str,
    preference: str,
) -> HospitalCompareResponse:
    """GET / POST 共用：读本地医院表 → 对比 → 统一错误码。"""
    try:
        data = compare_hospitals(
            fetch_hospital_rows(),
            names,
            latitude=latitude,
            longitude=longitude,
            origin_label=origin_label,
            preference=preference,
        )
    except HospitalNotFoundError as exc:
        # 404：医院名不在 hospitals 表里，提示可用医院
        raise HTTPException(status_code=404, detail=exc.detail) from exc
    except CompareError as exc:
        # 422：数量不合法 / 重名 / 匹配到多家 / 排序偏好不支持
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return HospitalCompareResponse(**data)


@router.get(
    "/api/v1/hospitals/compare",
    response_model=HospitalCompareResponse,
    summary="医院对比（2-3 家，查询参数）",
)
def compare_hospitals_get(
    names: List[str] = Query(
        ...,
        description="医院名，重复传 2-3 个，如 ?names=福建省立医院&names=福建医科大学附属协和医院",
    ),
    lat: Optional[float] = Query(None, ge=-90, le=90, description="定位纬度，可选；与 lng 同时提供"),
    lng: Optional[float] = Query(None, ge=-180, le=180, description="定位经度，可选"),
    origin_label: str = Query("", max_length=60, description="定位点名称，仅用于展示"),
    preference: str = Query(
        "general",
        max_length=20,
        description="排序偏好：general/distance/level/registration/navigation（也接受中文）",
    ),
):
    return _run_compare(names, lat, lng, origin_label, preference)


@router.post(
    "/api/v1/hospitals/compare",
    response_model=HospitalCompareResponse,
    summary="医院对比（2-3 家，JSON 请求体）",
)
def compare_hospitals_post(req: HospitalCompareRequest):
    return _run_compare(
        req.hospital_names,
        req.latitude,
        req.longitude,
        req.origin_label,
        req.preference,
    )
