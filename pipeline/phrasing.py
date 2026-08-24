"""문장 규칙 — 숫자를 문장으로 바꾸는 자리.

리포트(6단계)와 이메일 초안(7단계)이 **같은 문장**을 쓰도록 규칙을 한곳에 모은다.
두 모듈이 각자 문장을 만들면 같은 지표가 리포트와 메일에서 다른 말로 적히고,
어느 쪽이 맞는지 확인할 방법이 없어진다.

이 모듈이 지키는 것
─────────────────────────────────────────────────────────────────────
1. **사실과 변동만 쓴다.** 값이 얼마인지, 전월 대비 얼마나 변했는지, 임계값을
   넘었는지까지가 범위다. 왜 변했는지·무엇을 해야 하는지는 사람이 쓰는 장
   (리포트 2·5·6장)의 몫이다 (CLAUDE.md 1절).
2. **근거 강도를 문장에 담는다.** 표본이 모자란 값과 충분한 값을 같은 어투로
   쓰면 읽는 사람이 둘을 구분할 수 없다. 그래서 status 마다 문장이 다르다.
3. **모르면 문장을 만들지 않는다.** 값이 없으면 "값 없음", 전월이 없으면
   "비교 불가"라고 적는다. 0 으로 채우지 않는다 (CLAUDE.md 9절).
4. **스스로 만든 문장을 되점검한다.** 규칙을 주석으로만 적어 두면 지켜지는지
   확인할 수 없다. check_forbidden() 이 그 확인을 코드로 한다.

서식은 common 에서 가져온다
─────────────────────────────────────────────────────────────────────
값을 문자열로 찍는 일은 이미 common.format_value() 가 한다. 여기서 다시
f-string 을 짜면 화면과 리포트의 자릿수가 갈라진다. 이 모듈이 하는 일은
**어떤 종류의 값인지 정하고**, 부호·조사·문장 틀을 붙이는 것까지다.
"""

from __future__ import annotations

import re
from typing import Any

import pandas as pd

import common
from pipeline import calculate as calc
from pipeline import compare as cmp_mod

__all__ = [
    "fmt_value", "fmt_change", "describe_metric", "describe_change",
    "check_forbidden", "forbidden_warning",
    "NO_VALUE", "NO_COMPARE", "FORBIDDEN", "FORBIDDEN_CATEGORY",
]

# 값이 없을 때 쓰는 말. "0" 도 "-" 도 아니다 — 계산하지 않았다는 뜻이다.
NO_VALUE = "값 없음"
NO_COMPARE = "전월 자료 없음 — 비교 불가"

# 임계값이 아직 확정되지 않았다는 표시. 이 값이면 문장 끝에 단서를 붙인다.
THRESHOLD_PROVISIONAL = "잠정"


# ── 행 읽기 유틸 ────────────────────────────────────────────────────────
# 계산 결과는 DataFrame(Series) 로도, 저장된 dict 로도 들어온다. 부르는 쪽이
# 매번 타입을 가리지 않도록 여기서 흡수한다.


def _get(row: Any, key: str, default: Any = None) -> Any:
    if row is None:
        return default
    try:
        v = row[key]
    except (KeyError, IndexError, TypeError):
        return default
    return default if v is None else v


def _num(value: Any) -> float | None:
    """숫자로 쓸 수 있는 값만 통과시킨다. NaN 은 값이 없는 것으로 본다."""
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


# ── 조사 ────────────────────────────────────────────────────────────────
# "청구 매출은" 은 맞지만 "사용 기준 활성 사용자 수은" 은 틀리다. 지표명은
# 카탈로그에서 오므로 어떤 글자로 끝날지 코드가 미리 알 수 없다. 조사를 고정
# 문자열로 박으면 화면에 어색한 말이 그대로 나간다 (DESIGN: 이상한 값이
# 보이면 고친다). 그래서 마지막 글자의 받침을 보고 고른다.

# 알파벳으로 끝나는 경우 — 한글 읽기가 받침으로 끝나는 글자만 모은다.
# 엘(l)·엠(m)·엔(n)·알(r)·제트(z). 나머지(에이·비·씨…)는 모음으로 끝난다.
_FINAL_LETTERS = frozenset("lmnrz")

# 숫자로 끝나는 경우 — 영·일·삼·육·칠·팔은 받침이 있고 이·사·오·구는 없다.
_FINAL_DIGITS = frozenset("013678")


def _has_final(word: str) -> bool:
    """마지막 글자에 받침이 있는가. 기호로 끝나면 없는 것으로 본다.

    '%' 는 '퍼센트', 'GB' 는 '지비'로 읽으므로 받침이 없다 — 그래서
    '12.3%로', '20.5 GB로'가 되고 '64,053원으로'와 갈린다.
    """
    ch = next((c for c in reversed(str(word).strip()) if not c.isspace()), "")
    if not ch:
        return True
    if "가" <= ch <= "힣":
        return (ord(ch) - 0xAC00) % 28 != 0
    if ch.isdigit():
        return ch in _FINAL_DIGITS
    if ch.isascii() and ch.isalpha():
        return ch.lower() in _FINAL_LETTERS
    return False


def _particle(word: str, 받침있음: str, 받침없음: str) -> str:
    return 받침있음 if _has_final(word) else 받침없음


# ── 값의 종류 판정 ──────────────────────────────────────────────────────

# 파생형은 유형 표기만으로 단위를 가를 수 없다 (arpu=원, monthly_churn_rate=%).
# spec 이 없을 때만 쓰는 폴백 낱말이다.
_MONEY_WORDS = ("매출", "금액", "비용", "단가", "요금", "원가")
_COUNT_WORDS = ("건수", "고객 수", "사용자 수", "개수")
_RATIO_SUFFIX = ("율", "률")


def _looks_ratio(name: str) -> bool:
    return name.endswith(_RATIO_SUFFIX) or "비율" in name


def _count_unit_from_name(name: str) -> str:
    """개수의 단위. 고객을 세면 '명', 그 밖은 '건'."""
    if "고객" in name:
        return "명"
    if "건" in name:
        return "건"
    return "건"


def _kind_from_name(유형: Any, 지표명: Any) -> tuple[str, str]:
    """카탈로그 없이 유형 표기와 지표명만으로 값의 종류·단위를 고른다.

    **이것은 폴백이다.** 정확한 단위는 common.value_unit() 이 카탈로그의 집계
    대상 컬럼명(`AVG(data_gb)` → GB)에서 유도하며, CLAUDE.md 9절도 지표 지식을
    앱 코드에 적지 말라고 한다. spec 을 넘길 수 있으면 그쪽을 쓴다.
    여기 규칙은 spec 을 구할 수 없는 자리(저장된 CSV 만 읽는 경우 등)를 위한 것이다.

    **판정 순서가 중요하다.** '3개월 데이터 사용량 감소율' 은 이름에
    '데이터 사용량' 이 들어 있지만 값은 % 다. GB 를 먼저 보면 감소율이
    '-7.3 GB' 로 찍힌다. 그래서 비율을 먼저 가린다.
    """
    유형 = str(유형 or "").strip()
    name = str(지표명 or "").strip()

    if 유형 == "비율형" or _looks_ratio(name):
        return "ratio", "%"
    if "데이터 사용량" in name:
        # 위키의 유형 표기는 '금액형'이지만 실제 값은 평균 GB 다. 표기를 그대로
        # 믿으면 20.5GB 가 '21원'으로 나간다 (common.value_unit 의 같은 함정).
        return "money", "GB"
    if 유형.startswith("금액형"):
        return "money", "원"
    if 유형 == "카운트형":
        return "count", _count_unit_from_name(name)
    if any(t in name for t in _MONEY_WORDS):
        return "money", "원"
    if any(t in name for t in _COUNT_WORDS):
        return "count", _count_unit_from_name(name)
    return "raw", ""


def _kind_unit(유형: Any, 지표명: Any, spec: dict | None,
               specs: dict | None) -> tuple[str, str]:
    """spec 이 있으면 카탈로그 기준, 없으면 이름 기준."""
    if spec:
        kind = common.value_kind(spec, specs)
        return kind, common.value_unit(spec, specs, kind)
    return _kind_from_name(유형, 지표명)


# ── 함수 1. 값 ──────────────────────────────────────────────────────────


def fmt_value(value: Any, 유형: Any = None, 지표명: Any = "", *,
              spec: dict | None = None, specs: dict | None = None) -> str:
    """지표 값 하나를 문장에 넣을 수 있는 문자열로 바꾼다.

    왜 이 표현인가
    - **값이 없으면 '값 없음'** 이라고 쓴다. '-' 는 표에서는 통하지만 문장
      안에서는 무엇을 뜻하는지 읽히지 않고, 0 으로 채우면 거짓이 된다
      (CLAUDE.md 9절: '데이터 없음'과 '값이 0'은 다르다).
    - **자릿수는 common.format_value() 에 맡긴다.** 금액은 콤마·정수 + '원',
      비율은 소수 1자리 + '%', 개수는 콤마 + 명/건, GB 는 소수 1자리 + ' GB'.
      화면·리포트·메일이 같은 함수를 쓰므로 세 곳의 자릿수가 갈라지지 않는다.
    - **비율은 0~1 로 저장돼 있어 100 을 곱해 찍는다.** 이 앱의 계산 결과는
      비율을 분수로 담는다(common.format_value 와 같은 규약). 여기서만 다르게
      다루면 같은 값이 화면과 문장에서 다른 숫자로 보인다.
    """
    v = _num(value)
    if v is None:
        return NO_VALUE
    kind, unit = _kind_unit(유형, 지표명, spec, specs)
    return common.format_value(v, kind, unit)


def _signed(value: float, kind: str, unit: str) -> str:
    """변화량에는 언제나 부호를 붙인다.

    '314,819원 증가'처럼 방향을 말로 적으면 문장마다 어미가 달라지고, 표에
    옮길 때 다시 부호로 바꿔야 한다. 부호는 값 자체이므로 해석이 끼어들 여지가
    없다 — 이 모듈이 방향에 이름을 붙이지 않는 이유이기도 하다.
    """
    sign = "+" if value > 0 else "-"
    return sign + common.format_value(abs(value), kind, unit)


def _rate_text(율: float | None) -> str:
    """변화율 괄호. 전월이 0 이면 비율을 만들지 않는다 (0 으로 나누지 않는다)."""
    if 율 is None:
        return "(변화율 산출 불가 — 전월 0)"
    return f"({율:+.2f}%)"


# ── 함수 2. 변화 ────────────────────────────────────────────────────────


def fmt_change(row: Any, *, spec: dict | None = None,
               specs: dict | None = None) -> str:
    """전월 대비 변화를 한 덩어리 문자열로. compare.compare() 의 행을 받는다.

    왜 이 표현인가
    - **절대 변화와 변화율을 함께 쓴다.** '+1.15%' 만 적으면 규모를 알 수 없고,
      '+314,819원' 만 적으면 큰 변화인지 알 수 없다. 둘을 같이 둬야 읽는 사람이
      되묻지 않는다.
    - **비율 지표는 %p 를 앞에 쓴다.** 이탈률이 5%→6% 로 오른 것을 '20% 증가'
      로만 적으면 크기를 오해한다 (compare.py 의 같은 이유).
    - **전월이 없으면 '비교 불가'** 다. 0 으로 채우면 '+100%' 같은 거짓 보고가
      나온다.
    - **변화가 정확히 0 이면 '변화 없음'** 이라고 쓴다. '+0원 (+0.00%)' 은
      계산은 맞지만 사람이 읽기엔 잡음이다.
    """
    유형 = _get(row, "유형")
    지표명 = _get(row, "지표명", "") or ""
    kind, unit = _kind_unit(유형, 지표명, spec, specs)

    상태 = str(_get(row, "비교상태", "") or "")
    절대 = _num(_get(row, "절대변화"))
    율 = _num(_get(row, "상대변화율"))
    pp = _num(_get(row, "퍼센트포인트변화"))

    if 절대 is None or (상태 and 상태 != cmp_mod.CMP_OK):
        return NO_COMPARE
    if 절대 == 0:
        return "변화 없음 (0.00%)"

    if kind == "ratio":
        # 비율 지표인데 %p 가 비어 있으면(카탈로그 없이 계산된 행) 여기서 만든다.
        pp = pp if pp is not None else 절대 * 100
        본체 = f"{pp:+.1f}%p"
    else:
        본체 = _signed(절대, kind, unit)
    return f"{본체} {_rate_text(율)}"


# ── 함수 3. 값 문장 ─────────────────────────────────────────────────────


def describe_metric(row: Any, status: Any = None, *, spec: dict | None = None,
                    specs: dict | None = None) -> str:
    """지표 하나를 근거 강도에 맞는 한 문장으로.

    왜 status 마다 문장이 다른가
    - **표본부족은 값과 함께 '근거로 쓰지 않는다'를 같은 문장에 넣는다.** 값만
      적고 경고를 각주로 빼면, 문장만 인용될 때 경고가 떨어져 나간다. 붙여
      두면 어디로 옮겨 적어도 따라간다 (CLAUDE.md 6절).
    - **구간확장은 '확장 승인'을 괄호로 남긴다.** 정의서 유효구간 밖인데 사용자
      승인으로 계산한 값이다. 승인 사실이 리포트에 남지 않으면 다음 달에 왜
      이 값이 있는지 설명할 수 없다.
    - **유효구간 밖·계산오류는 값을 말하지 않는다.** 계산하지 않았다고만 적는다.
    - 방향(늘었다·줄었다)에도, 크기(크다·작다)에도 이름을 붙이지 않는다.
      해석은 5장에서 사람이 쓴다.
    - `임계값_상태` 가 '잠정'이면 문장 끝에 단서를 붙인다. 임계값이 확정되지
      않은 채 내린 판정을 확정된 것처럼 읽히게 두지 않기 위해서다.
      (이 필드를 채우는 곳은 아직 없다. 값이 없으면 아무것도 붙지 않는다.)
    """
    상태 = str(status if status is not None else _get(row, "status", "") or "").strip()
    지표명 = str(_get(row, "지표명") or _get(row, "metric_id") or "이 지표")
    은 = _particle(지표명, "은", "는")
    값 = fmt_value(_get(row, "value"), _get(row, "유형"), 지표명, spec=spec, specs=specs)

    if 상태 == calc.ST_SMALL_SAMPLE:
        n = _num(_get(row, "sample_size"))
        표본 = f"표본 {int(n):,}건으로" if n is not None else "표본 수를 알 수 없어"
        으로 = _particle(값, "으로", "로")
        문장 = (f"{지표명}{은} {값}{으로} 나타나나 {표본} 기준 미달이어서 "
                "근거로 쓰지 않는다.")
    elif 상태 == calc.ST_EXTENDED:
        문장 = f"{지표명}{은} {값}이다(정의서 유효구간 밖, 확장 승인)."
    elif 상태 == calc.ST_OK:
        문장 = f"{지표명}{은} {값}이다."
    elif 상태 == calc.ST_OUT_OF_RANGE:
        문장 = f"{지표명}{은} 정의서 유효구간 밖이라 계산하지 않았다(값 없음)."
    elif 상태 == calc.ST_ERROR:
        문장 = f"{지표명}{은} 계산하지 못했다(값 없음)."
    else:
        # 모르는 상태를 OK 처럼 적지 않는다. 상태를 그대로 인용한다.
        상태표기 = 상태 or "상태 미상"
        문장 = f"{지표명}{은} '{상태표기}' 상태라 값을 쓰지 않는다."

    if str(_get(row, "임계값_상태", "") or "").strip() == THRESHOLD_PROVISIONAL:
        문장 = f"{문장} (임계값 잠정)"
    return 문장


# ── 함수 4. 변화 문장 ───────────────────────────────────────────────────


def describe_change(row: Any, threshold: float | None = None, *,
                    spec: dict | None = None, specs: dict | None = None) -> str:
    """전월 대비 변동 한 문장. threshold 는 validate.threshold_for() 가 정한 값.

    왜 이 표현인가
    - **임계값을 문장에 같이 적는다.** 임계값이 지표마다 다르므로(정의서의
      `변동임계값`), 같은 −7% 가 어떤 지표에서는 초과이고 어떤 지표에서는
      이내다. 기준을 함께 쓰지 않으면 판정을 확인할 방법이 없다.
    - **'초과했다' 까지만 쓴다.** 임계값을 넘었다는 것은 확인 대상이라는 뜻이지
      나쁘다는 뜻이 아니다. '급증·악화·우려'로 쓰면 검증 결과가 해석으로
      바뀐다 (CLAUDE.md 6절, check_forbidden 이 이 표현들을 잡는다).
    - **방향에 가치를 붙이지 않는다.** 매출 +1.15% 와 이탈률 +1.15% 는 부호가
      같고, 어느 쪽이 좋은 일인지는 업무 지식의 영역이다.
    - **threshold 를 모르면 판정하지 않는다.** 변화만 적는다. 기준 없이
      '초과' 라고 쓰면 근거 없는 판정이 된다.
    """
    지표명 = str(_get(row, "지표명") or _get(row, "metric_id") or "이 지표")
    은 = _particle(지표명, "은", "는")
    변화 = fmt_change(row, spec=spec, specs=specs)

    if 변화 == NO_COMPARE:
        이유 = str(_get(row, "이유", "") or "").strip()
        문장 = f"{지표명}{은} 전월 자료가 없어 비교하지 않았다."
        return f"{문장} ({이유})" if 이유 else 문장

    if threshold is None:
        return f"{지표명}{은} 전월 대비 {변화}."

    율 = _num(_get(row, "상대변화율"))
    if 율 is None:
        return (f"{지표명}{은} 전월 대비 {변화}로, 변화율을 낼 수 없어 "
                f"임계값 {threshold:g}% 판정을 하지 않았다.")
    if abs(율) > threshold:
        return f"{지표명}{은} 전월 대비 {변화}로 임계값 {threshold:g}%를 초과했다."
    return f"{지표명}{은} 전월 대비 {변화}로 임계값 {threshold:g}% 이내다."


# ── 함수 5. 금지 표현 검사 ──────────────────────────────────────────────
#
# 자동 생성 문장이 사실에서 해석·제안으로 미끄러졌는지 코드로 잡는다. 규칙을
# 문서에만 적어 두면 문장을 고칠 때마다 사람이 기억해야 하고, 결국 어긋난다.
#
# **사람이 쓰는 장(리포트 2·5·6장)은 대상이 아니다.** 그 장의 제목 자체가
# '개선 제안' 이다. 검사에는 자동 생성 장만 넘긴다 (report.auto_text()).

FORBIDDEN: tuple[tuple[str, str, str | None], ...] = (
    # 인과 단정 — 앱은 값과 변동만 계산한다. 무엇이 무엇을 일으켰는지 모른다.
    ("인과", "때문", None),
    ("인과", "탓", None),
    ("인과", "원인은", None),
    ("인과", "따라서 ~ 이다", r"따라서[^.\n]{0,40}?이다"),
    # 제안 — 무엇을 할지는 업무 지식이 필요하다 (CLAUDE.md 1절).
    ("제안", "해야", None),
    ("제안", "필요하다", None),
    ("제안", "권장", None),
    ("제안", "제안", None),
    # 완화 — 한계를 적어 놓고 그 한계를 깎는 문장. "큰 영향은 없을 것으로
    # 보인다" 는 영향의 크기를 판정한 말인데, 앱은 그것을 계산하지 않았다.
    # 한계 장(리포트 7장)에서 특히 위험하다 — 읽는 사람이 한계를 넘겨 버린다.
    ("완화", "큰 영향은 없", None),
    ("완화", "무시할 만", None),
    ("완화", "문제되지 않", None),
    ("완화", "충분히 신뢰", None),
    ("완화", "제한적이지만", None),
    # 가치판단 — 방향에 좋고 나쁨을 붙이는 순간 계산 결과가 아니게 된다.
    ("가치판단", "개선", None),
    ("가치판단", "악화", None),
    ("가치판단", "우려", None),
    ("가치판단", "심각", None),
    ("가치판단", "양호", None),
    ("가치판단", "positive", None),
    ("가치판단", "negative", None),
)

FORBIDDEN_CATEGORY: dict[str, str] = {표현: 분류 for 분류, 표현, _ in FORBIDDEN}


def check_forbidden(text: str) -> list[str]:
    """금지 표현을 찾아 목록으로 돌려준다. 없으면 빈 목록.

    왜 이 검사가 있는가
    - 리포트 문장은 늘어나고, 늘어나는 동안 조금씩 해석이 섞인다. '변동이
      컸다' 는 사실이지만 '악화됐다' 는 판단이다. 사람 눈으로만 거르면
      언젠가 놓친다.
    - **막지 않고 알린다.** 걸린 표현이 진짜 문제인지는 문맥을 봐야 알 수
      있으므로, 이 함수는 목록만 돌려주고 판단은 부르는 쪽에 맡긴다.
    - 영문 표현(positive·negative)은 대소문자를 가리지 않는다.
    """
    body = str(text or "")
    hits: list[str] = []
    for _분류, 표현, 패턴 in FORBIDDEN:
        if 패턴 is not None:
            found = re.search(패턴, body) is not None
        elif 표현.isascii():
            found = 표현.lower() in body.lower()
        else:
            found = 표현 in body
        if found and 표현 not in hits:
            hits.append(표현)
    return hits


def forbidden_warning(text: str) -> str | None:
    """검사 결과를 화면·로그에 그대로 쓸 수 있는 한 줄로. 걸린 게 없으면 None.

    분류를 함께 적는다 — '제안' 이 걸렸다는 말만으로는 무엇을 고쳐야 할지
    알 수 없지만, '제안: 필요하다' 면 어느 문장을 볼지 바로 안다.
    """
    hits = check_forbidden(text)
    if not hits:
        return None
    목록 = ", ".join(f"{FORBIDDEN_CATEGORY.get(w, '기타')}: {w}" for w in hits)
    return (f"자동 생성 문장에 금지 표현이 {len(hits)}건 있습니다 — {목록}. "
            "사실과 변동만 서술하도록 문장을 고치세요.")
