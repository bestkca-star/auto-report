"""6단계 — 리포트 생성 (마크다운).

8장 구조를 만들되, **자동으로 쓸 수 있는 장만 채운다.**
2·5·6장(배경·원인 분석·개선 제안)은 판단이 필요한 글이라 자리표시자만 두고
사람이 쓴다 (CLAUDE.md 1절 "원인 분석·개선 제안 자동 작성"은 하지 않는 것).
1장 요약도 같은 선을 긋는다 — 무엇을 계산했고 무엇이 변했고 검증이 어떤 판정을
냈는지까지는 자동으로 쓰고, "그래서 무엇이 중요한가"는 사람 자리로 비워 둔다.

문장 규칙 — 사실과 변동만 쓴다
─────────────────────────────────────────────────────────────────────
자동 생성 문장에는 아래를 쓰지 않는다.

- **인과 단정**: "때문에", "영향을 주었다", "원인이다"
- **제안**: "해야 한다", "권고한다", "검토가 필요하다"
- **가치판단**: "개선", "악화", "우려", "positive/negative"

`avg_data_usage 가 전월 대비 -7.2%` 는 쓸 수 있지만 `사용량이 악화되었다` 는
쓸 수 없다. 앞은 계산 결과이고 뒤는 해석이다. 해석은 5장에서 사람이 쓴다.

문장을 만드는 규칙은 pipeline/phrasing.py 에 있다. 이 모듈은 문장을 직접
조립하지 않고 phrasing 의 함수를 부른다 — 리포트와 이메일 초안이 같은 문장을
쓰려면 문장 틀이 한 곳에만 있어야 한다.
지켜졌는지는 build_report() 가 마지막에 스스로 확인한다.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

import pandas as pd

import common
import config
from pipeline import calculate as calc
from pipeline import compare as cmp_mod
from pipeline import phrasing
from pipeline import validate as validate_step

TOOL_NAME = "auto-report"

# 금지 표현 목록은 pipeline/phrasing.py 한 곳에만 둔다. 여기에 같은 목록을
# 다시 두면 문장을 만드는 쪽(phrasing)과 검사하는 쪽(report)이 서로 다른
# 기준을 갖게 되고, 어긋나도 알아챌 수 없다.
BANNED_EXPRESSIONS = tuple(표현 for _분류, 표현, _패턴 in phrasing.FORBIDDEN)


# 자체 검사 결과를 리포트 본문에 찍을지. **학습용이라 지금은 True** 다.
# 운영에서는 False 로 두고 로그로만 남긴다 — 받는 사람이 읽을 보고와 개발 메모가
# 한 문서에 섞이면 어디까지가 보고인지 흐려진다.
SHOW_SELF_CHECK = True

# 자체 검사 블록의 시작 표시. 화면(6단계)이 이 블록을 본문과 갈라 내는 데 쓴다.
# 같은 문자열을 두 곳에 적으면 한쪽만 고쳤을 때 조용히 어긋나므로 상수로 둔다.
SELF_CHECK_MARKER = "<!-- 개발용 · 배포 시 report.SHOW_SELF_CHECK = False -->"

# 요약에 쓸 문장 개수. 3 미만이면 요약처럼 보이지 않고, 6 이상이면 표를 다시
# 읽는 것과 다르지 않다.
SUMMARY_MIN = 3
SUMMARY_MAX = 5

# 5장에서 지표 하나당 인용할 인사이트 수. 태그가 겹치는 노트는 쉽게 늘어나므로
# (`이탈분석` 하나로 5종이 걸린다) 끊어 주고, 생략한 개수를 밝힌다.
INSIGHT_CITE_MAX = 3

# 인용할 줄 수. 요약하지 않고 **앞에서부터 자른다** — 문장을 다시 쓰면 원문에
# 없는 뉘앙스가 섞이고, 그 순간 인용이 아니라 앱의 주장이 된다.
INSIGHT_EXCERPT_LINES = 3


def _generated_only(text: str) -> str:
    """자체 검사에 넘길 텍스트 — **인용 줄을 뺀, 앱이 쓴 문장만.**

    5·7장은 위키 노트와 검증 결과를 그대로 인용한다. 남의 문장을 앱 기준으로
    검사하면 매번 걸리는 경고가 쌓이고, 매번 걸리는 경고는 곧 무시된다.
    인용은 출처(노트명)와 함께 붙어 있으므로 앱의 주장으로 읽히지 않는다.

    인용은 마크다운 인용부호(>)로만 표시한다. 표시가 규칙이면 검사도 규칙이 된다
    — 인용을 다른 방식으로 그리기 시작하면 이 함수가 조용히 무력해진다.
    """
    return "\n".join(
        ln for ln in text.splitlines() if not ln.lstrip().startswith(">")
    )


def find_banned_expressions(text: str) -> list[str]:
    """자동 생성 문장에 금지 표현이 섞였는지 확인한다.

    리포트가 사실을 넘어 해석·제안으로 미끄러지는 것을 코드로 잡기 위한
    장치다. 사람이 쓰는 장을 뺀 본문에 대해 검사한다 (auto_text 참고).
    판정 규칙은 phrasing.check_forbidden() 이 갖는다.
    """
    return phrasing.check_forbidden(text)


# ── 표 유틸 ─────────────────────────────────────────────────────────────


def _md_table(headers: list[str], rows: list[list[str]]) -> str:
    if not rows:
        return "_해당 항목이 없습니다._"
    head = "| " + " | ".join(headers) + " |"
    sep = "|" + "|".join(["---"] * len(headers)) + "|"
    body = "\n".join("| " + " | ".join(str(c) for c in r) + " |" for r in rows)
    return "\n".join([head, sep, body])


def _fmt(value: Any, spec: dict, specs: dict) -> str:
    """표 셀에 넣을 지표 값.

    phrasing.fmt_value() 를 통과시킨다 — 표와 문장이 같은 서식을 쓰지 않으면
    "청구 매출은 29,274,472원이다" 라고 써 놓고 표에는 다른 자릿수가 찍힌다.
    값이 없으면 '-' 가 아니라 '값 없음' 이 된다. 표에서도 계산하지 않았다는
    뜻이 읽혀야 한다 (CLAUDE.md 9절).
    """
    return phrasing.fmt_value(value, spec.get("유형"), spec.get("지표명", ""),
                              spec=spec or None, specs=specs)


def _target_rows(ctx: dict) -> pd.DataFrame:
    """리포트 대상 월의 계산 결과만 남긴다."""
    df = ctx.get("metrics")
    if df is None or not len(df):
        return pd.DataFrame()
    month = ctx.get("period")
    return df[df["month"] == month] if month and "month" in df.columns else df


def _cmp_row(ctx: dict, metric_id: str):
    c = ctx.get("comparison")
    if c is None or not len(c):
        return None
    hit = c[c["metric_id"] == metric_id]
    return hit.iloc[0] if len(hit) else None


# ── 문서 머리말 ─────────────────────────────────────────────────────────


def header(ctx: dict) -> str:
    meta = (ctx.get("metrics_catalog") or {}).get("_meta") or {}
    period = ctx.get("period") or "-"
    생성 = ctx.get("생성일시") or datetime.now().isoformat(timespec="seconds")
    표 = _md_table(
        ["항목", "값"],
        [
            ["생성일시", 생성],
            ["대상 기간", period],
            ["생성 도구", TOOL_NAME],
            ["카탈로그 버전", f"{meta.get('생성일시', '-')} (지표 {meta.get('항목수', '-')}종)"],
        ],
    )
    return "\n".join([
        f"# 월간 지표 리포트 — {period}",
        "",
        표,
        "",
        "> 이 문서는 자동 생성되었으며 **2·5·6장은 사람이 작성해야 합니다.**",
        "> 자동 생성된 장은 계산 결과와 검증 결과만 서술하며, 원인·해석·제안을 담지 않습니다.",
    ])


# ── 사람이 쓰는 장 ──────────────────────────────────────────────────────


# 사람이 채울 자리의 표식. manual_sections 가 이 문구를 찾아 원고로 바꾸므로,
# 문구를 두 곳에 적으면 한쪽만 고쳤을 때 치환이 조용히 멈춘다.
PLACEHOLDER_MARK = "은 사람이 작성합니다."


def _placeholder(hint: str, 단위: str = "장") -> str:
    """사람이 채울 자리. 무엇을 적는 자리인지까지 적어 둔다 — 빈 칸만 두면
    다음 달에 왜 비어 있는지 알 수 없다. 1장 안의 소절에도 쓰므로 단위를 받는다."""
    return "\n".join([
        f"> 이 {단위}{PLACEHOLDER_MARK}",
        f"> {hint}",
    ])


def _validation_counts(ctx: dict) -> dict[str, int]:
    """검증 판정 건수. 검증 결과가 없으면 부르는 쪽에서 먼저 걸러 낸다."""
    요약 = (ctx.get("validation") or {}).get("요약") or {}
    등급 = (validate_step.SEV_BLOCK, validate_step.SEV_WARN,
            validate_step.SEV_PASS, validate_step.SEV_UNKNOWN)
    return {k: int(요약.get(k) or 0) for k in 등급}


def section_1_summary(ctx: dict) -> str:
    """1장 — Executive Summary.

    자동으로 쓰는 것은 셋이다.
      · 무엇을 계산했는가 — 기간·지표 수·계산 상태 내역
      · 무엇이 변했는가 — 임계값을 넘은 지표를 문장으로 (describe_change)
      · 검증 상태 — 3단계 판정과 차단·경고 건수

    네 번째 소절 "핵심 시사점"은 **사람 자리**다. 무엇이 중요한지는 값이 아니라
    업무 맥락에서 나온다. 앱이 상위 몇 개를 골라 "핵심"이라고 적으면 그것은
    계산이 아니라 판단인데, 읽는 사람은 계산 결과로 받아들인다.

    4장과 문장이 겹친다 — 요약이므로 의도한 중복이다. 대신 여기서는 **임계값을
    넘은 지표만** 쓰고, 4장은 변동이 큰 순서로 더 넓게 쓴다.
    """
    specs = (ctx.get("metrics_catalog") or {}).get("metrics") or {}
    meta = (ctx.get("metrics_catalog") or {}).get("_meta") or {}
    cur = _target_rows(ctx)
    period = ctx.get("period") or "-"
    전월 = (ctx.get("run_log") or {}).get("전월") or ctx.get("prev_period") or "-"

    조각 = ["## 1. 요약", "", "### 1-1. 무엇을 계산했는가", ""]
    조각.append(
        f"- 대상 기간은 `{period}` 이며, 카탈로그에 등재된 지표 "
        f"`{meta.get('항목수', '-')}`종 중 `{len(cur)}`종을 계산했습니다."
    )
    if len(cur) and "status" in cur.columns:
        내역 = ", ".join(f"{k} {v}종" for k, v in cur["status"].value_counts().items())
        조각.append(f"- 계산 상태 내역은 {내역}입니다.")
    조각.append(f"- 업로드 파일은 `{ctx.get('filename') or '-'}` 입니다.")

    조각 += ["", "### 1-2. 무엇이 변했는가", ""]
    순위 = _change_ranking(ctx)
    넘은 = [d for d in 순위 if d["초과"]]
    if 넘은:
        조각 += [
            f"전월(`{전월}`) 대비 적용 임계값을 넘은 지표는 {len(넘은)}종입니다.",
            "",
        ]
        조각 += [
            f"- {phrasing.describe_change(d['row'], d['th'], spec=d['spec'], specs=specs)}"
            for d in 넘은[:SUMMARY_MAX]
        ]
        if len(넘은) > SUMMARY_MAX:
            조각.append(f"- 나머지 {len(넘은) - SUMMARY_MAX}종은 4-2 절에 있습니다.")
    elif 순위:
        조각.append(
            f"전월(`{전월}`) 대비 적용 임계값을 넘은 지표는 없습니다. "
            "지표별 변동은 4장에 있습니다."
        )
    else:
        조각.append(
            "전월과 비교할 수 있는 지표가 없어 변동을 쓰지 않았습니다. "
            "비교 불가 사유는 4장에 지표별로 적혀 있습니다."
        )

    조각 += ["", "### 1-3. 검증 상태", ""]
    v = ctx.get("validation") or {}
    if v:
        cnt = _validation_counts(ctx)
        조각.append(
            f"- 3단계 기계적 검증 판정은 **{v.get('판정', '-')}** 입니다 — "
            f"차단 {cnt[validate_step.SEV_BLOCK]}건, "
            f"경고 {cnt[validate_step.SEV_WARN]}건, "
            f"통과 {cnt[validate_step.SEV_PASS]}건, "
            f"확인불가 {cnt[validate_step.SEV_UNKNOWN]}건."
        )
        if cnt[validate_step.SEV_BLOCK]:
            조각.append(
                f"- 차단 {cnt[validate_step.SEV_BLOCK]}건이 있습니다. 차단 상태에서는 "
                "4단계 이후로 진행하지 않습니다."
            )
        조각.append(f"- {v.get('한계문구') or validate_step.LIMITATION_TEXT}")
    else:
        조각.append("- 검증 결과가 없어 판정을 쓰지 않았습니다.")

    조각 += [
        "", "### 1-4. 핵심 시사점", "",
        _placeholder(
            "위 세 소절의 사실 중 이번 달에 무엇이 중요한지, 어디를 먼저 볼지 "
            "적습니다. 앱은 값과 변동만 계산하며 중요도를 판정하지 않습니다.",
            단위="소절",
        ),
    ]
    return "\n".join(조각)


def section_2_background(ctx: dict) -> str:
    return "\n".join([
        "## 2. 배경·목적",
        "",
        _placeholder(
            "이 리포트가 답하려는 질문과 이번 달에 확인하려던 것을 적습니다. "
            "질문 정의는 위키 `01_questions/` 에 있으며 앱이 생성하지 않습니다."
        ),
    ])


def _find_insights(spec: dict, insights: dict) -> list[dict]:
    """이 지표와 이어지는 인사이트를 찾는다. **두 경로를 순서대로** 본다.

    1. 정의서 본문의 [[i-XXX]] 링크 — 사람이 정의를 세울 때 직접 건 링크다.
       가장 확실한 연결이므로 먼저 온다.
    2. 지표 tags 와 인사이트 tags 의 교집합 — 링크가 없을 때의 차선책이다.
       겹친다고 관련이 있다는 보장은 없으므로, **몇 개가 왜 겹쳤는지 밝힌다.**
       근거를 감추면 읽는 사람이 이 인용을 얼마나 믿을지 정할 수 없다.

    태그로 찾은 것은 겹친 수가 많은 순으로 둔다. 같으면 id 순 — 실행할 때마다
    순서가 달라지면 같은 입력에 다른 리포트가 나온다 (CLAUDE.md 5-5 재현성).
    """
    out: list[dict] = []
    담음: set[str] = set()

    for iid in spec.get("관련인사이트_본문링크") or []:
        담음.add(iid)
        out.append({
            "id": iid,
            "entry": insights.get(iid),   # None 이면 카탈로그에 없는 링크다
            "경로": "정의서 본문 링크",
            "겹친태그": [],
        })

    지표태그 = set(spec.get("tags") or [])
    후보: list[dict] = []
    for iid, entry in insights.items():
        if iid in 담음:
            continue
        겹침 = sorted(지표태그 & set(entry.get("tags") or []))
        if 겹침:
            후보.append({
                "id": iid,
                "entry": entry,
                "경로": f"tags {len(겹침)}개 겹침 ({', '.join(겹침)})",
                "겹친태그": 겹침,
            })
    후보.sort(key=lambda d: (-len(d["겹친태그"]), d["id"]))
    return out + 후보


def _insight_excerpt(entry: dict) -> tuple[list[str], int, str]:
    """인사이트 결론 절의 (앞 몇 줄, 전체 줄 수, 절 제목).

    줄을 고르지 않고 앞에서부터 자른다. "중요한 줄"을 앱이 고르는 순간 그것은
    인용이 아니라 요약이고, 요약에는 고른 사람의 판단이 들어간다.
    """
    결론 = entry.get("결론") or {}
    줄 = [ln.strip() for ln in str(결론.get("내용") or "").splitlines() if ln.strip()]
    return 줄[:INSIGHT_EXCERPT_LINES], len(줄), str(결론.get("제목") or "-")


def _cite_insight(found: dict) -> list[str]:
    """인사이트 하나를 인용 블록으로. **인용만 하고 결론을 쓰지 않는다.**

    앱이 덧붙이는 것은 어디서 왔는지(노트명)와 어떻게 찾았는지(경로)뿐이다.
    본문은 위키 문장을 그대로 옮긴다 — 그래서 인용문 안에는 "개선" 같은 표현이
    들어 있을 수 있다. 그것은 그 노트를 쓴 사람의 판단이고, 인용 표시와 노트명이
    함께 붙어 있으므로 앱의 주장으로 읽히지 않는다.
    """
    entry = found["entry"]
    if entry is None:
        return [
            f"- `{found['id']}` — 카탈로그에서 찾지 못한 링크입니다. "
            "위키에서 노트명이 바뀌었는지 확인하고 export 를 다시 실행하세요."
        ]

    줄, 전체, 절제목 = _insight_excerpt(entry)
    머리 = (
        f"- **{entry.get('제목') or found['id']}** · "
        f"신뢰도 `{entry.get('confidence') or '-'}` · "
        f"찾은 경로: {found['경로']} · "
        f"노트 `{entry.get('_노트파일') or found['id'] + '.md'}`"
    )
    if not 줄:
        return [머리, f"  > _({절제목} 절을 담지 못했습니다 — 노트를 확인하세요.)_"]

    블록 = [머리] + [f"  > {ln}" for ln in 줄]
    꼬리 = f"  > _({절제목} 절 {전체}줄 중 앞 {len(줄)}줄)_"
    return 블록 + ["  >", 꼬리]


def section_5_cause(ctx: dict) -> str:
    """5장 — 원인 분석. **본문은 사람 자리로 둔다.**

    앱이 하는 일은 근거가 될 만한 위키 노트를 모아 오는 것까지다. 인과는
    판정하지 않는다 (CLAUDE.md 1절·6절). 그래서 자리표시자를 지우지 않고,
    그 아래에 "참고" 소절로 인용만 붙인다.

    변동이 큰 지표(임계값 초과)만 대상으로 한다. 전 지표에 붙이면 목록이 길어져
    사람이 어디를 봐야 할지 흐려지고, 애초에 5장에서 설명해야 할 것은 변동이다.

    인용문은 위키 저자의 문장이라 금지 표현 검사의 대상이 아니다. 남의 문장을
    앱 기준으로 검사하면 매번 걸리는 경고가 쌓이고, 경고는 곧 무시된다. 그래서
    인용은 반드시 인용부호(>)로 그리고, 검사는 _generated_only() 가 그 줄을
    걷어 낸 뒤에 한다 — 이 장에서 앱이 쓴 문장은 그대로 검사한다.
    """
    조각 = [
        "## 5. 원인 분석",
        "",
        _placeholder(
            "4장의 변동이 왜 생겼는지, 아래 관련 분석을 근거로 적습니다. "
            "앱은 값과 변동만 계산하며 인과를 판정하지 않습니다."
        ),
        "",
        "### 참고 — 위키에서 찾은 관련 분석",
        "",
    ]

    insights = (ctx.get("insights_catalog") or {}).get("insights") or {}
    if not insights:
        조각.append(
            "인사이트 카탈로그가 없어 관련 분석을 찾지 못했습니다. "
            "`python catalog/export_catalog.py` 를 실행하면 채워집니다."
        )
        return "\n".join(조각)

    specs = (ctx.get("metrics_catalog") or {}).get("metrics") or {}
    넘은 = [d for d in _change_ranking(ctx) if d["초과"]]
    if not 넘은:
        조각.append(
            "임계값을 넘은 지표가 없어 관련 분석을 찾지 않았습니다. "
            "지표별 변동은 4장에 있습니다."
        )
        return "\n".join(조각)

    조각 += [
        f"임계값을 넘은 지표 {len(넘은)}종에 대해 위키 `04_insights` 에서 관련 "
        "분석을 찾았습니다. **인용일 뿐 원인 판정이 아닙니다** — 아래 노트가 이번 "
        "달의 변동을 설명하는지는 사람이 판단합니다.",
        "",
    ]

    for d in 넘은:
        mid = d["row"]["metric_id"]
        spec = specs.get(mid, {}) or {}
        지표명 = spec.get("지표명", mid)
        찾음 = _find_insights(spec, insights)

        if not 찾음:
            조각 += [f"**{지표명}** `{mid}` — 관련 분석 없음", ""]
            continue

        조각 += [f"**{지표명}** `{mid}`", ""]
        for f in 찾음[:INSIGHT_CITE_MAX]:
            조각 += _cite_insight(f)
        남음 = 찾음[INSIGHT_CITE_MAX:]
        if 남음:
            조각.append(
                f"- 그 밖에 태그가 겹치는 인사이트 {len(남음)}종은 생략했습니다: "
                + ", ".join(f"`{x['id']}`" for x in 남음)
            )
        조각.append("")

    return "\n".join(조각).rstrip()


def section_6_actions(ctx: dict) -> str:
    return "\n".join([
        "## 6. 개선 제안",
        "",
        _placeholder(
            "무엇을 어떤 순서로 할지 적습니다. 임팩트·난이도 평가는 업무 지식이 "
            "필요해 자동화하지 않았습니다."
        ),
    ])


def _quote(lines) -> list[str]:
    """인용 블록. 빈 줄도 '>' 를 붙여 한 덩어리로 유지한다.

    인용 표시를 빠뜨리면 위키 문장이 앱 문장처럼 읽히고, 자체 검사
    (_generated_only)도 그 줄을 앱이 쓴 것으로 보게 된다.
    """
    out = []
    for ln in lines:
        ln = str(ln).rstrip()
        out.append(f"> {ln}" if ln else ">")
    return out


def _limit_range(ctx: dict, cur, specs: dict) -> list[str] | None:
    """7-1 유효구간 — 정의서 구간 밖인데 승인으로 계산한 지표."""
    확장 = cur[cur["status"] == calc.ST_EXTENDED] if len(cur) else cur
    if not len(확장):
        return None
    period = ctx.get("period") or "-"
    rows = [
        [
            (specs.get(r["metric_id"], {}) or {}).get("지표명", r["metric_id"]),
            f"`{r['metric_id']}`",
            (specs.get(r["metric_id"], {}) or {}).get("유효구간", "-"),
        ]
        for _, r in 확장.iterrows()
    ]
    return [
        f"아래 {len(확장)}종은 정의서 유효구간을 넘어선 `{period}` 을 계산한 값입니다. "
        "확장은 이번 실행에만 승인되었으며, 위키 정의서는 변경되지 않았습니다.",
        "",
        _md_table(["지표명", "metric_id", "정의서 유효구간"], rows),
    ]


def _limit_coverage(ctx: dict, cur, specs: dict) -> list[str] | None:
    """7-2 데이터 갱신 범위 — 이번 업로드로 갱신되지 않은 테이블."""
    if "부분갱신" not in cur.columns or not len(cur):
        return None
    부분 = cur[cur["부분갱신"]]
    if not len(부분):
        return None

    업로드 = ctx.get("table_name")
    period = ctx.get("period") or "-"
    cov = ctx.get("coverage") or {}
    미갱신 = sorted({
        t for _, r in 부분.iterrows()
        for t in str(r["원천"]).split(" + ") if t != 업로드
    })
    if not 미갱신:
        return None

    줄 = [
        f"이번 업로드는 `{업로드}` 한 테이블입니다. 아래 테이블은 이번 실행에서 "
        f"갱신되지 않았고, `{period}` 의 변경은 반영되지 않았습니다. 해당 지표는 "
        "갱신되지 않은 테이블과 조인해 계산했습니다.",
        "",
    ]
    for t in 미갱신:
        보유 = {k: v for k, v in (cov.get(t) or {}).items()
                if not str(k).startswith("_")}
        시점 = ", ".join(f"{k} 최대 {v}" for k, v in 보유.items())
        관련 = ", ".join(
            f"`{r['metric_id']}`" for _, r in 부분.iterrows()
            if t in str(r["원천"]).split(" + ")
        )
        상태 = (f"`{t}` 는 {시점} 상태이며" if 시점
                else f"`{t}` 는 보유 시점을 확인하지 못했으며")
        줄.append(f"- {상태}, `{period}` 의 변경은 반영되지 않았습니다. "
                  f"관련 지표: {관련}")
    return 줄


def _limit_not_validated(ctx: dict) -> list[str] | None:
    """7-3 수행하지 않은 검증 — 검증 결과의 목록을 **그대로** 싣는다.

    문구를 다시 쓰지 않는다. 화면에서 본 문장과 리포트의 문장이 다르면 어느
    쪽이 맞는지 확인할 방법이 없다 (CLAUDE.md 7절).
    """
    v = ctx.get("validation") or {}
    목록 = v.get("수행하지_않은_검증") or validate_step.NOT_AUTOMATED
    한계문구 = v.get("한계문구") or validate_step.LIMITATION_TEXT
    if not 목록:
        return None
    줄 = ["3단계 검증이 밝힌 미수행 항목을 그대로 싣습니다.", ""]
    줄 += _quote([한계문구, ""] + [
        f"- **{it.get('항목', '-')}** — {it.get('이유', '-')}" for it in 목록
    ])
    return 줄


def _limit_provisional(ctx: dict, cur, specs: dict) -> list[str] | None:
    """7-4 잠정 기준 — 정의서에 `임계값_상태: 잠정` 으로 선언된 지표.

    선언만 옮기지 않고 정의서 본문의 설명을 함께 인용한다. "잠정"이라는 말만
    보면 왜 잠정인지 알 수 없고, 그러면 읽는 사람이 그 무게를 가늠할 수 없다.
    """
    if not len(cur):
        return None
    대상 = [
        (r["metric_id"], specs.get(r["metric_id"], {}) or {})
        for _, r in cur.iterrows()
        if str((specs.get(r["metric_id"], {}) or {}).get("임계값_상태") or "").strip()
        == phrasing.THRESHOLD_PROVISIONAL
    ]
    if not 대상:
        return None

    줄 = [
        f"아래 {len(대상)}종은 정의서에 `임계값_상태: {phrasing.THRESHOLD_PROVISIONAL}` "
        "으로 선언돼 있습니다. 기준값이 확정되지 않은 상태에서 계산한 값입니다.",
        "",
    ]
    for mid, spec in 대상:
        줄.append(f"**{spec.get('지표명', mid)}** `{mid}`")
        줄.append("")
        본문 = ((spec.get("답할 수 없는 것") or {}).get("내용") or "").splitlines()
        해당 = [ln.strip() for ln in 본문 if "임계값" in ln]
        if 해당:
            줄 += _quote(해당)
            # 인용 블록 바로 뒤에 빈 줄이 없으면 마크다운이 다음 줄까지 인용으로
            # 빨아들인다(lazy continuation). 출처 표시가 인용문 안으로 들어간다.
            줄 += ["", f"— 정의서 `{spec.get('_노트파일', mid + '.md')}` 인용"]
        else:
            줄.append(
                f"정의서 `{spec.get('_노트파일', mid + '.md')}` 본문에서 임계값 "
                "설명을 찾지 못했습니다. 노트를 직접 확인하세요."
            )
        줄.append("")
    return 줄


def _limit_sample(ctx: dict, cur, specs: dict) -> list[str] | None:
    """7-x 표본 — 최소표본 미달로 값을 내되 근거로 쓰지 않는 지표."""
    부족 = cur[cur["status"] == calc.ST_SMALL_SAMPLE] if len(cur) else cur
    if not len(부족):
        return None
    rows = []
    for _, r in 부족.iterrows():
        spec = specs.get(r["metric_id"], {}) or {}
        rows.append([
            spec.get("지표명", r["metric_id"]),
            f"`{r['metric_id']}`",
            f"{int(r['sample_size']):,}" if pd.notna(r["sample_size"]) else "-",
            str(spec.get("최소표본", "-")),
        ])
    return [
        f"아래 {len(부족)}종은 최소표본에 미달합니다. 값은 계산했으나 결론의 "
        "근거로 쓰지 않습니다.",
        "",
        _md_table(["지표명", "metric_id", "표본", "최소표본"], rows),
    ]


def _limit_input_quality(ctx: dict, cur, specs: dict) -> list[str] | None:
    """7-x 입력 데이터 품질 — **들어온 파일 자체의 문제.**

    앞선 소절들은 계산과 검증의 한계를 적는다. 이 소절은 그 앞, **재료의**
    한계다. 행수가 전월보다 줄었거나 값이 비어 있으면 계산은 정상적으로
    끝나지만 결과의 뜻이 달라진다 — 그 사실이 어디에도 적히지 않으면
    "매출이 줄었다" 가 그대로 보고된다.

    전월 파일과의 행수 차이를 함께 적는 이유: 한 달치만 보면 480행이 많은지
    적은지 알 수 없다. 비교 대상이 있어야 이상인지 판단할 수 있다.

    결측이 계산에서 어떻게 처리됐는지도 적는다. SQL 의 SUM 은 NULL 을 0 으로
    치지 않고 **빼고 더한다.** 읽는 사람이 "빈 값은 0으로 들어갔겠지" 라고
    짐작하면 합계를 잘못 이해한다.
    """
    prof = ctx.get("profile") or {}
    파일 = ctx.get("filename") or "업로드 파일"
    행수 = prof.get("행수") if prof.get("행수") is not None else ctx.get("rows")
    결측 = {k: v for k, v in (prof.get("결측") or {}).items() if v}
    전월행수 = ctx.get("prev_rows")
    if 행수 is None and not 결측:
        return None

    줄: list[str] = []
    문장 = f"업로드 파일 `{파일}` 은 {int(행수):,}행입니다." if 행수 is not None else ""
    if 행수 is not None and 전월행수:
        차 = int(행수) - int(전월행수)
        if 차:
            문장 += (f" 전월 파일({int(전월행수):,}행)보다 "
                   f"{abs(차):,}행 {'적습니다' if 차 < 0 else '많습니다'}.")
        else:
            문장 += f" 전월 파일과 행수가 같습니다({int(전월행수):,}행)."
    elif 행수 is not None:
        문장 += " 전월 파일의 행수를 확인하지 못해 비교하지 않았습니다."
    if 문장:
        줄 += [문장, ""]

    if 결측:
        내역 = ", ".join(f"`{k}` {v:,}건" for k, v in sorted(결측.items()))
        합산 = ""
        if 행수 is not None:
            남은 = int(행수) - max(결측.values())
            합산 = f" 집계는 값이 있는 {남은:,}건으로 이루어집니다."
        줄 += [
            f"결측이 있는 컬럼은 {내역} 입니다. SQL 의 SUM·AVG 는 NULL 을 "
            f"0 으로 치지 않고 계산에서 **제외**합니다.{합산}",
            "",
            "값이 비어 있는 것과 값이 0 인 것은 다릅니다. 이 문서의 합계는 "
            "비어 있는 행을 뺀 결과입니다.",
        ]
    else:
        줄.append("결측은 없습니다.")
    return 줄


def _limit_per_metric(ctx: dict, cur, specs: dict) -> list[str] | None:
    """7-5 지표별 한계 — 정의서의 "이 지표로 답할 수 없는 것" 을 계산한 지표에 한해."""
    if not len(cur):
        return None
    줄: list[str] = [
        "각 지표의 정의서에 적힌 «이 지표로 답할 수 없는 것» 을 그대로 옮깁니다. "
        "이번 실행에서 계산한 지표만 싣습니다.",
        "",
    ]
    실림 = 0
    for _, r in cur.iterrows():
        mid = r["metric_id"]
        spec = specs.get(mid, {}) or {}
        블록 = spec.get("답할 수 없는 것") or {}
        내용 = str(블록.get("내용") or "").strip()
        줄.append(f"#### {spec.get('지표명', mid)} `{mid}`")
        줄.append("")
        if 내용:
            줄 += _quote(내용.splitlines())
            실림 += 1
        else:
            줄.append(
                f"정의서 `{spec.get('_노트파일', mid + '.md')}` 에 해당 절이 없습니다. "
                "이 지표의 한계는 확인하지 못했습니다."
            )
        줄.append("")
    return 줄 if 실림 or len(cur) else None


# 7장 소절. (제목, 만드는 함수) 순서대로 놓고, 재료가 없으면 건너뛴다.
LIMIT_SECTIONS = (
    ("유효구간", _limit_range),
    ("데이터 갱신 범위", _limit_coverage),
    ("수행하지 않은 검증", lambda ctx, cur, specs: _limit_not_validated(ctx)),
    ("잠정 기준", _limit_provisional),
    ("표본", _limit_sample),
    # 입력 데이터 품질은 지표별 한계 **앞**에 둔다. 재료의 문제가 먼저 읽혀야
    # 그 뒤의 지표별 한계를 어떤 눈으로 볼지 정해진다.
    ("입력 데이터 품질", _limit_input_quality),
    ("지표별 한계", _limit_per_metric),
)


def section_7_limits(ctx: dict) -> str:
    """7장 — 한계. 재료를 모아 조립하고, **없는 소절은 만들지 않는다.**

    빈 소절을 남기면 "이 항목은 문제없음"으로 읽힌다. 한계 장에서 그 오독은
    특히 위험하다 — 실리지 않은 것은 괜찮다는 뜻이 아니라 해당 사항이 없다는
    뜻이고, 둘은 다르다.

    번호는 **실제로 실린 소절 순서대로** 매긴다. 7-2 가 빠진 채 7-3 이 남아
    있으면 문서가 잘린 것처럼 보인다. 제목이 소절의 정체이고 번호는 위치다.

    한계를 완화하는 문장을 쓰지 않는다. "다만 큰 영향은 없을 것으로 보인다" 는
    영향의 크기를 판정한 문장인데 앱은 그것을 계산하지 않았다.
    phrasing.FORBIDDEN 의 "완화" 항목이 이 규칙을 코드로 지킨다.
    """
    specs = (ctx.get("metrics_catalog") or {}).get("metrics") or {}
    cur = _target_rows(ctx)

    조각 = ["## 7. 한계", ""]
    n = 0
    for 제목, 만들기 in LIMIT_SECTIONS:
        본문 = 만들기(ctx, cur, specs)
        if not 본문:
            continue
        n += 1
        조각 += [f"### 7-{n}. {제목}", ""] + 본문 + [""]

    if n == 0:
        조각.append(
            "이번 실행에서 기록할 한계 재료가 없습니다. 계산 결과와 검증 결과가 "
            "비어 있는지 확인하세요."
        )
    return "\n".join(조각).rstrip()


def section_8_appendix(ctx: dict) -> str:
    """8장 — 다음 프롬프트에서 구현. 지금은 제목만."""
    return "## 8. 부록\n\n_(다음 단계에서 구현)_"


# ── 3장 데이터·방법론 ───────────────────────────────────────────────────


def _definition_summary(spec: dict) -> str:
    """정의서의 계산 블록을 한 줄로 요약한다. 정의를 새로 쓰지 않는다."""
    c = spec.get("계산") or {}
    if c.get("원천"):
        조각 = f"`{c.get('집계', '')}` / 원천 `{c['원천']}`"
        if c.get("조인"):
            조각 += f" / 조인 `{c['조인']}`"
        if c.get("조건"):
            조각 += f" / 조건 `{c['조건']}`"
        return 조각
    분자, 분모 = c.get("분자"), c.get("분모")
    if isinstance(분자, dict) and isinstance(분모, dict):
        return (f"분자 `{분자.get('집계', '')}`(`{분자.get('원천', '')}`) ÷ "
                f"분모 `{분모.get('집계', '')}`(`{분모.get('원천', '')}`)")
    if isinstance(분자, str) and isinstance(분모, str):
        n, d = common._first_ref(분자), common._first_ref(분모)
        return f"분자 `{n}` ÷ 분모 `{d}` (다른 지표를 재조합)"
    if c.get("기준지표") is not None:
        base = common._first_ref(c["기준지표"]) or str(c["기준지표"])
        return f"기준 `{base}` / 시차 {c.get('시차')}개월 / 방향 {c.get('방향', '-')}"
    return "-"


def section_3_method(ctx: dict) -> str:
    specs = (ctx.get("metrics_catalog") or {}).get("metrics") or {}
    meta = (ctx.get("metrics_catalog") or {}).get("_meta") or {}
    cur = _target_rows(ctx)
    run_log = ctx.get("run_log") or {}

    대상 = _md_table(
        ["항목", "값"],
        [
            ["업로드 파일", ctx.get("filename") or "-"],
            ["판정 테이블", ctx.get("table_name") or "-"],
            ["대상 기간", ctx.get("period") or "-"],
            ["파일 행수", f"{int(ctx.get('rows') or 0):,}"],
            ["계산한 지표 수", f"{len(cur)}종"],
        ],
    )

    정의 = _md_table(
        ["지표명", "metric_id", "정의 요약", "기간 단위", "유효구간", "최소표본"],
        [
            [
                (specs.get(r["metric_id"], {}) or {}).get("지표명", r["metric_id"]),
                f"`{r['metric_id']}`",
                _definition_summary(specs.get(r["metric_id"], {}) or {}),
                ((specs.get(r["metric_id"], {}) or {}).get("기간") or {}).get("단위", "-"),
                (specs.get(r["metric_id"], {}) or {}).get("유효구간", "-"),
                (specs.get(r["metric_id"], {}) or {}).get("최소표본", "-"),
            ]
            for _, r in cur.iterrows()
        ],
    )

    부분 = cur[cur["부분갱신"]] if "부분갱신" in cur.columns else pd.DataFrame()
    업로드 = ctx.get("table_name")
    미갱신 = sorted({
        t for _, r in 부분.iterrows()
        for t in str(r["원천"]).split(" + ") if t != 업로드
    }) if len(부분) else []

    조각 = [
        "## 3. 데이터·방법론",
        "",
        "### 3-1. 대상 데이터",
        "",
        대상,
        "",
        "### 3-2. 계산한 지표와 정의",
        "",
        "지표 정의는 위키에서 관리하며, 앱은 아래 정의를 읽어 계산만 수행합니다.",
        "",
        정의,
        "",
        f"카탈로그 생성일시 `{meta.get('생성일시', '-')}` · 카탈로그에 등재된 지표 "
        f"총 `{meta.get('항목수', '-')}`종 중 이번 실행에서 `{len(cur)}`종을 계산했습니다.",
    ]

    조각 += ["", "### 3-3. 부분 갱신", ""]
    if 미갱신:
        cov = ctx.get("coverage") or {}
        rows = []
        for t in 미갱신:
            보유 = cov.get(t) or {}
            시점 = ", ".join(f"{k} 최대 {v}" for k, v in 보유.items()
                           if not str(k).startswith("_")) or "-"
            지표 = ", ".join(
                f"`{r['metric_id']}`" for _, r in 부분.iterrows()
                if t in str(r["원천"]).split(" + ")
            )
            rows.append([f"`{t}`", 시점, 지표])
        조각 += [
            f"이번 업로드는 `{업로드}` 한 테이블입니다. 아래 테이블은 이번 실행에서 "
            "갱신되지 않았으며, 해당 지표는 기존 테이블과 조인해 계산했습니다.",
            "",
            _md_table(["갱신되지 않은 테이블", "보유 시점", "관련 지표"], rows),
        ]
    else:
        조각 += ["이번 실행에서 계산한 지표는 모두 업로드된 테이블만 사용합니다."]

    return "\n".join(조각)


# ── 4장 현황 ────────────────────────────────────────────────────────────


def _change_cells(row, spec: dict, specs: dict) -> tuple[str, str]:
    """(변화, 변화율). 비율 지표는 %p 와 % 를 모두 낸다."""
    if row is None or row["비교상태"] != cmp_mod.CMP_OK:
        return "비교 불가", "-"
    pp = row["퍼센트포인트변화"]
    rate = row["상대변화율"]
    변화 = "-"
    if pp is not None and not pd.isna(pp):
        변화 = f"{pp:+.1f}%p"
    elif row["절대변화"] is not None and not pd.isna(row["절대변화"]):
        d = float(row["절대변화"])
        변화 = ("+" if d > 0 else "") + _fmt(d, spec, specs)
    변화율 = "-" if rate is None or pd.isna(rate) else f"{rate:+.1f}%"
    return 변화, 변화율


def _change_ranking(ctx: dict) -> list[dict]:
    """비교 가능한 지표를 **임계값 초과 먼저, 그다음 변동 큰 순**으로 늘어놓는다.

    왜 이 순서인가 — 리포트를 여는 사람이 가장 먼저 알아야 하는 것은 무엇이
    달라졌는가다. 지표 정의 순서대로 쓰면 안 변한 지표가 앞을 차지한다.
    임계값 초과를 변동률보다 앞세우는 이유는, 초과 여부가 3단계 검증이 내린
    판정이기 때문이다. 변동률 크기만 보면 그 판정이 문장에서 사라진다.

    1장과 4장이 같은 함수를 쓴다. 각자 정렬하면 두 장의 "큰 변동"이 달라진다.
    """
    specs = (ctx.get("metrics_catalog") or {}).get("metrics") or {}
    cmp_df = ctx.get("comparison")
    if cmp_df is None or not len(cmp_df):
        return []

    cur = _target_rows(ctx)
    대상 = set(cur["metric_id"]) if len(cur) else set()

    out = []
    for _, r in cmp_df.iterrows():
        if 대상 and r["metric_id"] not in 대상:
            continue
        if r["비교상태"] != cmp_mod.CMP_OK:
            continue
        rate = r["상대변화율"]
        if rate is None or pd.isna(rate):
            continue  # 전월이 0 이면 변화율이 없다. 순위를 매길 근거가 없다
        spec = specs.get(r["metric_id"], {}) or {}
        th, _src = validate_step.threshold_for(spec)
        out.append({"row": r, "spec": spec, "rate": float(rate), "th": th,
                    "초과": abs(float(rate)) > th})
    out.sort(key=lambda d: (not d["초과"], -abs(d["rate"])))
    return out


def _summary_sentences(ctx: dict) -> list[str]:
    """4장 표 위에 놓을 요약 문장.

    표를 먼저 만나면 사람이 스스로 큰 값을 찾아 읽어야 한다. 이미 계산으로 알고
    있는 순위를 문장으로 먼저 내주는 편이 정확하다 — 눈으로 고르면 자릿수가 큰
    금액 지표만 눈에 들어온다.

    변동을 쓸 수 있는 지표가 3개가 안 되면 값 문장으로 채운다. 비교가 안 된다고
    요약을 비우면 계산은 됐는데 아무것도 나오지 않은 것처럼 보인다.
    """
    specs = (ctx.get("metrics_catalog") or {}).get("metrics") or {}
    순위 = _change_ranking(ctx)
    문장 = [
        phrasing.describe_change(d["row"], d["th"], spec=d["spec"], specs=specs)
        for d in 순위[:SUMMARY_MAX]
    ]
    if len(문장) >= SUMMARY_MIN:
        return 문장

    쓴 = {d["row"]["metric_id"] for d in 순위[:SUMMARY_MAX]}
    for _, r in _target_rows(ctx).iterrows():
        if len(문장) >= SUMMARY_MIN:
            break
        if r["metric_id"] in 쓴:
            continue
        spec = specs.get(r["metric_id"], {}) or {}
        문장.append(phrasing.describe_metric(r, spec=spec or None, specs=specs))
    return 문장


def _summary_note(ctx: dict) -> str:
    """요약 문장 아래 붙는 설명. **실제로 무엇을 골랐는지에 맞춰 갈라 쓴다.**

    비교할 지표가 없어 값 문장으로 채운 경우에도 "변동이 큰 순서로 골랐다"고
    적으면, 문서가 자기 내용과 다른 말을 하게 된다. 화면과 문서의 말이 어긋나는
    것과 같은 문제다 (CLAUDE.md 7절).
    """
    n = len(_change_ranking(ctx))
    if n >= SUMMARY_MIN:
        return ("위 문장은 변동이 큰 순서로 골랐으며, 각 지표에 적용된 임계값을 "
                "넘은 지표를 앞에 두었습니다. 전체 지표는 아래 표에 있습니다.")
    if n:
        return (f"전월과 비교할 수 있는 지표가 {n}종뿐이라, 나머지는 변동 대신 "
                "당월 값을 적었습니다. 전체 지표는 아래 표에 있습니다.")
    return ("전월과 비교할 수 있는 지표가 없어 변동 대신 당월 값을 적었습니다. "
            "전체 지표는 아래 표에 있습니다.")


def section_4_status(ctx: dict) -> str:
    specs = (ctx.get("metrics_catalog") or {}).get("metrics") or {}
    cur = _target_rows(ctx)
    period = ctx.get("period") or "-"
    전월 = (ctx.get("run_log") or {}).get("전월") or ctx.get("prev_period") or "-"

    rows, 큰변동 = [], []
    for _, r in cur.iterrows():
        mid = r["metric_id"]
        spec = specs.get(mid, {}) or {}
        c = _cmp_row(ctx, mid)
        변화, 변화율 = _change_cells(c, spec, specs)
        rows.append([
            spec.get("지표명", mid),
            _fmt(r["value"], spec, specs),
            _fmt(c["전월"], spec, specs) if c is not None else "-",
            변화,
            변화율,
            f"{int(r['sample_size']):,}" if pd.notna(r["sample_size"]) else "-",
            r["status"],
        ])
        if c is not None and c["비교상태"] == cmp_mod.CMP_OK:
            rate = c["상대변화율"]
            th, src = validate_step.threshold_for(spec)
            if rate is not None and not pd.isna(rate) and abs(rate) > th:
                큰변동.append([
                    spec.get("지표명", mid), f"`{mid}`",
                    _fmt(c["전월"], spec, specs), _fmt(c["당월"], spec, specs),
                    변화, 변화율, f"±{th:g}% ({src})",
                ])

    요약 = _summary_sentences(ctx)
    조각 = ["## 4. 현황", ""]
    if 요약:
        조각 += [
            "\n".join(f"- {문장}" for 문장 in 요약),
            "",
            _summary_note(ctx),
            "",
        ]
    조각 += [
        f"### 4-1. 지표별 값 ({period})",
        "",
        _md_table(
            ["지표명", "당월", "전월", "변화", "변화율", "표본", "상태"], rows
        ),
        "",
        f"전월은 `{전월}` 기준이며, 대상 월만 업로드 파일로 계산하고 그 이전은 "
        "기존 테이블로 계산했습니다. 비율 지표의 변화는 퍼센트포인트(%p), "
        "변화율은 상대 변화(%)로 표기했습니다.",
        "",
        "### 4-2. 전월 대비 변동이 큰 지표",
        "",
    ]
    if 큰변동:
        조각 += [
            "아래 지표는 전월 대비 변화율이 각 지표에 적용된 임계값을 넘었습니다. "
            "변동의 배경은 5장에서 사람이 작성합니다.",
            "",
            _md_table(
                ["지표명", "metric_id", "전월", "당월", "변화", "변화율", "적용 임계값"],
                큰변동,
            ),
        ]
    else:
        조각 += [
            f"임계값을 넘은 지표가 없습니다 (기본 ±{config.MOM_THRESHOLD:g}%, "
            "정의서에 `변동임계값`이 있으면 그 값을 적용).",
        ]
    return "\n".join(조각)


# ── 조립 ────────────────────────────────────────────────────────────────

SECTIONS = (
    section_1_summary,
    section_2_background,
    section_3_method,
    section_4_status,
    section_5_cause,
    section_6_actions,
    section_7_limits,
    section_8_appendix,
)

# 자동 생성 문장만 모아 문구를 점검할 때 쓸 장 번호 (1-based).
# 5·7장은 본문이 사람 자리이거나 인용이 섞이지만, 그 장에서 **앱이 쓴 문장**은
# 검사해야 한다. 인용 줄은 _generated_only() 가 걷어 낸다.
# 2·6장은 통째로 사람이 쓰는 자리라 빠진다 — 그 장의 제목 자체가 "개선 제안"이다.
AUTO_SECTIONS = (1, 3, 4, 5, 7)

# **본문을 사람이 쓰는 장.** AUTO_SECTIONS 와 겹칠 수 있다 — 5장은 본문이 사람
# 자리이면서 「참고」 소절은 앱이 쓰므로 양쪽에 다 들어간다. 두 목록은 묻는 것이
# 다르다: AUTO_SECTIONS 는 "검사할 문장이 있는가", 여기는 "사람이 채워야 하는가".
HUMAN_SECTIONS = (2, 5, 6)

_CHAPTER_RE = re.compile(r"^##\s+(\d+)\.\s*(.*)$")


def split_chapters(md: str) -> tuple[str, list[tuple[int, str, str]], str]:
    """리포트 마크다운을 (머리말, [(장번호, 제목, 본문)], 개발용 블록) 으로 쪼갠다.

    화면이 장을 다시 만들지 않고 **저장된 문서를 그대로 쪼개** 보여 주기 위한
    함수다. 화면에서 장을 새로 렌더하면 report.md 와 화면이 갈라질 수 있고,
    그러면 어느 쪽이 실제 산출물인지 알 수 없다 (CLAUDE.md 7절).

    개발용 자체 검사 블록은 8장 뒤에 붙어 있어 그냥 쪼개면 8장 본문에 섞인다.
    보고 내용과 개발 메모가 한 칸에 들어가지 않도록 따로 떼어 돌려준다.
    """
    본문, _, 꼬리 = md.partition(SELF_CHECK_MARKER)
    개발용 = (SELF_CHECK_MARKER + 꼬리).strip() if 꼬리 else ""
    if 개발용:
        본문 = 본문.rstrip().removesuffix("---").rstrip()

    머리: list[str] = []
    장들: list[list] = []
    for line in 본문.splitlines():
        m = _CHAPTER_RE.match(line)
        if m:
            장들.append([int(m.group(1)), m.group(2).strip(), []])
        elif 장들:
            장들[-1][2].append(line)
        else:
            머리.append(line)

    묶음 = [(n, 제목, "\n".join(줄).strip()) for n, 제목, 줄 in 장들]
    return "\n".join(머리).strip(), 묶음, 개발용


def _self_check_block(hits: list[str]) -> str:
    """[개발용] 문구 자체 검사 결과 블록.

    운영에서는 로그로만 남긴다(SHOW_SELF_CHECK=False). 지금 문서에 찍는 이유는
    학습용이라서다 — 어떤 표현이 규칙을 넘었는지 리포트를 열면 바로 보인다.

    이 블록 자체에는 걸린 표현이 그대로 인용되므로, 완성된 문서를 다시 검사하면
    당연히 걸린다. 검사는 **블록을 붙이기 전** 자동 생성 장에 대해서만 하고,
    그중에서도 인용 줄은 _generated_only() 로 걷어 낸다.
    """
    목록 = ", ".join(
        f"{phrasing.FORBIDDEN_CATEGORY.get(w, '기타')}: {w}" for w in hits
    )
    본문 = [
        "---",
        "",
        SELF_CHECK_MARKER,
        f"**[개발용] 문구 자체 검사** — 자동 생성 장"
        f"({'·'.join(str(n) for n in AUTO_SECTIONS)}장)의 인용을 제외한 문장에서 "
        f"금지 표현 {len(hits)}건이 걸렸습니다: {목록}",
        "",
        "> 자동 생성 문장은 사실과 변동만 서술합니다. 위 표현이 남아 있으면 "
        "해당 문장을 고칩니다. 이 블록은 학습용으로 보이게 둔 것이며, "
        "운영에서는 로그로만 남기고 리포트에 싣지 않습니다.",
    ]
    return "\n".join(본문)


def build_report_detail(run_context: dict, *, self_check: bool | None = None,
                        manual: dict | None = None) -> dict:
    """리포트를 만들고 **사람 원고까지 끼워 넣은** 결과를 돌려준다.

    돌려주는 dict
        마크다운  원고가 들어간 최종 문서
        치환됨    원고로 채운 자리 목록      (화면에 emerald 로)
        남음      자리표시자가 남은 자리 목록 (화면에 amber 로)
        경고      원고 파일에 대한 경고 (기간 불일치·오래됨 등, amber)
        원고      manual_sections.load_manual() 의 결과 그대로

    **자체 검사는 원고를 끼우기 전에 한다.** 사람이 쓰는 5·6장에는 원인과 제안이
    들어가는 것이 정상이고, 그것은 앱이 판정할 문장이 아니다. 병합 뒤에 검사하면
    매번 걸리는 경고가 되고, 매번 걸리는 경고는 곧 무시된다.

    manual 을 넘기면 그것을 쓰고, 없으면 대상 기간으로 파일에서 읽는다.

    manual_sections 는 **함수 안에서** import 한다. 그 모듈이 이 모듈의
    PLACEHOLDER_MARK 를 쓰므로, 최상단에서 서로를 부르면 순환 import 가 된다.
    """
    from pipeline import manual_sections

    parts = [header(run_context)]
    for fn in SECTIONS:
        parts.append(fn(run_context))
    md = "\n\n".join(parts) + "\n"

    # parts[0] 은 머리말이므로 장 번호가 그대로 인덱스가 된다.
    본문 = _generated_only("\n".join(parts[i] for i in AUTO_SECTIONS))
    hits = find_banned_expressions(본문)
    보인다 = SHOW_SELF_CHECK if self_check is None else self_check
    if hits and 보인다:
        md += "\n" + _self_check_block(hits) + "\n"

    원고 = manual if manual is not None else manual_sections.load_manual(
        run_context.get("period"))
    병합 = manual_sections.merge_into_report(md, 원고)
    return {
        "마크다운": 병합["마크다운"],
        "치환됨": 병합["치환됨"],
        "남음": 병합["남음"],
        "경고": 원고.get("경고") or [],
        "원고": 원고,
    }


def build_report(run_context: dict, *, self_check: bool | None = None,
                 manual: dict | None = None) -> str:
    """8장 구조 리포트를 마크다운 문자열로 만든다.

    원고까지 끼워 넣은 최종 문서를 돌려준다. 무엇이 채워지고 무엇이 남았는지도
    알아야 하면 build_report_detail() 을 쓴다.

    run_context 키
        filename, table_name, period, rows,
        metrics(DataFrame), comparison(DataFrame), validation(dict),
        metrics_catalog, schema_catalog, insights_catalog, run_log, coverage(선택),
        profile(선택 — 7장 입력 데이터 품질), prev_rows(선택 — 전월 파일 행수)
    """
    return build_report_detail(run_context, self_check=self_check,
                               manual=manual)["마크다운"]


def auto_text(run_context: dict) -> str:
    """자동 생성 장에서 **앱이 쓴 문장만** 이어 붙인다. 문구 점검용.

    build_report() 의 자체 검사와 같은 것을 봐야 한다. 여기서 인용을 남겨 두면
    화면 경고(app.py)와 문서 안의 개발용 블록이 서로 다른 말을 하게 된다.
    """
    return _generated_only(
        "\n".join(SECTIONS[i - 1](run_context) for i in AUTO_SECTIONS)
    )
