"""색상 상수·상태 배지·공통 유틸.

DESIGN.md 원칙 1(팔레트 통일)과 CLAUDE.md 7절(상태 색 대응)을 한곳에 모은다.
화면·리포트·이메일이 같은 색을 쓰도록, 색을 쓰는 쪽은 여기서만 가져간다.

streamlit 을 모듈 최상단에서 import 하지 않는다 — 배지 문자열 생성과 CSV 읽기는
순수 함수라, 화면 없이도 검증할 수 있어야 하기 때문이다.
"""

from __future__ import annotations

import html
import io
import json
import re
from pathlib import Path

import pandas as pd

# ── 색 (Tailwind 500) ───────────────────────────────────────────────────
# CLAUDE.md 7절의 대응. 이 표를 바꾸지 않는다.

COLOR_PASS = "#10b981"  # emerald — 통과 / OK
COLOR_WARN = "#f59e0b"  # amber   — 경고 / 표본부족
COLOR_BLOCK = "#f43f5e"  # rose    — 차단 / 검증 실패
COLOR_NONE = "#64748b"  # slate   — 데이터 없음 / 유효구간 밖

# 위 4색은 "판정"의 색이다. 아래 blue 는 판정이 아니라 진행 상태를 나타내며,
# 판정 색과 섞이지 않도록 따로 둔다 (DESIGN.md 원칙 1의 같은 팔레트).
COLOR_ACTIVE = "#3b82f6"  # blue — 진행중

# 차트 계열 색 (Tailwind 500). 상태 4색(emerald·amber·rose·slate)과 **겹치지
# 않는** 색만 고른다 — 선 색이 amber 면 "경고"로, emerald 면 "통과"로 읽힌다.
CHART_SERIES = (
    "#3b82f6",  # blue
    "#8b5cf6",  # violet
    "#06b6d4",  # cyan
    "#ec4899",  # pink
    "#6366f1",  # indigo
    "#14b8a6",  # teal
)

# 상태 문자열 → 색. 같은 뜻의 다른 표기를 여기서 흡수한다.
STATUS_COLORS: dict[str, str] = {
    # 통과
    "통과": COLOR_PASS,
    "OK": COLOR_PASS,
    "완료": COLOR_PASS,
    "정상": COLOR_PASS,
    # 경고
    "경고": COLOR_WARN,
    "표본부족": COLOR_WARN,
    "주의": COLOR_WARN,
    # 차단
    "차단": COLOR_BLOCK,
    "검증 실패": COLOR_BLOCK,
    "실패": COLOR_BLOCK,
    "오류": COLOR_BLOCK,
    # 2단계 판정 (pipeline/profile.py 의 STATUS_* 와 같은 문자열)
    "계산가능": COLOR_PASS,
    "유효구간 확장 필요": COLOR_WARN,
    "계산불가": COLOR_BLOCK,
    "기간 판정 불가": COLOR_NONE,
    "이 파일과 무관": COLOR_NONE,
    # 데이터 없음 — 판단할 근거가 없는 상태. 초록도 빨강도 아니다.
    "데이터 없음": COLOR_NONE,
    "유효구간 밖": COLOR_NONE,
    "판정 불가": COLOR_NONE,
    "비교 불가": COLOR_NONE,
    # 이번 실행으로 갱신되지 않은 참조값. 정상(초록)과 섞이면 안 된다.
    "참조": COLOR_NONE,
    "비교 가능": COLOR_PASS,
    "대기": COLOR_NONE,
    "미구현": COLOR_NONE,
    # 진행 상태 (판정이 아니라 흐름의 위치)
    "진행중": COLOR_ACTIVE,
    "준비됨": COLOR_ACTIVE,
    "확정됨": COLOR_PASS,
}


def status_color(status: str) -> str:
    """상태 문자열의 색. 모르는 상태는 slate 로 둔다 — 초록/빨강으로 칠하면
    '정상' 또는 '문제'로 읽히지만, 실제로는 판단할 근거가 없는 상태다."""
    return STATUS_COLORS.get(str(status).strip(), COLOR_NONE)


def badge_html(status: str, text: str | None = None) -> str:
    """상태 배지 HTML 한 줄. text 를 주면 배지 안 글자를 바꾼다.

    한 줄로 만드는 이유: 들여쓴 HTML 은 Streamlit 마크다운이 코드블록으로
    잡아먹는다.
    """
    color = status_color(status)
    label = text if text is not None else status
    return (
        f'<span style="display:inline-block;padding:2px 10px;border-radius:999px;'
        f"font-size:0.78rem;font-weight:600;line-height:1.6;white-space:nowrap;"
        f'color:{color};background:{color}1f;border:1px solid {color}59;">{label}</span>'
    )


def render_badge(status: str, text: str | None = None) -> None:
    """배지를 화면에 그린다."""
    import streamlit as st

    st.markdown(badge_html(status, text), unsafe_allow_html=True)


def esc(value: object) -> str:
    """표 셀에 넣을 값을 HTML 이스케이프한다."""
    return html.escape(str(value))


def html_table(headers: list[str], rows: list[list[str]],
               row_styles: list[str] | None = None) -> str:
    """CSS를 먹일 수 있는 표를 만든다.

    st.dataframe 은 canvas(glide-data-grid) 라 셀 안에 배지나 색을 넣지 못한다
    (DESIGN.md 1절). 상태 색이 표 안에 들어가야 하므로 HTML 표로 직접 그린다.

    셀 값은 HTML 그대로 들어간다 — 부르는 쪽에서 esc() 로 감싼다.
    row_styles 로 행마다 배경 등을 줄 수 있다 (임계값 초과 행 강조에 쓴다).
    """
    th = "".join(
        f'<th style="text-align:left;padding:7px 10px;border-bottom:2px solid {COLOR_NONE}59;'
        f'font-size:0.82rem;white-space:nowrap;">{h}</th>'
        for h in headers
    )
    tr = "".join(
        f'<tr style="{(row_styles[i] if row_styles and i < len(row_styles) else "")}">'
        + "".join(
            f'<td style="padding:7px 10px;border-bottom:1px solid {COLOR_NONE}26;'
            f'font-size:0.84rem;vertical-align:top;">{c}</td>'
            for c in row
        )
        + "</tr>"
        for i, row in enumerate(rows)
    )
    return (
        '<div style="overflow-x:auto;"><table style="width:100%;border-collapse:collapse;">'
        f"<thead><tr>{th}</tr></thead><tbody>{tr}</tbody></table></div>"
    )


# ── 지표 값 서식 ────────────────────────────────────────────────────────
# 화면·리포트·이메일이 같은 서식을 쓰도록 여기 한 곳에 둔다.

_REF_RE = re.compile(r"\[\[([^\]|#]+)")


def value_kind(spec: dict, specs: dict | None = None, _seen: frozenset = frozenset()) -> str:
    """지표 값이 금액인지 비율인지 개수인지 판정한다.

    유형만으로는 파생형을 가를 수 없다. arpu 도 monthly_churn_rate 도 '파생형'
    이지만 앞은 원, 뒤는 % 다. 그래서 파생형은 무엇을 무엇으로 나눴는지 보고
    정한다 — 금액 / 개수 = 단가(원), 개수 / 개수 = 비율(%).
    시차가 있는 변화율은 언제나 비율이다.
    """
    specs = specs or {}
    유형 = str(spec.get("유형") or "")
    if 유형.startswith("금액형"):
        return "money"
    if 유형 == "비율형":
        return "ratio"
    if 유형 == "카운트형":
        return "count"
    if 유형 == "파생형":
        calc = spec.get("계산") or {}
        if calc.get("시차") is not None:
            return "ratio"
        n, d = _first_ref(calc.get("분자")), _first_ref(calc.get("분모"))
        if not n or not d or n in _seen or d in _seen:
            return "ratio"
        seen2 = _seen | {n, d}
        nk = value_kind(specs[n], specs, seen2) if n in specs else None
        dk = value_kind(specs[d], specs, seen2) if d in specs else None
        if nk == "money" and dk == "count":
            return "money"
        return "ratio"
    return "raw"


def _first_ref(text: object) -> str | None:
    m = _REF_RE.search(str(text or ""))
    return m.group(1).strip() if m else None


def count_unit(spec: dict) -> str:
    """개수의 단위. 고객을 세면 '명', 그 밖은 '건'."""
    calc = spec.get("계산") or {}
    blob = f"{calc.get('집계', '')} {calc.get('원천', '')}"
    return "명" if "customer" in blob else "건"


# 집계 대상 컬럼 이름에서 단위를 읽는다. 지표별로 하드코딩하지 않기 위한 표다.
UNIT_BY_SUFFIX = {"_gb": "GB", "_mb": "MB", "_min": "분", "_sec": "초", "_count": "건"}
MONEY_TOKENS = ("amount", "cost", "revenue", "spend", "price", "fee", "mrr", "billing")


def _agg_column(집계: str) -> str:
    """집계식 안의 대상 컬럼. 'SUM(a.billing_amount)' -> 'billing_amount'."""
    m = re.search(r"\(([^)]*)\)", str(집계 or ""))
    inner = (m.group(1) if m else str(집계 or "")).strip()
    inner = re.sub(r"^\s*DISTINCT\s+", "", inner, flags=re.I)
    return inner.split(".")[-1].strip().lower()


def value_unit(spec: dict, specs: dict | None = None, kind: str | None = None,
               _seen: frozenset = frozenset()) -> str:
    """값의 단위.

    유형이 '금액형'이라고 전부 원이 아니다 — avg_data_usage 는 유형이 금액형인데
    실제 값은 AVG(data_gb), 즉 GB 다. 위키의 유형 표기를 그대로 믿고 '원'을 붙이면
    화면에 20GB 가 '20원'으로 찍힌다. 그래서 단위는 **집계 대상 컬럼 이름**에서
    유도한다. 지표 이름을 코드에 적지 않으면서 틀린 단위를 피하는 방법이다.
    """
    specs = specs or {}
    kind = kind or value_kind(spec, specs)
    if kind == "ratio":
        return "%"
    if kind == "count":
        return count_unit(spec)
    if kind != "money":
        return ""

    calc = spec.get("계산") or {}
    집계 = calc.get("집계")
    if 집계:
        col = _agg_column(집계)
        for suffix, unit in UNIT_BY_SUFFIX.items():
            if col.endswith(suffix):
                return unit
        if any(t in col for t in MONEY_TOKENS):
            return "원"
        return ""
    # 파생형(단가)은 분자의 단위를 물려받는다. arpu = 매출 / 고객수 -> 원
    n = _first_ref(calc.get("분자"))
    if n and n in specs and n not in _seen:
        return value_unit(specs[n], specs, None, _seen | {n})
    return "원"


def format_value(value: object, kind: str, unit: str = "", compact: bool = False) -> str:
    """값 하나를 사람이 읽는 문자열로. 값이 없으면 '-' (0 으로 채우지 않는다).

    compact=True 면 큰 금액을 축약한다 (27,804,305원 -> 27.8백만원).
    카드처럼 폭이 좁은 자리에서만 쓰고, 표·리포트에는 원값을 그대로 쓴다 —
    축약은 자릿수를 잃기 때문이다.

    단위 표기: '원'·'명'·'건'·'%' 는 숫자에 붙이고(한글 관행),
    'GB' 같은 알파벳 단위는 한 칸 띄운다.
    """
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return "-"
    try:
        v = float(value)
    except (TypeError, ValueError):
        return str(value)

    if kind == "ratio":
        return f"{v * 100:.1f}%"
    if kind == "count":
        return f"{round(v):,}{unit}"
    if kind == "money":
        if unit == "원":
            if compact and abs(v) >= 1_000_000:
                return f"{v / 1_000_000:,.1f}백만원"
            return f"{round(v):,}원"
        if not unit:
            return f"{v:,.1f}"
        return f"{v:,.1f} {unit}" if unit.isascii() else f"{v:,.1f}{unit}"
    return f"{v:,.2f}"


def format_metric(value: object, spec: dict, specs: dict | None = None,
                  compact: bool = False) -> str:
    """지표 명세를 보고 알아서 서식을 고른다."""
    kind = value_kind(spec, specs)
    return format_value(value, kind, value_unit(spec, specs, kind), compact=compact)


# ── 공통 유틸 ───────────────────────────────────────────────────────────


def format_kb(num_bytes: int) -> str:
    """바이트 → KB 표기."""
    return f"{num_bytes / 1024:,.1f} KB"


CSV_ENCODINGS = ("utf-8-sig", "cp949")


def read_csv_with_fallback(data: bytes) -> tuple[pd.DataFrame, str]:
    """CSV 바이트를 읽는다. utf-8-sig 먼저, 실패하면 cp949.

    반환값에 실제로 성공한 인코딩을 함께 돌려준다 — 무엇으로 읽었는지
    화면에 표시해야 나중에 글자가 깨졌을 때 원인을 찾을 수 있다.
    둘 다 실패하면 마지막 예외를 그대로 올린다.
    """
    last: Exception | None = None
    for enc in CSV_ENCODINGS:
        try:
            df = pd.read_csv(io.BytesIO(data), encoding=enc)
            return df, enc
        except (UnicodeDecodeError, LookupError) as e:
            last = e
            continue
    raise ValueError(
        f"CSV 를 {' · '.join(CSV_ENCODINGS)} 로 읽지 못했습니다 — {last}"
    ) from last


def load_catalog(path: Path) -> dict | None:
    """카탈로그 JSON 을 읽는다. 파일이 없으면 None (추측해서 채우지 않는다)."""
    if not Path(path).exists():
        return None
    return json.loads(Path(path).read_text(encoding="utf-8"))
