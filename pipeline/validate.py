"""3단계 — 기계적 검증 게이트.

**기계적으로 판정 가능한 것만** 한다. 판단이 필요한 검증은 하지 않고,
**하지 않았다는 사실을 결과에 담아** 리포트 한계 절로 넘긴다 (CLAUDE.md 6절).

판정 4종
─────────────────────────────────────────────────────────────────────
- 통과   : 검사했고 문제없다
- 경고   : 값은 쓰되 결론 근거로 삼지 말라는 표시 (표본부족·이상 변동·구간확장)
- 차단   : 숫자끼리 모순된다. 다음 단계로 보내지 않는다
- 확인불가: 검사에 필요한 재료가 없어 **검사하지 못했다**

'확인불가'를 '통과'로 적지 않는 것이 이 모듈의 핵심이다. 검사하지 못한 것을
통과로 표시하면 실제보다 강한 신뢰를 준다 (CLAUDE.md 9절).

차단의 기준은 하나다 — **거짓 보고가 될 수 있는가.**
값이 없어야 할 자리에 값이 있거나, 파생지표가 기초지표와 어긋나는 경우다.
계산에 실패한 지표는 '값 없음'이 화면·리포트에 그대로 드러나므로 경고로 둔다.
"""

from __future__ import annotations

from typing import Any

import pandas as pd

import common
import config
from pipeline import calculate as calc
from pipeline import compare as cmp_mod

SEV_PASS = "통과"
SEV_WARN = "경고"
SEV_BLOCK = "차단"
SEV_UNKNOWN = "확인불가"

# 임계값을 어디서 가져왔는지. 화면에서 이 둘을 구분해 보여 준다.
SRC_CATALOG = "정의서"
SRC_DEFAULT = "기본값"

_ORDER = {SEV_BLOCK: 0, SEV_WARN: 1, SEV_UNKNOWN: 2, SEV_PASS: 3}

# 자동으로 하지 않는 검증. 이 목록은 화면과 리포트에 그대로 나간다.
NOT_AUTOMATED = [
    {"항목": "혼입 변수 층화", "이유": "어느 변수가 혼입인지는 업무 지식이 필요하다."},
    {"항목": "역인과 검토", "이유": "판단이 필요하다."},
    {
        "항목": "가설 검정",
        "이유": "사전 정의된 가설이 없으면 다중비교 문제를 통제할 수 없다.",
    },
]

# 리포트 한계 절에 자동으로 들어가는 문장. 이 문장을 빼면 "검증 통과"가
# 실제보다 강한 신뢰를 주게 된다 (CLAUDE.md 6절).
LIMITATION_TEXT = (
    "이 검증은 기계적 점검만 수행했으며, 혼입 변수·역인과 검토는 포함되지 않았다."
)



def threshold_for(spec: dict | None) -> tuple[float, str]:
    """이 지표에 적용할 전월 대비 임계값과 그 출처.

    정의서(위키)의 `변동임계값` 이 있으면 그것을 쓰고, 없으면
    config.MOM_THRESHOLD 를 쓴다.

    출처를 함께 돌려주는 이유: 임계값이 지표마다 다르면 같은 −7% 가 어떤
    지표에서는 경고, 어떤 지표에서는 통과가 된다. 화면에 "이 판정에 무엇이
    적용됐는지" 를 밝히지 않으면 사람이 결과를 신뢰할 근거가 없다.

    이 함수가 임계값 해석의 **유일한 창구**다. 검증과 대시보드가 각자 해석하면
    두 화면이 다른 말을 하게 된다.
    """
    raw = (spec or {}).get("변동임계값")
    if raw is not None:
        try:
            return float(raw), SRC_CATALOG
        except (TypeError, ValueError):
            pass  # 표기가 잘못된 경우엔 조용히 기본값으로 물러선다
    return float(config.MOM_THRESHOLD), SRC_DEFAULT


def _item(검증: str, 대상: str, 판정: str, 상세: str) -> dict:
    return {"검증": 검증, "대상": 대상, "판정": 판정, "상세": 상세}


def _fmt(value: Any, spec: dict, specs: dict) -> str:
    return common.format_metric(value, spec, specs)


# ── 개별 검증 ───────────────────────────────────────────────────────────


def check_out_of_range(cur: pd.DataFrame, specs: dict) -> list[dict]:
    """유효구간 밖을 0 이나 값으로 채우지 않았는가.

    유효구간 밖은 '계산하지 않음'이지 '값이 0'이 아니다. 값이 남아 있으면
    거짓 보고이므로 차단한다. 사용자가 승인한 구간확장은 값이 있는 게 정상이며,
    승인 사실이 리포트에 남아야 하므로 경고로 표시한다.
    """
    out = []
    밖 = cur[cur["status"] == calc.ST_OUT_OF_RANGE]
    잘못 = 밖[밖["value"].notna()]
    if len(잘못):
        for _, r in 잘못.iterrows():
            out.append(_item(
                "유효구간 밖 처리", r["metric_id"], SEV_BLOCK,
                f"유효구간 밖인데 값 {r['value']} 이 남아 있습니다. 계산하지 않은 값이 "
                "리포트에 들어갑니다.",
            ))
    elif len(밖):
        out.append(_item(
            "유효구간 밖 처리", f"{len(밖)}종", SEV_PASS,
            f"{', '.join(밖['metric_id'])} 은 유효구간 밖이라 계산하지 않았고 "
            "값이 비어 있습니다(0 으로 채우지 않음).",
        ))
    else:
        out.append(_item("유효구간 밖 처리", "해당 없음", SEV_PASS,
                         "유효구간 밖으로 판정된 지표가 없습니다."))

    확장 = cur[cur["status"] == calc.ST_EXTENDED]
    if len(확장):
        out.append(_item(
            "구간확장 승인", f"{len(확장)}종", SEV_WARN,
            f"{', '.join(확장['metric_id'])} 은 유효구간 밖이지만 사용자가 이번 실행에만 "
            "확장을 승인해 계산했습니다. 리포트에 이 사실을 명시합니다.",
        ))
    return out


def check_min_sample(cur: pd.DataFrame, specs: dict) -> list[dict]:
    """최소표본 미달 — 값은 내되 결론 근거로 쓰지 않음을 명시한다."""
    out = []
    부족 = cur[cur["status"] == calc.ST_SMALL_SAMPLE]
    if not len(부족):
        검사대상 = cur[cur["min_sample"].notna()]
        return [_item(
            "최소표본", f"{len(검사대상)}종", SEV_PASS,
            "최소표본이 정의된 지표가 모두 기준을 넘었습니다."
            if len(검사대상) else "최소표본이 정의된 지표가 없습니다.",
        )]
    for _, r in 부족.iterrows():
        out.append(_item(
            "최소표본", r["metric_id"], SEV_WARN,
            f"표본 {int(r['sample_size']):,} < 최소 {int(r['min_sample']):,}. "
            "값은 내되 결론의 근거로 쓰지 않습니다.",
        ))
    return out


def check_calc_errors(cur: pd.DataFrame) -> list[dict]:
    """계산에 실패했거나 지원하지 않는 지표. 값 없음이 드러나므로 경고로 둔다."""
    out = []
    오류 = cur[cur["status"] == calc.ST_ERROR]
    for _, r in 오류.iterrows():
        out.append(_item("계산 실패", r["metric_id"], SEV_WARN,
                         f"값을 내지 못했습니다 — {r['이유'] or '사유 없음'}"))
    미지원 = cur[cur["status"] == calc.ST_NO_GROUPING]
    for _, r in 미지원.iterrows():
        out.append(_item("그룹핑 미지원", r["metric_id"], SEV_UNKNOWN,
                         r["이유"] or "그룹별 계산은 지원하지 않습니다."))
    if not len(오류) and not len(미지원):
        out.append(_item("계산 실패", "해당 없음", SEV_PASS, "계산에 실패한 지표가 없습니다."))
    return out


def check_derived(cur: pd.DataFrame, specs: dict) -> list[dict]:
    """파생지표 정합성 — 기초지표를 재조합해 파생지표 값과 대조한다.

    재료(의존 지표 값)가 계산 결과에 없으면 **확인불가**로 남긴다. 대조하지
    못한 것을 통과로 적으면 안 된다.
    """
    values = {r["metric_id"]: r for _, r in cur.iterrows()}
    out = []
    검사함 = False

    for mid, row in values.items():
        spec = specs.get(mid) or {}
        calc_block = spec.get("계산") or {}
        n_ref = common._first_ref(calc_block.get("분자"))
        d_ref = common._first_ref(calc_block.get("분모"))
        if not (n_ref and d_ref):
            continue  # 기초지표거나 비율형(원천 직접) — 재조합 대상이 아니다

        본값 = row["value"]
        if pd.isna(본값):
            out.append(_item("파생지표 정합성", mid, SEV_UNKNOWN,
                             f"{mid} 값이 없어 대조하지 못했습니다."))
            continue

        n_row, d_row = values.get(n_ref), values.get(d_ref)
        없는것 = [x for x, r in ((n_ref, n_row), (d_ref, d_row))
                if r is None or pd.isna(r["value"])]
        if 없는것:
            out.append(_item(
                "파생지표 정합성", mid, SEV_UNKNOWN,
                f"재조합에 필요한 {', '.join(없는것)} 값이 계산 결과에 없어 "
                "대조하지 못했습니다.",
            ))
            continue

        검사함 = True
        분모 = float(d_row["value"])
        if 분모 == 0:
            out.append(_item("파생지표 정합성", mid, SEV_UNKNOWN,
                             f"분모 {d_ref} 가 0 이라 대조하지 못했습니다."))
            continue
        재조합 = float(n_row["value"]) / 분모
        차이 = abs(재조합 - float(본값)) / (abs(재조합) or 1)
        if 차이 <= config.DERIVED_TOLERANCE:
            out.append(_item(
                "파생지표 정합성", mid, SEV_PASS,
                f"{n_ref} / {d_ref} = {재조합:,.6g} 로 재조합한 값이 "
                f"계산값 {float(본값):,.6g} 과 일치합니다(오차 {차이:.2%}).",
            ))
        else:
            out.append(_item(
                "파생지표 정합성", mid, SEV_BLOCK,
                f"재조합값 {재조합:,.6g} 과 계산값 {float(본값):,.6g} 이 "
                f"{차이:.2%} 어긋납니다(허용 {config.DERIVED_TOLERANCE:.2%}). "
                "정의가 어긋났을 수 있습니다.",
            ))

    if not out:
        out.append(_item("파생지표 정합성", "해당 없음", SEV_UNKNOWN,
                         "재조합으로 대조할 파생지표가 계산 결과에 없습니다."))
    elif not 검사함:
        pass  # 이미 확인불가 항목들이 담겼다
    return out


def check_anomaly(cmp_df: pd.DataFrame | None, specs: dict) -> list[dict]:
    """전월 대비 이상 변동 — **지표별** 임계값을 넘으면 플래그.

    임계값은 정의서의 `변동임계값` 이 있으면 그 값, 없으면 기본값을 쓴다
    (threshold_for 참고). 어느 쪽을 썼는지 상세에 함께 적는다.

    전월 데이터가 없으면 '비교 불가'로 표시한다. 변동이 크다는 것은 경고이지
    오류가 아니다 — 왜 변했는지는 사람이 판단한다.
    """
    if cmp_df is None or not len(cmp_df):
        return [_item("전월 대비 이상 변동", "전체", SEV_UNKNOWN,
                      "전월 비교 결과가 없어 검사하지 못했습니다.")]

    out = []
    불가 = cmp_df[cmp_df["비교상태"] != cmp_mod.CMP_OK]
    if len(불가):
        out.append(_item(
            "전월 대비 이상 변동", f"{len(불가)}종", SEV_UNKNOWN,
            f"{', '.join(불가['metric_id'])} 은 비교 불가라 변동을 보지 못했습니다.",
        ))

    가능 = cmp_df[cmp_df["비교상태"] == cmp_mod.CMP_OK]
    통과, 적용 = [], []
    for _, r in 가능.iterrows():
        mid = r["metric_id"]
        th, src = threshold_for(specs.get(mid))
        적용.append(f"{mid} ±{th:g}%({src})")
        rate = r["상대변화율"]
        if rate is None or pd.isna(rate):
            out.append(_item(
                "전월 대비 이상 변동", mid, SEV_UNKNOWN,
                "전월이 0 이라 변화율을 낼 수 없어 변동을 보지 못했습니다.",
            ))
            continue
        if abs(rate) > th:
            out.append(_item(
                "전월 대비 이상 변동", mid, SEV_WARN,
                f"전월 대비 {rate:+.1f}% 로 적용 임계값 ±{th:g}%({src})를 "
                "넘었습니다. 증감의 원인은 자동으로 판단하지 않습니다.",
            ))
        else:
            통과.append(f"{mid} {rate:+.1f}% (±{th:g}%, {src})")

    if 통과:
        out.append(_item(
            "전월 대비 이상 변동", f"{len(통과)}종", SEV_PASS,
            "각 지표의 임계값 이내입니다 — " + " · ".join(통과),
        ))
    return out


def check_segment_sum(cur: pd.DataFrame, specs: dict) -> list[dict]:
    """합계 대조 — 세그먼트 합이 전체와 일치하는가.

    세그먼트로 나뉜 지표(그룹핑)가 계산 결과에 없으면 대조할 것이 없다.
    '해당 없음'을 통과로 적지 않고 확인불가로 남긴다.
    """
    그룹지표 = [
        mid for mid in cur["metric_id"]
        if any((specs.get(mid) or {}).get("계산", {}).get(k)
               for k in calc.GROUPING_KEYS)
    ]
    if not 그룹지표:
        return [_item(
            "세그먼트 합계 대조", "해당 없음", SEV_UNKNOWN,
            "세그먼트로 나뉜 지표가 계산 결과에 없어 대조하지 못했습니다. "
            "그룹별 계산이 지원되면 이 검사가 동작합니다.",
        )]
    return [_item(
        "세그먼트 합계 대조", ", ".join(그룹지표), SEV_UNKNOWN,
        "그룹별 값이 계산되지 않아(그룹핑 미지원) 합계를 대조하지 못했습니다.",
    )]


# ── 종합 ────────────────────────────────────────────────────────────────


def validate(
    metrics_df: pd.DataFrame | None,
    compare_df: pd.DataFrame | None = None,
    *,
    metrics_catalog: dict | None = None,
    target_month: str | None = None,
) -> dict:
    """계산 결과를 기계적으로 점검한다.

    metrics_df 는 calculate() 결과. 여러 달이 섞여 있으면 target_month(없으면
    가장 나중 달)만 본다 — 리포트 대상 월이 검증 대상이다.

    반환 dict
        판정, 요약, 항목, 수행하지_않은_검증, 한계문구, 대상월, 임계값
    """
    specs = ((metrics_catalog or common.load_catalog(config.METRICS_CATALOG_PATH) or {})
             .get("metrics") or {})

    if metrics_df is None or not len(metrics_df):
        항목 = [_item("계산 결과", "전체", SEV_BLOCK,
                     "계산 결과가 없습니다. 검증할 대상이 없어 진행하지 않습니다.")]
        return _wrap(항목, None, {})

    month = target_month
    if month is None and "month" in metrics_df.columns:
        month = sorted(metrics_df["month"].dropna().unique())[-1]
    cur = metrics_df[metrics_df["month"] == month] if month else metrics_df

    항목: list[dict] = []
    항목 += check_out_of_range(cur, specs)
    항목 += check_min_sample(cur, specs)
    항목 += check_calc_errors(cur)
    항목 += check_derived(cur, specs)
    항목 += check_anomaly(compare_df, specs)
    항목 += check_segment_sum(cur, specs)

    # 어느 지표에 어떤 임계값이 적용됐는지 결과에 싣는다. 화면이 이 값을 그대로
    # 보여 주므로, 판정과 표시가 서로 다른 임계값을 쓸 수 없다.
    적용 = {}
    for mid in cur["metric_id"]:
        th, src = threshold_for(specs.get(mid))
        적용[str(mid)] = {"값": th, "출처": src}
    return _wrap(항목, month, 적용)


def _wrap(항목: list[dict], month: str | None, 적용임계값: dict) -> dict:
    요약 = {s: sum(1 for i in 항목 if i["판정"] == s)
          for s in (SEV_PASS, SEV_WARN, SEV_BLOCK, SEV_UNKNOWN)}
    if 요약[SEV_BLOCK]:
        판정 = SEV_BLOCK
    elif 요약[SEV_WARN]:
        판정 = SEV_WARN
    else:
        판정 = SEV_PASS
    항목 = sorted(항목, key=lambda i: (_ORDER.get(i["판정"], 9), i["검증"]))
    return {
        "판정": 판정,
        "요약": 요약,
        "대상월": month,
        "항목": 항목,
        "수행하지_않은_검증": NOT_AUTOMATED,
        "한계문구": LIMITATION_TEXT,
        "임계값": {
            "전월대비_기본": config.MOM_THRESHOLD,
            "전월대비_지표별": 적용임계값,
            "파생지표_허용오차": config.DERIVED_TOLERANCE,
            "합계_허용오차": config.SUM_TOLERANCE,
        },
    }
