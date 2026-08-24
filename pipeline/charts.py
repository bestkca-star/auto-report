"""4단계 — 추이 데이터 준비.

지표를 여러 달에 걸쳐 계산해 차트가 바로 쓸 수 있는 형태로 돌려준다.
그리는 일은 하지 않는다 — 이 모듈은 데이터만 만든다.

가장 중요한 규칙: **유효구간 밖인 달을 0 으로 채우지 않는다.**
0 으로 채우면 그래프가 그 달에 바닥으로 급락하는 것처럼 보인다. 실제로는
"값이 0" 이 아니라 "계산하지 않았다" 이므로, 결측(NaN)으로 두어 선이 끊기게
한다 (CLAUDE.md 6·9절).

스테이징은 **대상월에만** 쓴다. 스테이징 테이블에는 이번에 올린 파일 한 달치만
들어 있으므로, 이전 달까지 스테이징으로 계산하면 같은 값이 모든 달에 복사된다.
이전 달은 원본 테이블로 계산한다 (staging_map 을 비워 넘긴다).
"""

from __future__ import annotations

from typing import Any, Callable

import pandas as pd

import config
from pipeline import calculate as calc

OUT_COLUMNS = ["metric_id", "month", "value", "status", "sample_size", "이유", "원천구분"]


def month_range(end_period: str, months: int) -> list[str]:
    """end_period 부터 거꾸로 months 개월. 오름차순으로 돌려준다."""
    n = max(int(months or 0), 1)
    return [calc._shift_month(end_period, -(n - 1 - i)) for i in range(n)]


def build_trend(
    metric_ids: list[Any],
    end_period: str,
    months: int | None = None,
    staging_map: dict[str, str] | None = None,
    client=None,
    *,
    metrics_catalog: dict | None = None,
    table_datasets: dict[str, str] | None = None,
    dataset: str | None = None,
    cache: dict | None = None,
    progress: Callable[[int, int, str], None] | None = None,
    query_log: list | None = None,
) -> pd.DataFrame:
    """지표별 월별 추이를 long format 으로 만든다.

    반환 컬럼: metric_id, month, value, status, sample_size, 이유, 원천구분

    - **대상월(end_period)** 은 staging_map 을 적용해 이번 업로드분으로 계산한다.
    - **그 이전 달** 은 staging_map 을 비워 원본 테이블로 계산한다.
    - 유효구간 밖인 달은 value 가 NaN 이고 status 에 '유효구간 밖' 이 남는다.
      **0 으로 채우지 않는다.**

    cache 를 넘기면 (metric_id, month) 단위로 재계산을 건너뛴다. Streamlit 은
    상호작용마다 스크립트를 다시 돌리므로, 세션에 dict 하나를 두고 계속 넘기면
    같은 달을 다시 조회하지 않는다.

    progress(done, total, label) 를 넘기면 달 단위로 진행 상황을 알린다.
    """
    ids = [m.get("metric_id") if isinstance(m, dict) else str(m) for m in metric_ids]
    ids = [i for i in ids if i]
    n = months if months is not None else config.TREND_MONTHS
    months_list = month_range(end_period, n)
    if not ids:
        return pd.DataFrame(columns=OUT_COLUMNS)

    store: dict[tuple[str, str], dict] = cache if cache is not None else {}

    # 어느 달을 아직 안 구했는지 본다. 대상월과 이전 달은 원천이 다르므로
    # 캐시 키에 원천구분을 섞지 않고, 달 자체로 구분한다.
    할일 = [m for m in months_list if any((i, m) not in store for i in ids)]
    total = len(할일)

    for done, month in enumerate(할일, 1):
        대상월 = month == end_period
        구분 = "스테이징(이번 업로드)" if 대상월 else "원본 테이블"
        if progress:
            progress(done - 1, total, f"{month} 계산 중 · {구분}")

        df = calc.calculate(
            [{"metric_id": i} for i in ids],
            month,
            (staging_map or {}) if 대상월 else {},
            client,
            override=False,
            metrics_catalog=metrics_catalog,
            dataset=dataset,
            table_datasets=table_datasets,
            query_log=query_log,
        )
        for _, r in df.iterrows():
            store[(r["metric_id"], month)] = {
                "metric_id": r["metric_id"],
                "month": month,
                # 값이 없으면 NaN 그대로 둔다. 0 으로 바꾸지 않는다.
                "value": r["value"],
                "status": r["status"],
                "sample_size": r["sample_size"],
                "이유": r["이유"],
                "원천구분": 구분,
            }
        if progress:
            progress(done, total, f"{month} 완료")

    rows = [store[(i, m)] for m in months_list for i in ids if (i, m) in store]
    return pd.DataFrame(rows, columns=OUT_COLUMNS)


def to_wide(trend: pd.DataFrame) -> pd.DataFrame:
    """month 를 인덱스로, 지표를 컬럼으로 펼친다. 차트에 바로 넣는 형태다.

    **결측을 채우지 않는다.** pivot 결과의 NaN 이 그대로 남아야 선이 끊긴다.
    여기서 fillna(0) 을 하면 유효구간 밖인 달이 바닥으로 급락한 것처럼 보인다.
    """
    if trend is None or not len(trend):
        return pd.DataFrame()
    return trend.pivot(index="month", columns="metric_id", values="value").sort_index()


def gap_note(trend: pd.DataFrame) -> str | None:
    """선이 끊긴 이유를 한 줄로. 없으면 None.

    차트 아래에 붙여서 '값이 0 이라 내려간 것'과 '계산하지 않아 끊긴 것'을
    사람이 구분할 수 있게 한다.
    """
    if trend is None or not len(trend):
        return None
    빈칸 = trend[trend["value"].isna()]
    if not len(빈칸):
        return None
    사유 = sorted({str(s) for s in 빈칸["status"] if s})
    달 = sorted({str(m) for m in 빈칸["month"]})
    return (
        f"선이 끊긴 구간은 계산하지 않은 달입니다 ({', '.join(사유)}) — "
        f"{', '.join(달)}. 값이 0 이라는 뜻이 아닙니다."
    )
