"""2단계 — 스테이징 적재 후 지표 계산.

BigQuery 에 직접 연결한다 (MCP 가 아니라). 무인 실행이 요건이기 때문이다.

지켜야 할 것 (CLAUDE.md 5-2, 9절)
─────────────────────────────────────────────────────────────────────
- **DML 을 쓰지 않는다.** INSERT·UPDATE·DELETE·MERGE 는 BigQuery 샌드박스에서
  차단된다. 업로드 파일은 **로드 잡**(load_table_from_dataframe)으로 올린다.
  로드 잡은 DML 이 아니라서 결제 계정 없이도 동작한다.
- **원본 테이블을 건드리지 않는다.** 스테이징 테이블은 매 실행 교체하고
  (WRITE_TRUNCATE), 계산은 스테이징과 원본을 조인해서 한다.
- **지표별 하드코딩 SQL 을 만들지 않는다.** 정의서의 원천·집계·조인·조건으로
  조립한다 (5주차 calc_metrics.py 와 같은 방식).
- **모르면 값을 만들지 않는다.** 유효구간 밖·표본부족·계산 실패는 각각 다른
  status 로 남기고, 0 이나 빈 값으로 뭉개지 않는다.
"""

from __future__ import annotations

import calendar
import re
from datetime import date
from typing import Any

import pandas as pd

import config

# status 값. common.STATUS_COLORS 와 화면 색이 이어진다.
ST_OK = "OK"
ST_OUT_OF_RANGE = "유효구간 밖"
ST_EXTENDED = "구간확장"
ST_SMALL_SAMPLE = "표본부족"
ST_ERROR = "계산오류"
ST_NO_GROUPING = "그룹핑 미지원"

# status 우선순위. 여러 개가 동시에 참일 때 무엇을 보여줄지 한곳에서 정한다.
_PRIORITY = [ST_ERROR, ST_NO_GROUPING, ST_OUT_OF_RANGE, ST_SMALL_SAMPLE, ST_EXTENDED, ST_OK]

_REF_RE = re.compile(r"\[\[([^\]|#]+)")
_RANGE_RE = re.compile(r"^\s*(\d{4}-\d{2})\s*~\s*(\d{4}-\d{2})\s*$")
# @month 와 @month_start 를 구분한다. '_' 는 단어문자라 \b 로 갈린다.
_P_MONTH = re.compile(r"@month\b")
_P_START = re.compile(r"@month_start\b")
_P_END = re.compile(r"@month_end\b")

# 그룹핑이 필요한 지표를 알아보는 키. 값 하나로 낼 수 없다.
GROUPING_KEYS = ("그룹핑", "채널별")

# 매칭 행이 0개일 때 "값 0"으로 봐도 되는 집계.
# SQL 의 SUM 은 빈 집합에서 NULL 을 돌려준다(COUNT 만 0). 합계·건수는 더할 것이
# 없으면 0 이 맞지만, AVG·MIN·MAX 는 빈 집합에서 **정의되지 않는다** — 0 으로
# 채우면 "평균 0" 이라는 거짓말이 된다. 그래서 함수 이름을 보고 갈라야 한다.
ZERO_SAFE_AGGS = ("SUM", "COUNT", "COUNTIF")


class MetricError(Exception):
    """정의서만 보고도 알 수 있는 조립 실패. 값을 만들어내지 않는다."""


# ── 클라이언트 ──────────────────────────────────────────────────────────


def get_client(project: str | None = None):
    """BigQuery 클라이언트. project 가 None 이면 config, 그것도 None 이면 ADC 기본.

    import 를 함수 안에서 한다 — google-cloud-bigquery 가 없는 환경에서도
    build_sql 같은 순수 함수는 검증할 수 있어야 하기 때문이다.
    """
    from google.cloud import bigquery

    return bigquery.Client(project=project or config.BQ_PROJECT)


def dataset_ref(client, dataset: str | None = None) -> str:
    """`project.dataset` 문자열. SQL 에 그대로 끼워 넣는다."""
    ds = dataset or config.BQ_DATASET
    return ds if "." in ds else f"{client.project}.{ds}"


def discover_table_datasets(client, project: str | None = None) -> dict[str, str]:
    """테이블이 어느 데이터셋에 있는지 BigQuery 에 물어본다.

    원천 테이블이 한 데이터셋에 모여 있지 않다 — usage_history 는
    `data_usage_history`, customers 는 `data_customers`, product_events 는
    `project1_day1` 에 있다. 이 위치를 코드에 적으면 CLAUDE.md 9절이 금지하는
    하드코딩이 된다. 그래서 실행할 때 카탈로그(메타데이터)를 훑어서 찾는다.
    메타데이터 조회는 과금 대상이 아니다.

    같은 이름이 여러 데이터셋에 있으면 config.BQ_DATASET 을 먼저 쓰고,
    그다음 이름 순으로 정한다 — 실행마다 같은 답이 나와야 하기 때문이다.

    반환: {"usage_history": "project.data_usage_history", ...}
    """
    proj = project or client.project
    found: dict[str, list[str]] = {}
    for ds in client.list_datasets(proj):
        ds_id = ds.dataset_id
        for t in client.list_tables(f"{proj}.{ds_id}"):
            found.setdefault(t.table_id, []).append(ds_id)

    out = {}
    for table, datasets in found.items():
        pick = (
            config.BQ_DATASET if config.BQ_DATASET in datasets else sorted(datasets)[0]
        )
        out[table] = f"{proj}.{pick}"
    return out



def date_coverage(client, table: str, prefix: str, columns: list[str]) -> dict[str, str]:
    """테이블의 날짜/기간 컬럼 최댓값을 조회한다.

    부분 갱신 안내에 "customers 는 churn_date 최대 2024-12-28 까지" 처럼 적으려면
    실제 값을 알아야 한다. 이 날짜를 화면에 적어 두면 원천이 갱신된 뒤 거짓말이
    되므로, 코드에 적지 않고 그때그때 물어본다.
    """
    cols = [c for c in columns if c]
    if not cols:
        return {}
    sel = ", ".join(f"MAX({c}) AS {c}" for c in cols)
    rows = list(client.query(f"SELECT {sel} FROM `{prefix}.{table}`").result())
    if not rows:
        return {}
    row = rows[0]
    return {c: str(row[c]) for c in cols if row[c] is not None}


# ── 1. 스테이징 적재 ────────────────────────────────────────────────────


def load_staging(df: pd.DataFrame, table_name: str, client, dataset: str | None = None) -> str:
    """업로드 파일을 스테이징 테이블로 올린다.

    WRITE_TRUNCATE 로 매 실행 교체한다. 원본 테이블에 붙이지 않는다.
    로드 잡을 쓰는 이유는 DML 이 아니어서 샌드박스에서도 돌기 때문이다.

    적재 후 실제 행수를 조회해 원본 df 와 대조한다. 다르면 예외를 올린다 —
    행이 빠진 채 계산이 이어지면 리포트 숫자가 조용히 틀린다.

    반환: 만들어진 테이블의 전체 경로 (project.dataset.staging_xxx)
    """
    from google.cloud import bigquery

    ds = dataset_ref(client, dataset)
    full = f"{ds}.{config.STAGING_PREFIX}{table_name}"

    job = client.load_table_from_dataframe(
        df,
        full,
        job_config=bigquery.LoadJobConfig(
            write_disposition=bigquery.WriteDisposition.WRITE_TRUNCATE
        ),
    )
    job.result()  # 완료까지 대기 (실패하면 여기서 예외)

    loaded = client.get_table(full).num_rows
    if loaded != len(df):
        raise MetricError(
            f"적재 행수가 다릅니다 — 업로드 {len(df):,}행 / 테이블 {loaded:,}행 ({full}). "
            "계산을 진행하지 않습니다."
        )
    return full


# ── 2. SQL 조립 ─────────────────────────────────────────────────────────


def _agg_func(집계: Any) -> str:
    """집계식의 함수 이름. 'SUM(a.x)' -> 'SUM'."""
    return str(집계 or "").split("(")[0].strip().upper()


def _sources(원천: str) -> list[str]:
    return [p.strip() for p in str(원천).split("+") if p.strip()]


def build_sql(
    metric_spec: dict,
    dataset: str,
    staging_map: dict[str, str],
    table_datasets: dict[str, str] | None = None,
) -> str:
    """계산 명세로 SELECT 문을 만든다.

    metric_spec 은 지표 전체 dict 또는 `계산` 블록(비율형의 분자·분모 같은
    하위 블록 포함) 어느 쪽이든 받는다.

    핵심은 **원천 테이블에 논리 이름으로 별칭을 붙이는 것**이다.
    정의서의 집계·조인·조건은 `usage_history.billing_amount` 처럼 논리
    테이블명으로 쓰여 있다. 스테이징 테이블(`staging_usage_history`)에
    `AS usage_history` 별칭을 달면, 그 SQL 조각을 한 글자도 고치지 않고
    그대로 쓸 수 있다. 이것이 지표별 하드코딩 SQL 을 피하는 방법이다.

    staging_map 에 있는 원천만 스테이징으로 바뀐다. 없는 원천은 원본
    테이블을 그대로 쓴다 — 부분 갱신 상황이 이 경우다.

    table_datasets 는 원천 테이블이 어느 데이터셋에 있는지를 담는다
    ({"customers": "proj.data_customers"}). 없으면 dataset 을 그대로 쓴다.
    discover_table_datasets() 가 만들어 준다.
    """
    calc = metric_spec.get("계산", metric_spec)

    원천 = calc.get("원천")
    if not 원천:
        raise MetricError("계산.원천 이 없어 SQL 을 만들 수 없습니다.")
    집계 = calc.get("집계")
    if not 집계:
        raise MetricError("계산.집계 가 없어 SQL 을 만들 수 없습니다.")

    tables = _sources(원천)
    조인 = (calc.get("조인") or "").strip()

    if len(tables) > 2:
        raise MetricError(
            f"원천이 {len(tables)}개({', '.join(tables)})입니다. "
            "조인 순서를 추측하지 않으므로 정의서를 나눠 주세요."
        )
    if len(tables) == 2 and not 조인:
        raise MetricError(f"원천이 2개({', '.join(tables)})인데 계산.조인 이 없습니다.")

    def ref(name: str) -> str:
        if name in staging_map:
            # 스테이징 테이블은 우리가 만든 것이라 언제나 기본 데이터셋에 있다.
            return f"`{dataset}.{staging_map[name]}` AS {name}"
        prefix = (table_datasets or {}).get(name, dataset)
        return f"`{prefix}.{name}` AS {name}"

    lines = [f"SELECT {집계} AS value, COUNT(*) AS sample_size", f"FROM {ref(tables[0])}"]
    if len(tables) == 2:
        lines.append(f"JOIN {ref(tables[1])}")
        lines.append(f"  ON {조인}")
    조건 = (calc.get("조건") or "").strip()
    if 조건:
        lines.append(f"WHERE {조건}")
    return "\n".join(lines)


# ── 기간 유틸 ───────────────────────────────────────────────────────────


def _month_bounds(month: str) -> tuple[date, date]:
    y, m = int(month[:4]), int(month[5:7])
    return date(y, m, 1), date(y, m, calendar.monthrange(y, m)[1])


def _shift_month(month: str, delta: int) -> str:
    y, m = int(month[:4]), int(month[5:7])
    total = y * 12 + (m - 1) + delta
    return f"{total // 12:04d}-{total % 12 + 1:02d}"


def _months(period: Any) -> list[str]:
    """period 를 'YYYY-MM' 목록으로 편다.

    profile_data() 가 낸 dict, (시작, 끝) 튜플, 목록, 문자열 하나를 모두 받는다.
    """
    if period is None:
        return []
    if isinstance(period, str):
        return [period]
    if isinstance(period, dict):
        lo, hi = period.get("최소월"), period.get("최대월")
        if not lo or not hi:
            return []
    elif isinstance(period, (list, tuple)):
        if not period:
            return []
        if len(period) != 2 or not all(isinstance(x, str) for x in period):
            return list(period)
        lo, hi = period
    else:
        return []
    out, cur = [], lo
    while cur <= hi and len(out) < 600:
        out.append(cur)
        cur = _shift_month(cur, 1)
    return out


def _parse_range(text: Any) -> tuple[str, str] | None:
    m = _RANGE_RE.match(str(text or ""))
    return (m.group(1), m.group(2)) if m else None


def _min_sample(spec: dict) -> int | None:
    """최소표본. '해당 없음' 같은 표기는 None 으로 둔다."""
    raw = spec.get("최소표본")
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        return None


def _worst(*statuses: str) -> str:
    for s in _PRIORITY:
        if s in statuses:
            return s
    return ST_OK


# ── 3. 계산 ─────────────────────────────────────────────────────────────


def query_params(sql: str, month: str) -> list[tuple[str, str, Any]]:
    """SQL 에 실제로 등장하는 자리표시자만 (이름, 타입, 값) 으로 만든다.

    BigQuery 는 쓰지 않는 파라미터를 오류로 보므로 등장하는 것만 넘긴다.
    실행과 화면 기록이 같은 값을 쓰도록 여기 한 곳에서 만든다.
    """
    start, end = _month_bounds(month)
    out: list[tuple[str, str, Any]] = []
    if _P_START.search(sql):
        out.append(("month_start", "DATE", start))
    if _P_END.search(sql):
        out.append(("month_end", "DATE", end))
    if _P_MONTH.search(sql):
        out.append(("month", "STRING", month))
    return out


def run_query(client, sql: str, month: str) -> tuple[Any, int | None]:
    """SQL 을 실행해 (value, sample_size) 하나를 얻는다."""
    from google.cloud import bigquery

    params = [
        bigquery.ScalarQueryParameter(n, t, v) for n, t, v in query_params(sql, month)
    ]

    job = client.query(
        sql, job_config=bigquery.QueryJobConfig(query_parameters=params)
    )
    rows = list(job.result())
    if not rows:
        return None, 0
    row = rows[0]
    return row["value"], (int(row["sample_size"]) if row["sample_size"] is not None else None)


class _Engine:
    """지표 하나를 월 하나에 대해 계산한다. 의존 지표는 재귀로 먼저 푼다."""

    def __init__(self, specs, dataset, staging_map, client, override,
                 table_datasets=None, query_log=None):
        self.specs = specs
        self.dataset = dataset
        self.staging_map = staging_map
        self.table_datasets = table_datasets or {}
        self.client = client
        self.override = override
        self.cache: dict[tuple[str, str], dict] = {}
        # 실제로 실행한 쿼리 기록. 화면·리포트에서 그대로 보여 준다.
        self.query_log = query_log if query_log is not None else []

    def _run(self, sql: str, month: str, metric_id: str, 역할: str):
        """쿼리를 실행하고 무엇을 보냈는지 남긴다.

        기록에는 SQL 원문과 **바인딩한 파라미터 값**을 함께 담는다. SQL 만
        보여 주면 어느 달을 계산한 것인지 알 수 없다.
        """
        value, sample = run_query(self.client, sql, month)
        self.query_log.append(
            {
                "metric_id": metric_id,
                "역할": 역할,
                "month": month,
                "sql": sql,
                "파라미터": {n: str(v) for n, _t, v in query_params(sql, month)},
            }
        )
        return value, sample

    def eval(self, metric_id: str, month: str, seen: frozenset = frozenset()) -> dict:
        key = (metric_id, month)
        if key in self.cache:
            return self.cache[key]
        if metric_id in seen:
            return self._fail(key, f"순환 참조입니다 ({metric_id}).")

        spec = self.specs.get(metric_id)
        if spec is None:
            return self._fail(key, f"카탈로그에 '{metric_id}' 정의가 없습니다.")

        # 유효구간 ─ 밖이면 계산하지 않는다. override 면 계산하되 표시를 남긴다.
        extended = False
        rng = _parse_range(spec.get("유효구간"))
        if rng and not (rng[0] <= month <= rng[1]):
            if not self.override:
                return self._put(
                    key,
                    None,
                    None,
                    ST_OUT_OF_RANGE,
                    f"{month} 이 유효구간 {rng[0]}~{rng[1]} 밖입니다. 계산하지 않았습니다.",
                )
            extended = True

        try:
            value, sample, status, reason = self._dispatch(
                metric_id, spec, month, seen, extended
            )
        except MetricError as e:
            return self._fail(key, str(e))
        except Exception as e:  # 한 지표가 죽어도 나머지는 계속 간다
            return self._fail(key, f"{type(e).__name__}: {e}")

        if extended:
            status = _worst(status, ST_EXTENDED)
            reason = (
                f"유효구간 {rng[0]}~{rng[1]} 밖이지만 사용자가 이번 실행에만 확장을 "
                f"승인해 계산했습니다. {reason}".strip()
            )

        # 최소표본 — 값은 내되 경고를 남긴다 (CLAUDE.md 6절).
        need = _min_sample(spec)
        if need and sample is not None and sample < need and status in (ST_OK, ST_EXTENDED):
            status = _worst(status, ST_SMALL_SAMPLE)
            reason = (f"표본 {sample:,} < 최소 {need:,}. 결론 근거로 쓰지 않습니다. " + reason).strip()

        rec = self._put(key, value, sample, status, reason)
        rec["구간확장"] = extended
        return rec

    # ── 유형별 처리 ──
    def _dispatch(self, metric_id, spec, month, seen, extended=False):
        calc = spec.get("계산") or {}
        seen2 = seen | {metric_id}

        grouping = next((k for k in GROUPING_KEYS if calc.get(k)), None)
        if grouping:
            return (
                None, None, ST_NO_GROUPING,
                f"'{grouping}' 로 나눠 계산하는 지표라 값 하나로 낼 수 없습니다 "
                f"({calc[grouping]}). 그룹별 계산은 아직 지원하지 않습니다.",
            )

        # 기초형 — 원천/집계/조인/조건
        if calc.get("원천"):
            sql = build_sql(calc, self.dataset, self.staging_map, self.table_datasets)
            value, sample = self._run(sql, month, metric_id, "본체")
            if value is None and (sample or 0) == 0:
                return self._empty_match(calc.get("집계"), extended, sample)
            return value, sample, ST_OK, ""

        분자, 분모 = calc.get("분자"), calc.get("분모")

        # 비율형 — 분자·분모가 각각 원천을 가진 블록
        if isinstance(분자, dict) and isinstance(분모, dict):
            n, nsample = self._run(
                build_sql(분자, self.dataset, self.staging_map, self.table_datasets),
                month, metric_id, "분자",
            )
            d, dsample = self._run(
                build_sql(분모, self.dataset, self.staging_map, self.table_datasets),
                month, metric_id, "분모",
            )
            if d is None and (dsample or 0) == 0:
                return (
                    None, dsample, ST_ERROR,
                    "분모 조건에 맞는 행이 0개라 비율을 낼 수 없습니다(0 으로 나눌 수 없음).",
                )
            if d in (None, 0):
                return None, dsample, ST_ERROR, "분모가 0 이거나 없습니다."
            if n is None and (nsample or 0) == 0:
                # 분자가 빈 집합이다. 합계·건수면 0, 그 밖이면 값을 만들지 않는다.
                nv, _, nstatus, nreason = self._empty_match(
                    분자.get("집계"), extended, nsample
                )
                if nv is None:
                    return None, dsample, nstatus, f"분자: {nreason}"
                n = nv
            return (n or 0) / d, dsample, ST_OK, ""

        # 파생형 — 분자·분모가 다른 지표 참조
        if isinstance(분자, str) and isinstance(분모, str):
            nref, dref = _first_ref(분자), _first_ref(분모)
            if not nref or not dref:
                raise MetricError(f"분자·분모에서 참조 지표를 찾지 못했습니다 ({분자!r}).")
            n = self.eval(nref, month, seen2)
            d = self.eval(dref, month, seen2)
            bad = _propagate(n, d)
            if bad:
                return None, d.get("sample_size"), bad[0], bad[1]
            if d["value"] in (None, 0):
                return None, d.get("sample_size"), ST_ERROR, f"분모 {dref} 가 0 이거나 없습니다."
            return n["value"] / d["value"], d.get("sample_size"), ST_OK, ""

        # 변화율형 — 기준지표 + 시차 + 방향
        기준 = calc.get("기준지표")
        if 기준 is not None and calc.get("시차") is not None:
            base = _first_ref(기준) or str(기준).strip()
            lag = int(calc["시차"])
            past_month = _shift_month(month, lag)
            cur = self.eval(base, month, seen2)
            past = self.eval(base, past_month, seen2)
            bad = _propagate(cur, past)
            if bad:
                return None, cur.get("sample_size"), bad[0], bad[1]
            if past["value"] in (None, 0):
                return (
                    None, cur.get("sample_size"), ST_ERROR,
                    f"기준 시점 {past_month} 의 {base} 값이 0 이거나 없습니다.",
                )
            방향 = str(calc.get("방향") or "").strip()
            if 방향 == "감소":
                # (과거 − 현재) / 과거 — 줄어들수록 양수
                v = (past["value"] - cur["value"]) / past["value"]
            else:
                # (현재 − 과거) / 과거 — 늘어날수록 양수
                v = (cur["value"] - past["value"]) / past["value"]
            return v, cur.get("sample_size"), ST_OK, f"{past_month} 대비 ({방향 or '증가'} 기준)"

        raise MetricError(
            f"계산 형태를 알 수 없습니다 (키: {', '.join(calc.keys()) or '없음'})."
        )

    def _empty_match(self, 집계, extended: bool, sample):
        """조건에 맞는 행이 0개일 때 무엇을 돌려줄지 정한다.

        SQL 의 SUM 은 빈 집합에서 NULL 을 준다. 이걸 그대로 두면 **진짜 0 이
        '값 없음(-)' 으로 잘못 표시된다.** 반대로 무조건 0 으로 채우면 원천이
        그 기간을 덮지 않아 행이 없는 경우까지 "0 이었다"고 단정하게 된다.
        둘 다 거짓 보고이므로 두 가지를 갈라서 본다.

        - **유효구간 안**: 원천이 이 기간을 덮는다고 위키가 선언한 구간이다.
          그 안에서 매칭 행이 0개면 "해당 사건이 0건"이 사실이다 → 합계·건수는 0.
        - **유효구간 밖(구간확장)**: 원천이 이 기간을 덮는지 알 수 없다.
          0 인지 데이터가 없는 것인지 구분할 수 없으므로 값을 만들지 않는다.
        - **AVG·MIN·MAX 등**: 빈 집합에서 정의되지 않는다. 0 으로 채우지 않는다.
        """
        fn = _agg_func(집계)
        if extended:
            return (
                None, sample, ST_OK,
                "조건에 맞는 행이 0개입니다. 다만 이 기간은 유효구간 밖이라 원천이 "
                "덮는지 알 수 없어 0 으로 보지 않았습니다.",
            )
        if fn in ZERO_SAFE_AGGS:
            return 0, sample, ST_OK, f"조건에 맞는 행이 0개입니다({fn} 이므로 값 0)."
        return (
            None, sample, ST_OK,
            f"조건에 맞는 행이 0개입니다. {fn} 는 빈 집합에서 정의되지 않아 "
            "0 으로 채우지 않았습니다.",
        )

    # ── 캐시 ──
    def _put(self, key, value, sample, status, reason) -> dict:
        rec = {
            "value": value,
            "sample_size": sample,
            "status": status,
            "이유": reason,
            "구간확장": False,
        }
        self.cache[key] = rec
        return rec

    def _fail(self, key, reason) -> dict:
        return self._put(key, None, None, ST_ERROR, reason)


def _first_ref(text: Any) -> str | None:
    m = _REF_RE.search(str(text or ""))
    return m.group(1).strip() if m else None


def _propagate(*recs: dict) -> tuple[str, str] | None:
    """의존 지표가 성한 값을 내지 못했으면 그 상태를 그대로 물려받는다.

    의존이 '유효구간 밖'인데 부모만 OK 로 내면 없는 값을 지어내는 셈이 된다.
    """
    for r in recs:
        if r["status"] in (ST_ERROR, ST_OUT_OF_RANGE, ST_NO_GROUPING) or r["value"] is None:
            return r["status"], f"의존 지표 상태를 물려받았습니다 — {r['이유']}"
    return None


def calculate(
    metrics_to_run: list[dict],
    period: Any,
    staging_map: dict[str, str],
    client,
    override: bool = False,
    *,
    metrics_catalog: dict | None = None,
    dataset: str | None = None,
    table_datasets: dict[str, str] | None = None,
    query_log: list | None = None,
) -> pd.DataFrame:
    """지표를 월별로 계산해 표로 돌려준다.

    metrics_to_run 은 계산할 지표 목록이다. 각 항목은 카탈로그 명세(metric_id·
    유형·계산·유효구간·최소표본)를 담거나, 최소한 metric_id 를 갖고 있으면 된다.
    judge_metrics() 가 낸 판정 행을 그대로 넘겨도 되고, 그때는 원천·부분갱신을
    함께 싣는다.

    metrics_catalog 를 따로 받는 이유: 파생형의 의존 지표가 metrics_to_run 에
    없을 수 있다. arpu 는 active_customers_contract 에 기대는데, 그 지표는
    업로드 파일과 무관해서 계산 목록에 안 들어온다. 그래도 arpu 를 내려면
    정의가 필요하다.

    override 는 사용자가 게이트에서 승인한 '유효구간 확장'이다. False 면 구간
    밖은 아예 계산하지 않고 '유효구간 밖'으로 남긴다 — 0 으로 채우지 않는다.

    한 지표가 실패해도 나머지는 계속 계산한다. 실패한 것은 '계산오류'로 남는다.
    """
    catalog = (metrics_catalog or {}).get("metrics") or {}
    specs: dict[str, dict] = dict(catalog)
    for m in metrics_to_run:
        mid = m.get("metric_id")
        if mid and ("계산" in m or mid not in specs):
            specs.setdefault(mid, m)
            if "계산" in m:
                specs[mid] = m

    ds = dataset or dataset_ref(client)
    engine = _Engine(specs, ds, staging_map or {}, client, override, table_datasets,
                     query_log=query_log)
    months = _months(period)

    rows = []
    for m in metrics_to_run:
        mid = m.get("metric_id")
        spec = specs.get(mid, m)
        원천 = m.get("원천") or _sources(((spec.get("계산") or {}).get("원천") or ""))
        for month in months:
            rec = engine.eval(mid, month)
            rows.append(
                {
                    "metric_id": mid,
                    "지표명": spec.get("지표명", m.get("지표명", mid)),
                    "유형": spec.get("유형", m.get("유형")),
                    "month": month,
                    "value": rec["value"],
                    "sample_size": rec["sample_size"],
                    "min_sample": _min_sample(spec),
                    "status": rec["status"],
                    "원천": " + ".join(원천) if isinstance(원천, list) else str(원천),
                    "부분갱신": bool(m.get("부분갱신", False)),
                    "이유": rec.get("이유", ""),
                    "구간확장": bool(rec.get("구간확장", False)),
                }
            )

    out = pd.DataFrame(
        rows,
        columns=[
            "metric_id", "지표명", "유형", "month", "value", "sample_size",
            "min_sample", "status", "원천", "부분갱신", "이유", "구간확장",
        ],
    )
    out.attrs["queries"] = engine.query_log
    return out
