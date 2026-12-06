"""医院对比：2-3 家医院横向比较 + “更适合谁”的可解释说明。

定位
----
医院推荐解决“附近有哪些医院”，医院对比解决“这几家里我该去哪家”。
本模块只做**信息对比**，不做医疗决策：把距离、级别、挂号渠道、放号时间、
导航可用性放在一起比较，并给出“什么人适合去哪家”的规则化解释。

设计原则
--------
1. **确定性、可解释**：纯规则 + 加权评分，不调用大模型；权重集中在 `_WEIGHTS`，
   答辩时可以逐项说明“为什么这家排第一”。
2. **不编造数据**：医院名、级别、渠道、坐标读 `hospitals` 表；放号时间按
   医院官网/公众号/114 公开信息维护在本模块 `_RELEASE_PROFILES`，未收录的
   明确标为“未公开确认”，并统一提示“以医院当日公告为准”。
3. **安全兜底**：急危重症不应依赖对比结果，提示直接拨打 120 / 就近急诊。
4. **输入宽容、匹配严格**：支持“协和”“旗山”“省立”等口语别名；匹配到多家时
   明确报错并列出候选，避免把 A 医院和 B 医院的号源张冠李戴。

典型调用
--------
```python
rows = fetch_hospital_rows()
data = compare_hospitals(
    rows, ["福建省立医院", "福建医科大学附属协和医院"],
    latitude=26.0574, longitude=119.1965, origin_label="福州大学旗山校区",
)
```
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Dict, List, Optional, Sequence

from pydantic import AliasChoices, BaseModel, Field, field_validator, model_validator

from ..db.database import query_all
from .geo import amap_marker_url, haversine_km


# ---------------------------------------------------------------
# 请求 / 响应模型（医院对比自己的契约，避免改动公共 schemas/models.py）
# ---------------------------------------------------------------
class CompareOrigin(BaseModel):
    """对比用的参考定位点（用户位置 / 学校 / 家）。"""
    label: str = ""
    latitude: float
    longitude: float


class HospitalNavigation(BaseModel):
    """导航可用性：地图导航需要坐标，院内导航只有部分医院支持。"""
    map_available: bool = False
    indoor_available: bool = False
    map_url: str = ""
    summary: str = ""


class CompareWinner(BaseModel):
    """单个维度的胜出者（可并列；distance 越小越好，其余越大越好）。"""
    dimension: str
    label: str = ""
    available: bool = False
    tie: bool = False
    names: List[str] = Field(default_factory=list)
    value: Optional[float] = None
    text: str = ""


class CompareWinners(BaseModel):
    distance: CompareWinner
    level: CompareWinner
    registration: CompareWinner
    release: CompareWinner
    navigation: CompareWinner


class HospitalCompareItem(BaseModel):
    """对比表格中的一列（一家医院）。"""
    name: str
    level: str = ""
    level_rank: int = 0
    address: str = ""
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    distance_km: Optional[float] = None
    distance_text: str = ""
    registration_channel: str = ""
    registration_channels: List[str] = Field(default_factory=list)
    registration_url: str = ""
    release_time: str = ""
    release_days: Optional[int] = None
    release_text: str = ""
    release_known: bool = False
    navigation: HospitalNavigation = Field(default_factory=HospitalNavigation)
    best_for: List[str] = Field(default_factory=list)
    cautions: List[str] = Field(default_factory=list)
    score: float = 0.0
    score_breakdown: Dict[str, float] = Field(default_factory=dict)
    rank: int = 0


class CompareRecommendation(BaseModel):
    """“更适合谁”的结论。"""
    preference: str = "general"
    preference_label: str = "综合推荐"
    best_name: str = ""
    best_reason: str = ""
    summary: str = ""


class HospitalCompareResponse(BaseModel):
    origin: Optional[CompareOrigin] = None
    items: List[HospitalCompareItem]
    winners: CompareWinners
    recommendation: CompareRecommendation
    missing: List[str] = Field(default_factory=list)
    tips: List[str] = Field(default_factory=list)
    disclaimer: str = ""
    data_note: str = ""
    source: str = "local"


class HospitalCompareRequest(BaseModel):
    """POST /api/v1/hospitals/compare 请求体。"""
    hospital_names: List[str] = Field(
        ...,
        min_length=2,
        max_length=3,
        validation_alias=AliasChoices("hospital_names", "names", "hospitals"),
        description="2-3 家医院名，支持“协和”“旗山”等别名",
    )
    latitude: Optional[float] = Field(None, ge=-90, le=90, description="定位纬度，可选；与 longitude 同时提供")
    longitude: Optional[float] = Field(None, ge=-180, le=180, description="定位经度，可选")
    origin_label: str = Field("", max_length=60, description="定位点名称，仅用于展示")
    preference: str = Field(
        "general",
        max_length=20,
        description="排序偏好：general/distance/level/registration/navigation（也接受中文）",
    )

    @field_validator("hospital_names")
    @classmethod
    def _strip_names(cls, value: List[str]) -> List[str]:
        cleaned = [item.strip() for item in value if isinstance(item, str) and item.strip()]
        if len(cleaned) < 2:
            raise ValueError("请至少选择 2 家医院")
        return cleaned

    @model_validator(mode="after")
    def _check_origin(self):
        if (self.latitude is None) != (self.longitude is None):
            raise ValueError("latitude 与 longitude 需要同时提供")
        return self


# 对比医院数量限制：少于 2 家没有对比意义，多于 3 家前端表格放不下
MIN_HOSPITALS = 2
MAX_HOSPITALS = 3

DISCLAIMER = (
    "医院对比信息来自医院官网 / 官方公众号 / 114 平台公开资料，号源与放号时间可能调整，"
    "请以医院当日公告为准；本工具只做信息对比与就医指引，不提供真实号源，也不替代医生诊断。"
)
DATA_NOTE = (
    "对比数据取自 hospitals 表（医院官网 / 官方公众号 / 114 平台公开信息）；"
    "放号时间在本模块 _RELEASE_PROFILES 中维护；"
    "坐标为 GCJ-02 近似值，仅用于演示直线距离。"
)
DISTANCE_NOTE = "距离为定位点到医院的直线距离（Haversine 公式），不是实际路程，也不含路况。"

# 允许的偏好：general（综合）/ distance（距离）/ level（级别）/
# registration（挂号渠道与放号）/ navigation（导航）
_PREFERENCE_LABELS = {
    "general": "综合推荐",
    "distance": "距离优先",
    "level": "级别优先",
    "registration": "挂号渠道优先",
    "navigation": "导航优先",
}
_PREFERENCE_ALIASES = {
    "": "general",
    "general": "general",
    "balanced": "general",
    "综合": "general",
    "综合推荐": "general",
    "默认": "general",
    "distance": "distance",
    "就近": "distance",
    "距离": "distance",
    "离家近": "distance",
    "距离优先": "distance",
    "level": "level",
    "级别": "level",
    "等级": "level",
    "医院级别": "level",
    "级别优先": "level",
    "registration": "registration",
    "挂号": "registration",
    "挂号渠道": "registration",
    "放号": "registration",
    "挂号优先": "registration",
    "navigation": "navigation",
    "导航": "navigation",
    "导航优先": "navigation",
}

# 各偏好下的维度权重（合计 1.0）。未提供定位时 distance 会被移除并重新归一化。
_WEIGHTS: Dict[str, Dict[str, float]] = {
    "general": {"distance": 0.35, "level": 0.25, "registration": 0.20, "release": 0.10, "navigation": 0.10},
    "distance": {"distance": 0.60, "level": 0.15, "registration": 0.10, "release": 0.05, "navigation": 0.10},
    "level": {"distance": 0.10, "level": 0.60, "registration": 0.15, "release": 0.10, "navigation": 0.05},
    "registration": {"distance": 0.10, "level": 0.10, "registration": 0.50, "release": 0.20, "navigation": 0.10},
    "navigation": {"distance": 0.10, "level": 0.10, "registration": 0.10, "release": 0.10, "navigation": 0.60},
}

_DIMENSION_LABELS = {
    "distance": "距离",
    "level": "级别",
    "registration": "挂号渠道",
    "release": "放号时间",
    "navigation": "导航",
}

# 口语别名 → 标准医院名（标准名与 hospitals.name 一致）
_ALIASES = {
    "协和": "福建医科大学附属协和医院",
    "协和医院": "福建医科大学附属协和医院",
    "福建协和": "福建医科大学附属协和医院",
    "于山院区": "福建医科大学附属协和医院",
    "协和于山": "福建医科大学附属协和医院",
    "旗山": "福建医科大学附属协和医院(旗山院区)",
    "旗山院区": "福建医科大学附属协和医院(旗山院区)",
    "协和旗山": "福建医科大学附属协和医院(旗山院区)",
    "协和(旗山院区)": "福建医科大学附属协和医院(旗山院区)",
    "附一": "福建医科大学附属第一医院",
    "附一医院": "福建医科大学附属第一医院",
    "省立": "福建省立医院",
    "省立医院": "福建省立医院",
    "东街院区": "福建省立医院",
    "省立金山": "福州大学附属省立医院(金山院区)",
    "省立(金山院区)": "福州大学附属省立医院(金山院区)",
    "金山院区": "福州大学附属省立医院(金山院区)",
    "省人民": "福建省人民医院",
    "省人民医院": "福建省人民医院",
    "市一": "福州市第一医院",
    "市一医院": "福州市第一医院",
    "省妇幼": "福建省妇幼保健院",
    "妇幼": "福建省妇幼保健院",
    "妇幼保健院": "福建省妇幼保健院",
    "三院": "福建中医药大学附属第三人民医院",
    "中医药三院": "福建中医药大学附属第三人民医院",
    "900": "中国人民解放军联勤保障部队第九〇〇医院仓山院区",
    "900医院": "中国人民解放军联勤保障部队第九〇〇医院仓山院区",
    "九00": "中国人民解放军联勤保障部队第九〇〇医院仓山院区",
    "九〇〇": "中国人民解放军联勤保障部队第九〇〇医院仓山院区",
    "九〇〇医院": "中国人民解放军联勤保障部队第九〇〇医院仓山院区",
}

# 具详细院内导航的医院（与前端「院内导航」支持范围一致，见 docs/医院推荐与地图接入.md 9.3）
_INDOOR_NAV_HOSPITALS = (
    "福建医科大学附属协和医院",
    "福建医科大学附属协和医院(旗山院区)",
    "福建省立医院",
    "福州大学附属省立医院(金山院区)",
    "福建医科大学附属第一医院",
    "福建省人民医院",
)

# 放号时间（医院官网/公众号/114 公开信息整理）：医院名 -> (放号时刻, 可提前天数, 原文说明)。
# 放在本模块内，避免为“对比”改动 hospitals 表结构；未列出的医院按“未公开确认”处理，
# 号源会调整，接口统一提示“以医院公告为准”。
_RELEASE_PROFILES = {
    "福建医科大学附属协和医院": ("15:00", 14, "每天 15:00 更新第 14 天号源（以医院公告为准）"),
    "福建医科大学附属第一医院": ("07:30", 14, "每天 07:30 开放 14 天内号源（以医院公告为准）"),
    "福建省立医院": ("15:00", 14, "每天 15:00 放第 14 天号源（以医院公告为准）"),
    "福州市第一医院": ("", None, "以医院当日公告为准"),
    "福建省人民医院": ("15:00", 14, "每天 15:00 放第 14 天号源（以医院公告为准）"),
    "福建省妇幼保健院": ("", 14, "提前 1-14 天预约（以医院公告为准）"),
    "福建医科大学附属协和医院(旗山院区)": ("15:00", 14, "每天 15:00 更新第 14 天号源（以医院公告为准）"),
    "福建中医药大学附属第三人民医院": ("", None, "以医院当日公告为准"),
    "中国人民解放军联勤保障部队第九〇〇医院仓山院区": ("", None, "以医院当日公告为准"),
    "福州大学附属省立医院(金山院区)": ("15:00", 14, "每天 15:00 放第 14 天号源（以医院公告为准）"),
}

_CHANNEL_SPLIT_RE = re.compile(r"[/、,，;；|]+")
_TIME_RE = re.compile(r"(\d{1,2}):(\d{2})")


class CompareError(Exception):
    """对比请求错误：默认 422，由路由层转换成 HTTPException。"""

    status_code = 422

    def __init__(self, detail: str, status_code: Optional[int] = None):
        super().__init__(detail)
        self.detail = detail
        if status_code is not None:
            self.status_code = status_code


class HospitalNotFoundError(CompareError):
    """医院名在 hospitals 表中找不到。"""

    status_code = 404

    def __init__(self, missing: Sequence[str], available: Sequence[str]):
        self.missing = [str(x) for x in missing]
        preview = "、".join(list(available)[:8])
        if len(available) > 8:
            preview += " 等"
        detail = f"未找到医院：{'、'.join(self.missing)}"
        if preview:
            detail += f"。当前可对比的医院有：{preview}"
        super().__init__(detail)


class AmbiguousHospitalError(CompareError):
    """口语别名同时匹配到多家医院，要求用户写得更具体。"""

    def __init__(self, query: str, candidates: Sequence[str]):
        self.query = query
        self.candidates = [str(x) for x in candidates]
        super().__init__(
            f"「{query}」匹配到多家医院，请写得更具体：{'、'.join(self.candidates)}"
        )


def _norm(text: Any) -> str:
    """名称归一化：全角转半角、去空格、转小写，便于“协和（旗山院区）”等写法比较。"""
    value = unicodedata.normalize("NFKC", str(text or "")).strip().lower()
    return re.sub(r"\s+", "", value)


_ALIAS_LOOKUP = {_norm(k): _norm(v) for k, v in _ALIASES.items()}
_INDOOR_NAV_NORMALIZED = {_norm(n) for n in _INDOOR_NAV_HOSPITALS}
_RELEASE_LOOKUP = {_norm(name): info for name, info in _RELEASE_PROFILES.items()}


# ---------------------------------------------------------------
# 数据读取与名称解析
# ---------------------------------------------------------------
def fetch_hospital_rows() -> List[Dict[str, Any]]:
    """读取全部医院（对比只用本地表，保证离线可用）。"""
    return query_all(
        "SELECT name, level, address, latitude, longitude,"
        " registration_channel, registration_url FROM hospitals"
    )


def resolve_hospital(rows: Sequence[Dict[str, Any]], query: str) -> Dict[str, Any]:
    """把用户输入/前端传的医院名解析成一行医院数据。

    顺序：标准名精确匹配 → 口语别名 → 子串匹配（唯一时）→ 报错。
    匹配到多家时报歧义错误，不猜。
    """
    q = _norm(query)
    if not q:
        raise CompareError("医院名不能为空")

    for row in rows:
        if _norm(row.get("name")) == q:
            return row

    alias_target = _ALIAS_LOOKUP.get(q)
    if alias_target:
        for row in rows:
            if _norm(row.get("name")) == alias_target:
                return row

    candidates = [
        row
        for row in rows
        if q in _norm(row.get("name")) or _norm(row.get("name")) in q
    ]
    if len(candidates) == 1:
        return candidates[0]
    if len(candidates) > 1:
        raise AmbiguousHospitalError(query, [r["name"] for r in candidates])

    if alias_target:
        candidates = [row for row in rows if alias_target in _norm(row.get("name"))]
        if len(candidates) == 1:
            return candidates[0]
        if len(candidates) > 1:
            raise AmbiguousHospitalError(query, [r["name"] for r in candidates])

    raise HospitalNotFoundError([query], [str(r.get("name") or "") for r in rows])


# ---------------------------------------------------------------
# 单维度解析
# ---------------------------------------------------------------
def level_rank(level: Optional[str]) -> int:
    """医院级别打分：三级甲等 5 > 三级乙等 4 > 二级甲等 3 > 二级乙等 2 > 其他 1，未知 0。"""
    text = _norm(level)
    if not text:
        return 0
    if "三甲" in text or "三级甲等" in text:
        return 5
    if "三乙" in text or "三级乙等" in text:
        return 4
    if "二甲" in text or "二级甲等" in text:
        return 3
    if "二乙" in text or "二级乙等" in text:
        return 2
    if "三级" in text:
        return 5
    if "二级" in text:
        return 3
    if "一级" in text:
        return 1
    return 0


def split_channels(channel: Optional[str]) -> List[str]:
    """把“114预约挂号平台/医院公众号”拆成渠道列表（去重、保序）。"""
    parts = [p.strip() for p in _CHANNEL_SPLIT_RE.split(str(channel or ""))]
    seen, result = set(), []
    for part in parts:
        if part and part not in seen:
            seen.add(part)
            result.append(part)
    return result


def release_info(row: Dict[str, Any]) -> Dict[str, Any]:
    """解析放号时间/预约窗口。

    数据来自 `_RELEASE_PROFILES`（医院官网/公众号/114 公开信息整理），
    未收录的医院返回“未公开确认”，不猜时间。
    """
    profile = _RELEASE_LOOKUP.get(_norm(row.get("name")))
    time_value, days, note = profile if profile else ("", None, "")

    if not time_value:
        match = _TIME_RE.search(note)
        if match:
            time_value = f"{int(match.group(1)):02d}:{match.group(2)}"
    if days is None:
        # 兼容只有说明文字的数据：从“第 14 天”“14 天内”里解析预约窗口
        match_days = re.search(r"(\d+)\s*天", note)
        if match_days:
            days = int(match_days.group(1))

    text = note
    if not text:
        text = f"每天 {time_value} 放号" if time_value else "以医院当日公告为准"
    return {
        "time": time_value,
        "days": days,
        "known": bool(time_value or days),
        "text": text,
    }


def navigation_info(row: Dict[str, Any]) -> Dict[str, Any]:
    """导航可用性：有坐标才可地图导航；部分医院还支持院内导航到科室。"""
    name = str(row.get("name") or "")
    coords = _coords(row)
    indoor = _norm(name) in _INDOOR_NAV_NORMALIZED
    map_available = coords is not None
    map_url = amap_marker_url(coords[0], coords[1], name) if coords else ""
    if map_available and indoor:
        summary = "地图导航 + 院内导航"
    elif map_available:
        summary = "地图导航"
    elif indoor:
        summary = "院内导航（地图坐标缺失）"
    else:
        summary = "暂无导航数据"
    return {
        "map_available": map_available,
        "indoor_available": indoor,
        "map_url": map_url,
        "summary": summary,
    }


def _coords(row: Dict[str, Any]) -> Optional[tuple]:
    try:
        return float(row.get("latitude")), float(row.get("longitude"))
    except (TypeError, ValueError):
        return None


def _distance_km(row: Dict[str, Any], origin: tuple) -> Optional[float]:
    coords = _coords(row)
    if coords is None:
        return None
    return round(haversine_km(origin[0], origin[1], coords[0], coords[1]), 2)


# ---------------------------------------------------------------
# 对比主流程
# ---------------------------------------------------------------
def compare_hospitals(
    rows: Sequence[Dict[str, Any]],
    names: Sequence[str],
    *,
    latitude: Optional[float] = None,
    longitude: Optional[float] = None,
    origin_label: str = "",
    preference: str = "general",
    max_hospitals: int = MAX_HOSPITALS,
) -> Dict[str, Any]:
    """对比 2-3 家医院，返回可直接序列化的结果（路由层再做 Pydantic 校验）。

    参数
    ----
    rows: hospitals 表全部行（`fetch_hospital_rows()`）
    names: 医院名/别名，2-3 个
    latitude/longitude: 可选定位点；不传则不做距离比较
    preference: general / distance / level / registration / navigation（支持中文别名）
    """
    pref = _normalize_preference(preference)
    origin = _build_origin(latitude, longitude, origin_label)
    if not rows:
        raise CompareError("医院数据为空，请先初始化数据库（init_db）", status_code=503)

    selected, missing = _select_hospitals(rows, names, max_hospitals=max_hospitals)

    items = [_build_base_item(row, origin) for row in selected]
    dimensions = _compute_dimensions(items, origin is not None)
    winners = _compute_winners(items, dimensions)
    weights = _weights_for(pref, dimensions["distance"]["available"])

    ranking = _score_and_rank(items, weights)
    _attach_reasons(items, winners, dimensions)
    best = ranking[0]
    recommendation = _build_recommendation(pref, best, winners, items, missing)

    return {
        "origin": origin,
        "items": items,
        "winners": winners,
        "recommendation": recommendation,
        "missing": missing,
        "tips": _build_tips(origin, missing, items),
        "disclaimer": DISCLAIMER,
        "data_note": DATA_NOTE,
        "source": "local",
    }


def _normalize_preference(preference: str) -> str:
    pref = _PREFERENCE_ALIASES.get(_norm(preference))
    if pref is None:
        valid = "、".join(_PREFERENCE_LABELS.values())
        raise CompareError(f"不支持的排序偏好「{preference}」，可选：{valid}")
    return pref


def _build_origin(
    latitude: Optional[float], longitude: Optional[float], label: str
) -> Optional[Dict[str, Any]]:
    if latitude is None and longitude is None:
        return None
    if latitude is None or longitude is None:
        raise CompareError("latitude 与 longitude 需要同时提供")
    if not (-90 <= latitude <= 90):
        raise CompareError("latitude 必须在 -90~90 之间")
    if not (-180 <= longitude <= 180):
        raise CompareError("longitude 必须在 -180~180 之间")
    return {
        "label": str(label or "").strip(),
        "latitude": float(latitude),
        "longitude": float(longitude),
    }


def _select_hospitals(
    rows: Sequence[Dict[str, Any]], names: Sequence[str], *, max_hospitals: int
) -> tuple:
    cleaned = [str(name).strip() for name in names if str(name or "").strip()]
    if len(cleaned) < MIN_HOSPITALS:
        raise CompareError(f"请至少选择 {MIN_HOSPITALS} 家医院进行对比")
    if len(cleaned) > max_hospitals:
        raise CompareError(f"最多对比 {max_hospitals} 家医院")

    selected: List[Dict[str, Any]] = []
    missing: List[str] = []
    seen = set()
    for name in cleaned:
        try:
            row = resolve_hospital(rows, name)
        except HospitalNotFoundError as exc:
            missing.extend(exc.missing)
            continue
        key = _norm(row.get("name"))
        if key in seen:
            raise CompareError(f"医院重复：{row.get('name')}，请选择不同的医院进行对比")
        seen.add(key)
        selected.append(row)

    if len(selected) < MIN_HOSPITALS:
        # 有效医院不足 2 家：把“没找到”和“重复”之外的原因说清楚
        available = [str(r.get("name") or "") for r in rows]
        raise HospitalNotFoundError(missing or cleaned, available)
    return selected, missing


def _build_base_item(row: Dict[str, Any], origin: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    coords = _coords(row)
    distance = _distance_km(row, (origin["latitude"], origin["longitude"])) if origin else None
    rank = level_rank(row.get("level"))
    channels = split_channels(row.get("registration_channel"))
    release = release_info(row)
    navigation = navigation_info(row)
    if distance is not None:
        distance_text = f"直线约 {distance:.1f} km"
    elif origin is None:
        distance_text = "未提供定位"
    else:
        distance_text = "缺少坐标"

    return {
        "name": str(row.get("name") or ""),
        "level": str(row.get("level") or ""),
        "level_rank": rank,
        "address": str(row.get("address") or ""),
        "latitude": coords[0] if coords else None,
        "longitude": coords[1] if coords else None,
        "distance_km": distance,
        "distance_text": distance_text,
        "registration_channel": str(row.get("registration_channel") or ""),
        "registration_channels": channels,
        "registration_url": str(row.get("registration_url") or ""),
        "release_time": release["time"],
        "release_days": release["days"],
        "release_text": release["text"],
        "release_known": release["known"],
        "navigation": navigation,
        "best_for": [],
        "cautions": [],
        "score": 0.0,
        "score_breakdown": {},
        "rank": 0,
    }


def _compute_dimensions(items: List[Dict[str, Any]], has_origin: bool) -> Dict[str, Dict[str, Any]]:
    """计算每个维度的取值范围与归一化得分（0~1，越大越好）。"""
    distances = [i["distance_km"] for i in items if i["distance_km"] is not None]
    distance_available = bool(has_origin and len(distances) == len(items))
    d_min = min(distances) if distances else None
    d_max = max(distances) if distances else None

    max_level = max((i["level_rank"] for i in items), default=0)
    max_channels = max((len(i["registration_channels"]) for i in items), default=0)
    max_days = max((i["release_days"] or 0 for i in items), default=0)
    max_nav = max((_nav_score(i) for i in items), default=0.0)

    for item in items:
        nav_score = _nav_score(item)
        item["score_breakdown"] = {
            "distance": _distance_score(item["distance_km"], d_min, d_max)
            if distance_available
            else 0.0,
            "level": _ratio(item["level_rank"], max_level),
            "registration": _ratio(len(item["registration_channels"]), max_channels),
            "release": _ratio(item["release_days"] or 0, max_days),
            "navigation": round(nav_score / max_nav, 4) if max_nav else 0.0,
        }

    return {
        "distance": {"available": distance_available, "min": d_min, "max": d_max},
        "level": {"available": max_level > 0, "max": max_level},
        "registration": {"available": max_channels > 0, "max": max_channels},
        "release": {"available": max_days > 0, "max": max_days},
        "navigation": {"available": max_nav > 0, "max": max_nav},
    }


def _nav_score(item: Dict[str, Any]) -> float:
    nav = item["navigation"]
    if nav["indoor_available"]:
        return 1.0
    if nav["map_available"]:
        return 0.6
    return 0.0


def _ratio(value: float, top: float) -> float:
    if not top or top <= 0:
        return 0.0
    return round(max(0.0, min(1.0, float(value) / float(top))), 4)


def _distance_score(distance: Optional[float], d_min: Optional[float], d_max: Optional[float]) -> float:
    if distance is None or d_min is None or d_max is None:
        return 0.0
    if d_max <= d_min:
        return 1.0
    return round(max(0.0, 1.0 - (distance - d_min) / (d_max - d_min)), 4)


def _empty_winner(dimension: str, text: str) -> Dict[str, Any]:
    return {
        "dimension": dimension,
        "label": _DIMENSION_LABELS[dimension],
        "available": False,
        "tie": False,
        "names": [],
        "value": None,
        "text": text,
    }


def _winner(dimension: str, names: List[str], value: Optional[float], text: str) -> Dict[str, Any]:
    return {
        "dimension": dimension,
        "label": _DIMENSION_LABELS[dimension],
        "available": True,
        "tie": len(names) > 1,
        "names": names,
        "value": value,
        "text": text,
    }


def _compute_winners(
    items: List[Dict[str, Any]], dimensions: Dict[str, Dict[str, Any]]
) -> Dict[str, Dict[str, Any]]:
    winners: Dict[str, Dict[str, Any]] = {}

    # 距离：越小越好
    dim = dimensions["distance"]
    if not dim["available"]:
        winners["distance"] = _empty_winner(
            "distance",
            "未提供定位或医院缺少坐标，本次不比较距离（传入 latitude/longitude 后可用）",
        )
    else:
        best = dim["min"]
        names = [i["name"] for i in items if i["distance_km"] == best]
        if len(names) == 1:
            text = f"{names[0]} 最近，{_fmt_km(best)}"
        else:
            text = f"{'、'.join(names)} 距离相同，均为 {_fmt_km(best)}"
        winners["distance"] = _winner("distance", names, best, text)

    # 级别：越高越好
    dim = dimensions["level"]
    if not dim["available"]:
        winners["level"] = _empty_winner("level", "暂无可比对的医院级别信息")
    else:
        top = dim["max"]
        rows = [i for i in items if i["level_rank"] == top]
        names = [i["name"] for i in rows]
        level = rows[0]["level"] or "最高级别"
        if len(names) == 1:
            text = f"{names[0]} 级别最高（{level}）"
        else:
            text = f"{'、'.join(names)} 同为{level}，级别相同"
        winners["level"] = _winner("level", names, float(top), text)

    # 挂号渠道：数量越多，抢到号的概率相对越高（渠道多不等于号源多）
    dim = dimensions["registration"]
    if not dim["available"]:
        winners["registration"] = _empty_winner("registration", "暂无公开的挂号渠道信息")
    else:
        top = dim["max"]
        rows = [i for i in items if len(i["registration_channels"]) == top]
        names = [i["name"] for i in rows]
        if len(names) == 1:
            text = f"{names[0]} 挂号渠道最多（{top} 个）"
        else:
            text = f"{'、'.join(names)} 挂号渠道数量相同（各 {top} 个）"
        winners["registration"] = _winner("registration", names, float(top), text)

    # 放号时间：可提前预约天数越多，越适合提前规划
    dim = dimensions["release"]
    if not dim["available"]:
        winners["release"] = _empty_winner(
            "release", "放号时间未公开确认，建议以医院当日公告或电话确认为准"
        )
    else:
        top = dim["max"]
        rows = [i for i in items if (i["release_days"] or 0) == top]
        names = [i["name"] for i in rows]
        if len(names) == 1:
            text = f"{names[0]} 预约窗口最长（可提前 {top} 天）"
        else:
            text = f"{'、'.join(names)} 均可提前 {top} 天预约"
        winners["release"] = _winner("release", names, float(top), text)

    # 导航：有坐标即可地图导航；支持院内导航的略优
    dim = dimensions["navigation"]
    if not dim["available"]:
        winners["navigation"] = _empty_winner("navigation", "暂无坐标，无法提供地图导航")
    else:
        top = dim["max"]
        rows = [i for i in items if round(_nav_score(i), 4) == round(top, 4)]
        names = [i["name"] for i in rows]
        if len(names) == len(items):
            text = "均可地图导航" + ("，且都支持院内导航" if top >= 1.0 else "")
        elif top >= 1.0:
            text = f"{'、'.join(names)} 支持院内导航到科室"
        else:
            text = f"{'、'.join(names)} 可地图导航"
        winners["navigation"] = _winner("navigation", names, top, text)

    return winners


def _fmt_km(value: Optional[float]) -> str:
    return f"直线约 {value:.1f} km" if value is not None else "距离未知"


def _weights_for(preference: str, include_distance: bool) -> Dict[str, float]:
    weights = dict(_WEIGHTS[preference])
    if not include_distance:
        weights.pop("distance", None)
    total = sum(weights.values())
    if total <= 0:
        return {}
    return {key: value / total for key, value in weights.items()}


def _score_and_rank(
    items: List[Dict[str, Any]], weights: Dict[str, float]
) -> List[Dict[str, Any]]:
    for item in items:
        breakdown = item["score_breakdown"]
        score = sum(weight * breakdown.get(dim, 0.0) for dim, weight in weights.items())
        item["score"] = round(score * 100, 1)

    ranking = sorted(items, key=lambda i: (-i["score"], i["name"]))
    for index, item in enumerate(ranking, start=1):
        item["rank"] = index
    return ranking


def _attach_reasons(
    items: List[Dict[str, Any]],
    winners: Dict[str, Dict[str, Any]],
    dimensions: Dict[str, Dict[str, Any]],
) -> None:
    """为每家医院生成“适合谁 / 注意什么”，全部来自上面的维度事实，不调用模型。"""
    win_names = {dim: set(winner["names"]) for dim, winner in winners.items()}
    tops = {dim: float(info.get("max") or 0) for dim, info in dimensions.items()}
    distances = [item["distance_km"] for item in items if item["distance_km"] is not None]
    max_distance = max(distances) if distances else None
    min_distance = min(distances) if distances else None

    for item in items:
        name = item["name"]
        best_for: List[str] = []
        cautions: List[str] = []

        distance = item["distance_km"]
        if distance is not None:
            if name in win_names["distance"] and len(win_names["distance"]) < len(items):
                best_for.append(
                    f"离你最近（{_fmt_km(distance)}），适合老人、行动不便或希望尽快到院的人"
                )
            elif (
                max_distance is not None
                and min_distance is not None
                and distance == max_distance
                and max_distance > min_distance
            ):
                cautions.append(
                    f"本次对比中距离最远（{_fmt_km(distance)}）；急症请优先就近就医或直接拨打 120"
                )

        rank = item["level_rank"]
        if rank <= 0:
            cautions.append("未收录医院级别，危重或复杂疾病建议先电话确认医院资质")
        elif rank == tops["level"]:
            if len(win_names["level"]) == 1:
                best_for.append(
                    f"级别最高（{item['level']}），适合病情复杂、需要专家门诊或多学科会诊的人"
                )
            else:
                best_for.append(f"同为{item['level']}，与对比医院级别相当")
        else:
            cautions.append(
                f"级别为 {item['level'] or '未知'}，低于本次对比中的最高级别；复杂疾病建议优先上级医院"
            )

        channels = item["registration_channels"]
        if len(channels) == tops["registration"]:
            if len(win_names["registration"]) == 1:
                best_for.append(
                    f"挂号渠道最多（{len(channels)} 个：{'、'.join(channels)}），"
                    "适合抢不到号、想多平台尝试的人"
                )
            elif channels:
                best_for.append(f"挂号渠道与对比医院相同（各 {len(channels)} 个）")
            else:
                cautions.append("暂未收录公开挂号渠道，建议通过医院官网或电话确认")
        elif channels:
            cautions.append(f"挂号渠道较少（{len(channels)} 个），放号时可能需要更早抢号")
        else:
            cautions.append("暂未收录公开挂号渠道，建议通过医院官网或电话确认")

        days = item["release_days"] or 0
        if not item["release_known"]:
            cautions.append("放号时间未公开确认，建议以医院当日公告或电话咨询为准")
        elif days == tops["release"] and days > 0:
            if len(win_names["release"]) == 1:
                best_for.append(
                    f"预约窗口最长（可提前 {days} 天），适合提前规划行程、抢专家号的人"
                )
            else:
                best_for.append(f"可提前 {days} 天预约，与对比医院相当")
        elif days:
            cautions.append(
                f"预约窗口较短（可提前 {days} 天），热门科室需要更早关注放号时间"
            )

        nav = item["navigation"]
        if nav["indoor_available"]:
            best_for.append("支持院内导航到具体科室，适合第一次到院、不熟悉流程的人")
        elif not nav["map_available"]:
            cautions.append("暂无坐标，无法地图导航，建议先电话确认地址")

        if not best_for:
            best_for.append("与对比医院条件接近，可结合科室号源和医生资源选择")
        item["best_for"] = best_for
        item["cautions"] = cautions


def _is_generic_reason(text: str) -> bool:
    """并列/兜底类理由（“同为三甲”“与对比医院相当”），解释力弱，不放在首选理由里。"""
    markers = ("同为", "与对比医院相当", "与对比医院相同", "与对比医院级别相当", "条件接近")
    return any(marker in text for marker in markers)


def _build_recommendation(
    preference: str,
    best: Dict[str, Any],
    winners: Dict[str, Dict[str, Any]],
    items: List[Dict[str, Any]],
    missing: List[str],
) -> Dict[str, Any]:
    label = _PREFERENCE_LABELS[preference]
    # 优先用“有区分度”的理由：同为三甲、与对比医院相当 这类并列信息放在前面没有解释力
    reasons = [text for text in best["best_for"] if not _is_generic_reason(text)][:2]
    if not reasons:
        reasons = best["best_for"][:2]
    best_reason = f"按「{label}」加权评分最高。"
    if reasons:
        best_reason += "；".join(reasons) + "。"

    parts: List[str] = []
    distance = winners["distance"]
    if distance["available"] and not distance["tie"]:
        parts.append(
            f"若优先就近就医，选{'、'.join(distance['names'])}"
            f"（{_fmt_km(distance['value'])}）"
        )
    level = winners["level"]
    if level["available"] and not level["tie"]:
        level_name = next(
            (i["level"] for i in items if i["name"] in level["names"]),
            "最高级别",
        )
        parts.append(
            f"若病情复杂、需要更强专科能力，选{'、'.join(level['names'])}（{level_name}）"
        )
    registration = winners["registration"]
    if registration["available"] and not registration["tie"]:
        parts.append(
            f"若担心挂不上号、想多平台尝试，选{'、'.join(registration['names'])}"
            f"（{int(registration['value'] or 0)} 个挂号渠道）"
        )
    release = winners["release"]
    if release["available"] and not release["tie"]:
        parts.append(
            f"若想提前规划行程，选{'、'.join(release['names'])}"
            f"（可提前 {int(release['value'] or 0)} 天预约）"
        )
    navigation = winners["navigation"]
    indoor_names = [
        i["name"] for i in items if i["navigation"]["indoor_available"]
    ]
    if navigation["available"] and indoor_names and len(indoor_names) < len(items):
        parts.append(
            f"若第一次到院、担心找不到科室，选{'、'.join(indoor_names)}（支持院内导航）"
        )

    if parts:
        summary = "；".join(parts) + "。"
    else:
        summary = (
            "这几家医院在距离、级别、挂号渠道等方面差异不大，"
            "建议再结合目标科室的号源、医生资源和出行习惯选择。"
        )
    if missing:
        summary += f"（未找到 {'、'.join(missing)}，未参与对比）"

    return {
        "preference": preference,
        "preference_label": label,
        "best_name": best["name"],
        "best_reason": best_reason,
        "summary": summary,
    }


def _build_tips(
    origin: Optional[Dict[str, Any]], missing: List[str], items: List[Dict[str, Any]]
) -> List[str]:
    if origin is None:
        tips = ["未提供定位，本次不比较距离；传入 latitude / longitude 后可按直线距离排序。"]
    else:
        tips = [DISTANCE_NOTE]
    if origin is not None and any(item["distance_km"] is None for item in items):
        tips.append("部分医院缺少坐标，本次距离不参与综合评分。")
    tips.append("放号时间与号源会调整，请以医院当日公告为准；本工具只指引官方渠道，不提供真实号源。")
    tips.append("急危重症请直接拨打 120 或就近急诊，不要等待门诊号源。")
    if missing:
        tips.append(f"未找到：{'、'.join(missing)}，已从对比中跳过。")
    if any(not item["release_known"] for item in items):
        tips.append("部分医院放号时间未公开，建议通过医院公众号或电话进一步确认。")
    return tips
