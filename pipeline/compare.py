"""당월 ↔ 전월 비교.

3단계 검증의 "전월 대비 이상 변동"과 6단계 리포트의 증감 표가 이 모듈을 쓴다.

지켜야 할 것
─────────────────────────────────────────────────────────────────────
- **전월 값이 없으면 0 으로 채우지 않는다.** `usage_history` 시작월인
  2024-01 을 올리면 전월(2023-12)이 아예 없다. 이때 0 을 넣으면 증감률이
  +무한대가 되거나 "전월 대비 100% 증가" 같은 거짓 보고가 나온다.
  없으면 '비교 불가'로 남긴다 (CLAUDE.md 6·9절).
- **분모가 0 이면 상대변화율을 내지 않는다.** 0 으로 나누지 않는다.
- **전월은 원본 테이블로 계산한다.** 스테이징에는 이번에 올린 당월 파일만
  들어 있다. staging_map 을 비워 넘기면 build_sql 이 원본을 쓴다.
- **전월에는 유효구간 확장을 적용하지 않는다.** 확장은 사용자가 당월
  업로드분에 대해 승인한 예외다. 그걸 전월까지 조용히 넓히면 승인 범위를
  넘어선다.
"""

from __future__ import annotations

import re
from typing import Any

import pandas as pd

import common
import config
from pipeline import calculate as calc

# 비교 결과 상태. common.STATUS_COLORS 와 화면 색이 이어진다.
CMP_OK = "비교 가능"
CMP_NONE = "비교 불가"

# 값이 있다고 볼 수 있는 계산 상태. 나머지(유효구간 밖·계산오류 등)는 값이 없다.
_VALUE_STATES = (calc.ST_OK, calc.ST_EXTENDED, calc.ST_SMALL_SAMPLE)

_MONTH_RE = re.compile(r"^\s*(\d{4})-(\d{2})\s*$")

OUT_COLUMNS = [
    "metric_id", "지표명", "유형", "당월", "전월", "절대변화",
    "상대변화율", "퍼센트포인트변화", "비교상태", "이유",
]


# ── 1. 전월 구하기 ──────────────────────────────────────────────────────


def previous_month(period: Any) -> str:
    """한 달 전을 'YYYY-MM' 으로 돌려준다.

    연도 경계를 직접 빼지 않고 '총 개월 수'로 환산해 계산한다 —
    2025-01 → 2024-12 처럼 1월에서 12월로 넘어가는 경우가 틀리기 쉽다.

    period 는 'YYYY-MM' 문자열, profile_data() 가 낸 기간 dict, 또는 월 목록을
    받는다. 여러 달이 들어오면 **마지막 달**을 당월로 본다 — 리포트 대상은
    업로드 파일에서 가장 최근 달이기 때문이다.
    """
    month = _as_month(period)
    m = _MONTH_RE.match(month)
    if not m:
        raise ValueError(f"월 표기를 읽지 못했습니다: {period!r} (기대 형식 'YYYY-MM')")
    year, mon = int(m.group(1)), int(m.group(2))
    if not 1 <= mon <= 12:
        raise ValueError(f"월이 1~12 범위를 벗어났습니다: {month!r}")
    total = year * 12 + (mon - 1) - 1  # 0-based 총 개월 수에서 한 달 빼기
    return f"{total // 12:04d}-{total % 12 + 1:02d}"


def _as_month(period: Any) -> str:
    """여러 형태의 period 에서 당월 하나를 뽑는다."""
    if isinstance(period, str):
        return period.strip()
    if isinstance(period, dict):
        month = period.get("최대월") or period.get("최소월")
        if not month:
            raise ValueError(f"기간 dict 에 최대월/최소월이 없습니다: {period!r}")
        return str(month).strip()
    if isinstance(period, (list, tuple)):
        months = calc._months(period)
        if not months:
            raise ValueError(f"기간에서 월을 뽑지 못했습니다: {period!r}")
        return months[-1]
    raise ValueError(f"기간 형식을 알 수 없습니다: {period!r}")


# ── 2. 전월 계산 ────────────────────────────────────────────────────────


def calc_previous(
    metric_ids: list[str],
    prev_period: Any,
    client,
    *,
    metrics_catalog: dict | None = None,
    table_datasets: dict[str, str] | None = None,
    dataset: str | None = None,
    query_log: list | None = None,
) -> pd.DataFrame:
    """전월 값을 계산한다. 계산 엔진은 calculate.calculate() 를 그대로 쓴다.

    당월과 다른 점은 두 가지뿐이다.
    - **staging_map 이 비어 있다.** 전월 데이터는 이미 원본 테이블에 있고,
      스테이징에는 이번에 올린 당월 파일이 들어 있다. 스테이징을 그대로 쓰면
      당월 값을 전월이라고 부르는 꼴이 된다.
    - **override 가 False 다.** 유효구간 밖이면 계산하지 않고 '유효구간 밖'으로
      남긴다. 사용자가 승인한 확장은 당월 업로드분에 대한 것이다.

    metric_ids 는 지표 id 목록이다. 판정 행(dict)을 넘겨도 metric_id 만 읽는다.
    """
    ids = [m.get("metric_id") if isinstance(m, dict) else str(m) for m in metric_ids]
    ids = [i for i in ids if i]
    if not ids:
        return pd.DataFrame(columns=calc.calculate([], None, {}, client).columns)

    catalog = metrics_catalog or common.load_catalog(config.METRICS_CATALOG_PATH) or {}
    if table_datasets is None:
        table_datasets = calc.discover_table_datasets(client)

    return calc.calculate(
        [{"metric_id": i} for i in ids],
        _as_month(prev_period),
        {},  # 스테이징을 쓰지 않는다 — 원본 테이블로 계산한다
        client,
        override=False,
        metrics_catalog=catalog,
        dataset=dataset,
        table_datasets=table_datasets,
        query_log=query_log,
    )


# ── 3. 비교 ─────────────────────────────────────────────────────────────


def _latest_by_metric(df: pd.DataFrame | None) -> dict[str, Any]:
    """지표별로 가장 나중 달의 행 하나만 남긴다."""
    if df is None or not len(df):
        return {}
    d = df.sort_values("month") if "month" in df.columns else df
    out: dict[str, Any] = {}
    for _, row in d.iterrows():
        out[row["metric_id"]] = row
    return out


def _value_of(row: Any) -> float | None:
    """계산 결과 행에서 쓸 수 있는 값만 꺼낸다.

    status 가 '유효구간 밖'·'계산오류'면 value 는 비어 있어야 정상이다.
    혹시 값이 남아 있어도 쓰지 않는다 — 계산하지 않은 값을 비교에 넣으면
    거짓 보고가 된다.
    """
    if row is None:
        return None
    if str(row.get("status")) not in _VALUE_STATES:
        return None
    v = row.get("value")
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _is_ratio(spec: dict, specs: dict, 유형: Any) -> bool:
    """비율 지표인가. 카탈로그가 있으면 그것으로, 없으면 유형 표기로 본다."""
    if spec:
        return common.value_kind(spec, specs) == "ratio"
    return str(유형 or "").strip() == "비율형"


def compare(
    current_df: pd.DataFrame,
    previous_df: pd.DataFrame,
    *,
    metrics_catalog: dict | None = None,
) -> pd.DataFrame:
    """당월과 전월을 metric_id 로 맞춰 증감을 낸다.

    비교할 수 없는 경우를 숫자로 메우지 않는다.
    - 전월 값이 없으면 → '비교 불가' + 이유. 0 으로 채우지 않는다.
    - 전월이 0 이면 → 절대변화는 내되 상대변화율은 None. 0 으로 나누지 않는다.
    - 비율 지표는 상대변화율(%)과 별개로 **퍼센트포인트 변화**를 함께 낸다.
      이탈률이 5%→6% 로 오른 것을 "20% 증가"로만 적으면 크기를 오해한다.
    """
    specs = ((metrics_catalog or common.load_catalog(config.METRICS_CATALOG_PATH) or {})
             .get("metrics") or {})
    cur = _latest_by_metric(current_df)
    prev = _latest_by_metric(previous_df)

    order = list(cur.keys()) + [m for m in prev if m not in cur]
    rows = []
    for mid in order:
        c_row, p_row = cur.get(mid), prev.get(mid)
        c_val, p_val = _value_of(c_row), _value_of(p_row)
        spec = specs.get(mid, {})
        # pandas Series 는 진리값이 모호해 `a or b` 를 쓸 수 없다. 명시적으로 고른다.
        src = c_row if c_row is not None else p_row
        유형 = src.get("유형") if src is not None else None
        지표명 = (src.get("지표명", mid) if src is not None else mid) or mid

        절대변화 = 상대변화율 = 퍼센트포인트변화 = None
        이유 = ""

        if c_val is None or p_val is None:
            상태 = CMP_NONE
            이유 = _why(c_row, p_row, c_val, p_val)
        else:
            상태 = CMP_OK
            절대변화 = c_val - p_val
            if p_val == 0:
                이유 = "전월이 0 이라 상대변화율은 내지 않았습니다."
            else:
                상대변화율 = (c_val - p_val) / p_val * 100
            if _is_ratio(spec, specs, 유형):
                퍼센트포인트변화 = (c_val - p_val) * 100

        rows.append(
            {
                "metric_id": mid,
                "지표명": 지표명,
                "유형": 유형,
                "당월": c_val,
                "전월": p_val,
                "절대변화": 절대변화,
                "상대변화율": 상대변화율,
                "퍼센트포인트변화": 퍼센트포인트변화,
                "비교상태": 상태,
                "이유": 이유,
            }
        )

    return pd.DataFrame(rows, columns=OUT_COLUMNS)


def _why(c_row: Any, p_row: Any, c_val: float | None, p_val: float | None) -> str:
    """왜 비교할 수 없는지 한 줄. 상태를 뭉뚱그리지 않는다."""
    부분 = []
    if p_val is None:
        if p_row is None:
            부분.append("전월 값이 계산되지 않았습니다(해당 지표의 전월 결과 없음)")
        else:
            부분.append(f"전월이 '{p_row.get('status')}' 상태입니다")
    if c_val is None:
        if c_row is None:
            부분.append("당월 값이 없습니다")
        else:
            부분.append(f"당월이 '{c_row.get('status')}' 상태입니다")
    return ". ".join(부분) + ". 0 으로 채우지 않고 비교 불가로 둡니다."
