"""2단계 — 업로드 파일 판정 (스키마·프로파일·지표 대상).

이 모듈은 순수 함수만 담는다. Streamlit·BigQuery를 부르지 않으므로 화면 없이
검증할 수 있다. 판정 결과를 화면에 붙이는 일은 app.py가 한다.

판정의 대원칙 (CLAUDE.md 5-1, 9절)
─────────────────────────────────────────────────────────────────────
- 추측해서 통과시키지 않는다. 근거가 없으면 "판정 불가"로 남긴다.
- "판정 불가"와 "해당 없음"과 "값이 0"은 서로 다른 상태다. 뭉뚱그리면
  거짓 보고가 된다.
- 비교 기준은 언제나 schema_catalog의 **테이블명**이다. 노트명으로 대조하면
  계산 대상 지표가 0개가 된다 (CLAUDE.md 3절).
"""

from __future__ import annotations

import re
from typing import Any

import pandas as pd

import config

# 상태 문자열. common.STATUS_COLORS 의 키와 맞춰 두면 화면에서 색이 따라온다.
STATUS_CALCULABLE = "계산가능"
STATUS_NEED_RANGE = "유효구간 확장 필요"
STATUS_UNKNOWN_PERIOD = "기간 판정 불가"
STATUS_IRRELEVANT = "이 파일과 무관"
STATUS_NO_COLUMN = "계산불가"

# 기간 컬럼으로 볼 이름 패턴.
# 'month'가 접미사 규칙(*_month)에 걸리지 않아 따로 넣는다 — marketing_spend의
# 기간 컬럼이 실제로 `month` 한 단어다. 빠뜨리면 그 파일은 늘 기간 판정 불가가 된다.
PERIOD_EXACT = ("year_month", "month")
PERIOD_SUFFIXES = ("_date", "_month")

_REF_RE = re.compile(r"\[\[([^\]|#]+)")
_BACKTICK_RE = re.compile(r"`([^`]+)`")
_RANGE_RE = re.compile(r"^\s*(\d{4}-\d{2})\s*~\s*(\d{4}-\d{2})\s*$")


# ── 1. 스키마 판정 ──────────────────────────────────────────────────────


def judge_table(df: pd.DataFrame, schema_catalog: dict) -> dict:
    """업로드 파일이 어느 원천 테이블인지 판정한다.

    왜 이렇게 판정하는가
    - **컬럼명만 보고 순서는 보지 않는다.** 같은 테이블이라도 export 도구에
      따라 컬럼 순서가 바뀐다. 순서를 판정에 넣으면 멀쩡한 파일이 떨어진다
      (CLAUDE.md 5-1).
    - **분모는 카탈로그 테이블의 컬럼 수다.** 업로드 파일 기준으로 나누면,
      컬럼이 한두 개뿐인 파일이 아무 테이블에나 100%로 붙는다. "카탈로그가
      기대하는 컬럼을 얼마나 갖췄는가"가 판정의 질문이다.
    - **MIN_SCHEMA_MATCH 미달이면 판정 불가로 끊는다.** 가장 높은 후보라도
      기준에 못 미치면 이름을 붙이지 않는다. 잘못된 스키마로 계산이 돌아가는
      것보다 2단계에서 멈추는 편이 낫다 (CLAUDE.md 9절).
    - **컬럼명은 공백만 정제하고 대소문자는 구분한다.** 대소문자를 무시하면
      실제로 다른 컬럼을 같다고 판정하게 된다. 다르면 누락·추가 목록에
      그대로 드러나므로 사람이 원인을 볼 수 있다.

    반환 dict
        판정가능, 테이블명, 일치율, 누락컬럼, 추가컬럼, 테이블명_추정,
        이유, 후보 (상위 3개), 업로드컬럼수
    """
    upload_cols = [str(c).strip() for c in df.columns]
    upload_set = set(upload_cols)
    tables = (schema_catalog or {}).get("tables") or {}

    base = {
        "판정가능": False,
        "테이블명": None,
        "일치율": 0.0,
        "누락컬럼": [],
        "추가컬럼": sorted(upload_set),
        "테이블명_추정": None,
        "후보": [],
        "업로드컬럼수": len(upload_cols),
    }

    if not tables:
        return {**base, "이유": "스키마 카탈로그가 비어 있습니다. export를 먼저 실행하세요."}

    scored = []
    for name, info in tables.items():
        cat_cols = [str(c["컬럼명"]).strip() for c in info.get("컬럼", [])]
        cat_set = set(cat_cols)
        if not cat_set:
            continue
        hit = cat_set & upload_set
        ratio = len(hit) / len(cat_set)
        scored.append(
            {
                "테이블명": name,
                "일치율": ratio,
                "누락컬럼": sorted(cat_set - upload_set),
                "추가컬럼": sorted(upload_set - cat_set),
                "테이블명_추정": bool(info.get("테이블명_추정")),
                "카탈로그컬럼수": len(cat_set),
            }
        )

    if not scored:
        return {**base, "이유": "컬럼 목록이 있는 테이블이 카탈로그에 없습니다."}

    # 재현성을 위해 정렬 기준을 완전히 결정적으로 둔다.
    # 일치율 → 추가컬럼이 적은 쪽 → 테이블명 사전순.
    scored.sort(key=lambda r: (-r["일치율"], len(r["추가컬럼"]), r["테이블명"]))
    best = scored[0]
    top = [
        {"테이블명": r["테이블명"], "일치율": round(r["일치율"], 4)} for r in scored[:3]
    ]

    result = {
        "테이블명": best["테이블명"],
        "일치율": round(best["일치율"], 4),
        "누락컬럼": best["누락컬럼"],
        "추가컬럼": best["추가컬럼"],
        "테이블명_추정": best["테이블명_추정"],
        "후보": top,
        "업로드컬럼수": len(upload_cols),
    }

    if best["일치율"] < config.MIN_SCHEMA_MATCH:
        result["판정가능"] = False
        result["테이블명"] = None
        result["이유"] = (
            f"가장 비슷한 후보 '{best['테이블명']}'의 일치율이 "
            f"{best['일치율']:.0%}로 기준 {config.MIN_SCHEMA_MATCH:.0%}에 못 미칩니다. "
            f"누락 {len(best['누락컬럼'])}개 · 추가 {len(best['추가컬럼'])}개. "
            "알려진 스키마의 파일이 아니면 여기서 중단합니다."
        )
        return result

    result["판정가능"] = True
    부족 = f"누락 {len(best['누락컬럼'])}개 · " if best["누락컬럼"] else ""
    result["이유"] = (
        f"'{best['테이블명']}' 컬럼 {best['카탈로그컬럼수']}개 중 "
        f"{best['카탈로그컬럼수'] - len(best['누락컬럼'])}개 일치 "
        f"({best['일치율']:.0%}). {부족}추가 {len(best['추가컬럼'])}개."
    )
    return result


# ── 2. 프로파일 ─────────────────────────────────────────────────────────


def _is_period_column(name: str) -> bool:
    return name in PERIOD_EXACT or name.endswith(PERIOD_SUFFIXES)


def _to_month(value: Any) -> str | None:
    """어떤 기간 값이든 비교용 'YYYY-MM' 으로 줄인다. 못 읽으면 None."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    s = str(value).strip()
    m = re.match(r"^(\d{4})[-/.]?(\d{2})", s)
    if m:
        return f"{m.group(1)}-{m.group(2)}"
    return None


def _column_period(series: pd.Series) -> dict | None:
    """한 컬럼의 기간 범위. 값을 읽지 못하면 None."""
    s = series.dropna()
    if s.empty:
        return None
    months = sorted({m for m in (_to_month(v) for v in s.unique()) if m})
    if not months:
        return None
    return {
        "최소": str(min(s.astype(str))),
        "최대": str(max(s.astype(str))),
        "최소월": months[0],
        "최대월": months[-1],
        "고유월수": len(months),
    }


def profile_data(df: pd.DataFrame, table_info: dict | None = None) -> dict:
    """행수·결측·기간·그레인을 점검한다.

    왜 이렇게 점검하는가
    - **결측은 있는 컬럼만 싣는다.** 0인 컬럼까지 나열하면 진짜 결측이 묻힌다.
    - **기간 컬럼은 이름 패턴으로 찾되, 못 찾으면 못 찾았다고 남긴다.**
      `customer_acquisition`·`marketing_spend`처럼 기간 컬럼이 아예 없는
      테이블이 실제로 있다. 이때 기간을 임의로 만들어내면 뒤의 유효구간
      비교가 통째로 거짓이 된다.
    - **대표 기간 컬럼을 하나 고른다.** year_month → *_month → *_date 순이며,
      같은 순위면 파일의 컬럼 순서를 따른다. 실행마다 같은 값이 나와야 하기
      때문에 임의로 고르지 않는다 (CLAUDE.md 5-5).
    - **그레인 키는 카탈로그의 '연결' 절에서 가져온다.** 앱이 키를 추측하면
      그 규칙이 코드에 쌓인다. 위키에 적힌 연결 키(백틱으로 감싼 이름) 중
      업로드 파일에 실제로 있는 것만 쓰고, 하나도 없으면 customer_id 로
      물러선다. 그것마저 없으면 검사하지 않았다고 남긴다.
    - **키 단독을 먼저 보고, 중복이 있을 때만 기간 컬럼을 붙인다.** 처음부터
      기간을 붙이면 키가 중복된 파일도 조합으로는 유일해 보여서 그레인 위반이
      가려진다. `customers`는 customer_id 만으로 유일하고, `usage_history`는
      customer_id 단독으로 5,500행이 중복이라 year_month 를 함께 봐야 한다 —
      이 차이가 결과에 드러나야 한다.

    반환 dict
        행수, 컬럼수, 결측, 기간, 기간후보, 그레인
    """
    cols = [str(c).strip() for c in df.columns]

    na = df.isna().sum()
    결측 = {str(k).strip(): int(v) for k, v in na.items() if int(v) > 0}

    # ── 기간 ──
    period_cols = [c for c in cols if _is_period_column(c)]
    기간후보 = {}
    for c in period_cols:
        info = _column_period(df[c])
        if info:
            기간후보[c] = info

    def rank(name: str) -> int:
        if name in PERIOD_EXACT:
            return 0
        if name.endswith("_month"):
            return 1
        return 2

    대표 = None
    if 기간후보:
        대표 = sorted(기간후보, key=lambda c: (rank(c), cols.index(c)))[0]

    기간 = None
    if 대표:
        기간 = {"컬럼": 대표, **기간후보[대표]}
        if len(기간후보) > 1:
            기간["비고"] = (
                f"기간 컬럼 {len(기간후보)}개 중 '{대표}'를 기준으로 삼았습니다 "
                f"(그 외: {', '.join(c for c in 기간후보 if c != 대표)})"
            )
    else:
        기간 = {
            "컬럼": None,
            "사유": (
                "기간 컬럼을 찾지 못했습니다 "
                f"(찾는 이름: {', '.join(PERIOD_EXACT)} 또는 *{', *'.join(PERIOD_SUFFIXES)}). "
                "기간을 임의로 정하지 않으므로 유효구간 비교는 판정 불가로 둡니다."
            ),
        }

    # ── 그레인 ──
    그레인 = _check_grain(df, cols, table_info, 대표)

    return {
        "행수": int(len(df)),
        "컬럼수": len(cols),
        "결측": 결측,
        "결측있는컬럼수": len(결측),
        "기간": 기간,
        "기간후보": 기간후보,
        "그레인": 그레인,
    }


def _check_grain(
    df: pd.DataFrame, cols: list[str], table_info: dict | None, period_col: str | None
) -> dict:
    """한 행이 무엇 1개인지 검사한다. 근거가 없으면 검사하지 않았다고 남긴다."""
    링크텍스트 = ((table_info or {}).get("연결") or {}).get("내용", "") or ""
    카탈로그키 = [
        k for k in dict.fromkeys(_BACKTICK_RE.findall(링크텍스트)) if k in cols
    ]

    if 카탈로그키:
        base, 근거 = list(카탈로그키), "카탈로그 '연결' 절의 키"
    elif "customer_id" in cols:
        base, 근거 = ["customer_id"], "customer_id 로 물러섬 (연결 절에서 키를 찾지 못함)"
    else:
        return {
            "검사함": False,
            "키": [],
            "사유": "연결 절에도 customer_id 에도 근거가 없어 그레인을 검사하지 않았습니다.",
        }

    # 키 단독을 먼저 본다. 처음부터 기간 컬럼을 붙이면, 키가 중복된 파일도
    # 조합만으로는 유일해 보여서 그레인 위반이 가려진다.
    dup_base = int(df.duplicated(subset=base).sum())
    if dup_base == 0:
        return {
            "검사함": True,
            "키": base,
            "근거": 근거,
            "중복행수": 0,
            "유일함": True,
            "설명": f"{' + '.join(base)} 만으로 유일합니다 (기간 컬럼 없이도 한 행이 특정됩니다).",
        }

    if not period_col or period_col in base:
        return {
            "검사함": True,
            "키": base,
            "근거": 근거,
            "중복행수": dup_base,
            "유일함": False,
            "설명": (
                f"{' + '.join(base)} 에 중복 {dup_base:,}행이 있고, 함께 볼 기간 컬럼도 "
                "없습니다. 그레인을 다시 보세요."
            ),
        }

    keys = base + [period_col]
    dup = int(df.duplicated(subset=keys).sum())
    return {
        "검사함": True,
        "키": keys,
        "근거": 근거,
        "중복행수": dup,
        "유일함": dup == 0,
        "키단독중복행수": dup_base,
        "설명": (
            f"{' + '.join(base)} 단독으로는 중복 {dup_base:,}행이지만 "
            f"{' + '.join(keys)} 조합은 유일합니다."
            if dup == 0
            else f"{' + '.join(keys)} 조합에도 중복 {dup:,}행이 남습니다. 그레인을 다시 보세요."
        ),
    }


# ── 3. 지표 판정 ────────────────────────────────────────────────────────


def _sources(원천: Any) -> list[str]:
    """원천 문자열을 테이블 목록으로. "a + b" -> ["a", "b"]"""
    return [p.strip() for p in str(원천).split("+") if p.strip()]


def _collect_sources(calc: Any, out: set[str]) -> None:
    """계산 블록 어디에 있든 '원천' 값을 모은다.

    계산 블록의 키 조합이 지표마다 다르다 (원천/집계/조건, 분자·분모 중첩,
    채널별·그룹핑 같은 추가 키). 특정 키 배치를 가정하지 않고 전부 훑는다.
    """
    if isinstance(calc, dict):
        for k, v in calc.items():
            if k == "원천" and isinstance(v, str):
                out.update(_sources(v))
            else:
                _collect_sources(v, out)
    elif isinstance(calc, list):
        for v in calc:
            _collect_sources(v, out)


def _collect_refs(metric: dict) -> list[str]:
    """이 지표가 참조하는 다른 지표 id.

    `의존지표` 필드가 정본이고, 계산 블록의 [[metric_id]] 표기를 보조로 쓴다.
    둘 다 보는 이유는 한쪽만 채워진 노트가 있어도 끊기지 않게 하기 위함이다.
    """
    refs = [str(r).strip() for r in (metric.get("의존지표") or [])]
    calc = metric.get("계산") or {}

    def walk(x):
        if isinstance(x, dict):
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
        elif isinstance(x, str):
            refs.extend(m.strip() for m in _REF_RE.findall(x))

    walk(calc)
    return list(dict.fromkeys(r for r in refs if r))


def _resolve_sources(metric_id: str, metrics: dict, seen: set[str] | None = None) -> set[str]:
    """지표가 실제로 밟는 원천 테이블 전체 (파생형은 참조를 따라 재귀).

    파생형은 자기 `원천`이 없다. `arpu`는 두 참조 지표를 거쳐 결국
    usage_history·customers 를 밟는다. 재귀하지 않으면 파생 지표 5개가 전부
    "이 파일과 무관"으로 떨어진다.
    """
    seen = seen or set()
    if metric_id in seen:
        return set()  # 순환 참조 방어
    seen.add(metric_id)

    metric = metrics.get(metric_id)
    if not metric:
        return set()

    out: set[str] = set()
    _collect_sources(metric.get("계산"), out)
    for ref in _collect_refs(metric):
        out |= _resolve_sources(ref, metrics, seen)
    return out


def _parse_range(text: Any) -> tuple[str, str] | None:
    m = _RANGE_RE.match(str(text or ""))
    return (m.group(1), m.group(2)) if m else None


# ── 컬럼 단위 계산 가능 판정 ────────────────────────────────────────────

# SQL 조각에서 식별자를 뽑는다. `usage_history.data_gb` 처럼 한정된 것도 잡는다.
_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)?")


def _referenced_columns(calc: Any, table: str, known: set[str], out: set[str]) -> None:
    """계산식이 참조하는 `table` 의 컬럼을 모은다.

    보는 곳은 집계·조건·조인 세 곳뿐이다. 산식은 사람이 읽는 설명이라 컬럼이
    아닌 말이 섞여 있어 파싱하지 않는다.

    `table.column` 은 표가 분명하므로 그대로 받고, 한정어 없는 이름은 그
    블록의 원천에 이 테이블이 들어 있고 카탈로그 컬럼 목록에 있는 경우에만
    이 테이블 것으로 본다.
    """
    if isinstance(calc, list):
        for v in calc:
            _referenced_columns(v, table, known, out)
        return
    if not isinstance(calc, dict):
        return

    원천 = calc.get("원천")
    if 원천 and table in _sources(원천):
        text = " ".join(str(calc.get(k) or "") for k in ("집계", "조건", "조인"))
        for tok in _IDENT_RE.findall(text):
            if "." in tok:
                t, c = tok.split(".", 1)
                if t == table:
                    out.add(c)
            elif tok in known:
                out.add(tok)

    for k, v in calc.items():
        if k not in ("집계", "조건", "조인", "원천"):
            _referenced_columns(v, table, known, out)


def _missing_for(
    metric_id: str,
    metrics: dict,
    table: str,
    known: set[str],
    available: set[str],
    seen: set[str] | None = None,
) -> set[str]:
    """이 지표를 계산하려면 필요한데 업로드 파일에 없는 컬럼.

    파생형은 의존 지표를 따라간다 — arpu 자체는 컬럼을 안 쓰지만,
    billed_revenue_active 가 billing_amount 를 쓴다. 의존이 못 돌면 부모도
    못 돈다.
    """
    seen = seen or set()
    if metric_id in seen:
        return set()
    seen.add(metric_id)
    metric = metrics.get(metric_id)
    if not metric:
        return set()

    used: set[str] = set()
    _referenced_columns(metric.get("계산"), table, known, used)
    missing = {c for c in used if c not in available}
    for ref in _collect_refs(metric):
        missing |= _missing_for(ref, metrics, table, known, available, seen)
    return missing



def judge_metrics(
    table_name: str,
    period: dict | None,
    metrics_catalog: dict,
    *,
    available_columns: set[str] | None = None,
    catalog_columns: set[str] | None = None,
) -> list[dict]:
    """업로드된 테이블로 어느 지표를 계산할 수 있는지 판정한다.

    왜 이렇게 판정하는가
    - **비교 기준은 schema_catalog의 테이블명이다.** 지표의 `계산.원천`에는
      `usage_history` 처럼 접두사 없는 테이블명이 들어 있고, 위키 노트명은
      `data_usage_history` 다. 노트명으로 대조하면 계산 대상이 0개가 된다
      (CLAUDE.md 3절). 이 함수는 이미 테이블명으로 정규화된 값을 받는다.
    - **파생형은 참조를 따라간다.** 아래 _resolve_sources 참고.
    - **다른 테이블도 원천에 걸리면 '부분 갱신'으로 표시한다.** 업로드 파일
      하나로 그 지표가 다 갱신되는 게 아니라, 기존 테이블과 조인해야 값이
      나온다는 뜻이다. 이걸 감추면 "계산 완료"가 실제보다 강하게 읽힌다.
    - **기간을 모르면 '기간 판정 불가'다.** 유효구간 밖으로 단정하지도,
      안이라고 통과시키지도 않는다. 판단 근거가 없는 상태를 초록이나 빨강으로
      칠하지 않는다는 규칙(CLAUDE.md 7절)이 여기에도 적용된다.

    period 는 profile_data()가 낸 dict (최소월·최대월을 쓴다) 또는 None.

    available_columns 를 주면 **컬럼 단위로** 계산 가능 여부를 본다. 지표가
    쓰는 컬럼이 업로드 파일에 없으면 '계산불가'로 표시하고 어느 컬럼이 없는지
    이유에 적는다. 파일에 없는 컬럼으로 계산을 시도하면 BigQuery 에서 깨지는데,
    그때 가서 '계산오류'로 뭉뚱그리면 원인이 보이지 않는다.

    반환: 지표별 dict 리스트
        metric_id, 지표명, 유형, 상태, 이유, 부분갱신, 원천, 참조지표,
        유효구간, 업로드기간
    """
    metrics = (metrics_catalog or {}).get("metrics") or {}
    up_min = (period or {}).get("최소월")
    up_max = (period or {}).get("최대월")
    available = set(available_columns) if available_columns is not None else None
    known = set(catalog_columns or set()) | (available or set())

    results = []
    for metric_id, metric in metrics.items():
        sources = _resolve_sources(metric_id, metrics)
        refs = _collect_refs(metric)
        직접원천 = set()
        _collect_sources(metric.get("계산"), 직접원천)

        row = {
            "metric_id": metric_id,
            "지표명": metric.get("지표명", metric_id),
            "유형": metric.get("유형"),
            "원천": sorted(sources),
            "직접원천": sorted(직접원천),
            "참조지표": refs,
            "유효구간": metric.get("유효구간"),
            "업로드기간": f"{up_min} ~ {up_max}" if up_min and up_max else None,
            "부분갱신": False,
        }

        if table_name not in sources:
            results.append(
                {
                    **row,
                    "상태": STATUS_IRRELEVANT,
                    "이유": (
                        f"원천이 {', '.join(sorted(sources)) or '없음'} 이라 "
                        f"'{table_name}' 을 쓰지 않습니다."
                    ),
                }
            )
            continue

        others = sorted(sources - {table_name})
        row["부분갱신"] = bool(others)

        # 컬럼이 없으면 기간을 따질 것도 없다. 먼저 끊는다.
        if available is not None:
            없는컬럼 = sorted(_missing_for(metric_id, metrics, table_name, known, available))
            row["누락컬럼"] = 없는컬럼
            if 없는컬럼:
                results.append(
                    {
                        **row,
                        "상태": STATUS_NO_COLUMN,
                        "이유": (
                            f"필요한 컬럼 {', '.join(없는컬럼)} 이(가) 업로드 파일에 "
                            f"없습니다. 이 지표는 계산하지 않습니다."
                        ),
                    }
                )
                continue
        기타 = (
            f" 다른 원천 {', '.join(others)} 과(와) 조인해야 값이 나옵니다(부분 갱신)."
            if others
            else ""
        )
        경유 = f" {'→'.join([metric_id] + refs)} 경유." if refs else ""

        rng = _parse_range(metric.get("유효구간"))
        if not up_min or not up_max:
            results.append(
                {
                    **row,
                    "상태": STATUS_UNKNOWN_PERIOD,
                    "이유": (
                        "업로드 파일의 기간을 판정하지 못해 유효구간과 대조할 수 "
                        f"없습니다.{기타}"
                    ),
                }
            )
            continue
        if not rng:
            results.append(
                {
                    **row,
                    "상태": STATUS_UNKNOWN_PERIOD,
                    "이유": (
                        f"유효구간 표기 {metric.get('유효구간')!r} 를 읽지 못했습니다. "
                        f"위키 노트를 'YYYY-MM ~ YYYY-MM' 형식으로 맞춰 주세요.{기타}"
                    ),
                }
            )
            continue

        start, end = rng
        if start <= up_min and up_max <= end:
            상태 = STATUS_CALCULABLE
            이유 = f"업로드 기간 {up_min}~{up_max} 이 유효구간 {start}~{end} 안입니다.{경유}{기타}"
        else:
            상태 = STATUS_NEED_RANGE
            밖 = []
            if up_min < start:
                밖.append(f"{up_min} 이 시작 {start} 보다 이릅니다")
            if up_max > end:
                밖.append(f"{up_max} 가 종료 {end} 를 넘습니다")
            이유 = (
                f"업로드 기간 {up_min}~{up_max} 이 유효구간 {start}~{end} 를 벗어납니다 "
                f"({' · '.join(밖)}). 위키에서 유효구간을 넓히기 전에는 "
                f"이 구간을 계산하지 않습니다.{기타}"
            )

        results.append({**row, "상태": 상태, "이유": 이유})

    order = {
        STATUS_CALCULABLE: 0,
        STATUS_NO_COLUMN: 0.5,
        STATUS_NEED_RANGE: 1,
        STATUS_UNKNOWN_PERIOD: 2,
        STATUS_IRRELEVANT: 3,
    }
    results.sort(key=lambda r: (order.get(r["상태"], 9), r["metric_id"]))
    return results
