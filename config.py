"""auto-report 설정값.

이 파일은 앱이 읽는 유일한 설정 원천이다. 지표 정의는 여기 쓰지 않는다
(정의는 위키에서만 고치고 catalog/*.json 으로 export 한다 — CLAUDE.md 3절).

────────────────────────────────────────────────────────────────────────
위키 경로를 직접 지정하려면
────────────────────────────────────────────────────────────────────────
WIKI_PATH 는 이 폴더의 형제 폴더 중 `06_metrics` 를 가진 것을 자동으로 찾는다.
위키가 다른 곳에 있거나 형제 폴더가 여럿이라 잘못 잡히면, 아래
`WIKI_PATH_OVERRIDE` 에 절대경로를 직접 적는다. 적으면 자동 탐지보다 우선한다.

    WIKI_PATH_OVERRIDE = r"C:\\path\\to\\my-wiki-02"

찾지 못하면 WIKI_PATH 는 None 이 되고, 카탈로그 export 를 실행할 때
WIKI_PATH_WARNING 문구가 표시된다. 앱 본체(2단계 이후)는 위키가 아니라
catalog/*.json 만 읽으므로, 카탈로그가 이미 있으면 위키 없이도 동작한다.
"""

from pathlib import Path

# ── 위키 경로 ────────────────────────────────────────────────────────────

# 자동 탐지가 틀리면 여기에 절대경로를 직접 적는다 (None 이면 자동 탐지).
WIKI_PATH_OVERRIDE = None

# 위키인지 판정하는 기준 폴더. 지표 명세가 여기 있다.
WIKI_MARKER_DIR = "06_metrics"

APP_DIR = Path(__file__).resolve().parent


def _find_wiki() -> Path | None:
    """이 폴더의 형제 폴더 중 06_metrics 를 가진 것을 찾는다.

    후보가 없으면 None. 여러 개면 이름 순 첫 번째를 쓰되, 그 사실은
    describe_wiki_path() 로 확인할 수 있다.
    """
    if WIKI_PATH_OVERRIDE:
        return Path(WIKI_PATH_OVERRIDE).resolve()
    return next(iter(_wiki_candidates()), None)


def _wiki_candidates() -> list[Path]:
    """형제 폴더 중 위키 조건을 만족하는 것 전부 (이름 순)."""
    parent = APP_DIR.parent
    try:
        siblings = sorted(p for p in parent.iterdir() if p.is_dir())
    except OSError:
        return []
    return [
        p.resolve()
        for p in siblings
        if p.resolve() != APP_DIR and (p / WIKI_MARKER_DIR).is_dir()
    ]


WIKI_PATH: Path | None = _find_wiki()

WIKI_PATH_WARNING = (
    "위키 경로를 직접 지정하세요. "
    f"'{APP_DIR.parent}' 의 형제 폴더 중 '{WIKI_MARKER_DIR}' 를 가진 폴더를 찾지 못했습니다. "
    "config.py 의 WIKI_PATH_OVERRIDE 에 위키 절대경로를 적으면 됩니다."
)


def describe_wiki_path() -> str:
    """위키 경로를 어떻게 정했는지 사람이 읽을 한 줄. 화면·로그에 그대로 쓴다.

    조용히 추측하지 않는다 — 자동 탐지로 잡았으면 그렇다고 밝힌다.
    """
    if WIKI_PATH is None:
        return WIKI_PATH_WARNING
    if WIKI_PATH_OVERRIDE:
        return f"위키 경로(직접 지정): {WIKI_PATH}"
    others = [p for p in _wiki_candidates() if p != WIKI_PATH]
    tail = f" (후보 {len(others) + 1}개 중 첫 번째)" if others else ""
    return f"위키 경로(자동 탐지): {WIKI_PATH}{tail}"


# ── BigQuery ────────────────────────────────────────────────────────────

# None 이면 ADC(gcloud auth application-default login) 기본 프로젝트를 쓴다.
# 이 앱은 **개인 학습용** 프로젝트를 쓴다. 업무용(tsa-data-work)과 혼동하지 않는다.
BQ_PROJECT: str | None = "skilful-gantry-491911-h5"

# 스테이징 테이블을 만들 데이터셋. 원천 테이블은 데이터셋이 제각각이라
# (usage_history 는 data_usage_history, customers 는 data_customers 에 있다)
# 위치를 코드에 적지 않고 BigQuery 에 물어본다 — calculate.discover_table_datasets().
BQ_DATASET = "project1_day1"

# 업로드 파일을 담는 스테이징 테이블 접두사.
# CREATE OR REPLACE TABLE 로만 만든다 (DML 금지 — CLAUDE.md 5-2).
STAGING_PREFIX = "staging_"


# ── 이메일 (7단계 초안용 예시값 — 실제 주소를 쓰지 않는다) ──────────────────

EMAIL_TO = ["report-recipient@example.com"]
EMAIL_FROM = "auto-report@example.com"
EMAIL_SUBJECT_PREFIX = "[월간리포트]"


# ── 판정 기준 ────────────────────────────────────────────────────────────

# 업로드 파일이 카탈로그의 어느 테이블과 같은 스키마인지 볼 때, 이 비율 미만이면
# 일치로 보지 않는다 (컬럼 순서는 보지 않음 — CLAUDE.md 5-1).
MIN_SCHEMA_MATCH = 0.8


# ── 3단계 검증 임계값 (CLAUDE.md 6절) ──────────────────────────────────

# 전월 대비 상대변화율의 절대값이 이 값(%)을 넘으면 "이상 변동"으로 플래그한다.
# 플래그는 경고이지 오류가 아니다 — 왜 변했는지는 사람이 판단한다.
#
# 이것은 **기본값**이다. 지표 정의서(위키)에 `변동임계값` 이 있으면 그 값이
# 우선한다 — 지표마다 정상적인 변동 폭이 다르기 때문이다. 계약 기반 활성 고객
# 수는 1% 만 움직여도 확인 대상이지만, 데이터 사용량은 계절 변동이 커서 5% 로
# 잡으면 경고가 과다해진다.
#
# 해석 규칙은 validate.threshold_for() 한 곳에만 둔다. 검증과 대시보드가 서로
# 다른 임계값을 쓰면 같은 지표를 두고 화면끼리 다른 말을 하게 된다.
MOM_THRESHOLD = 5.0

# 파생지표를 기초지표로 재조합해 대조할 때 허용하는 상대 오차.
# 부동소수점 오차만 흡수할 정도로 좁게 둔다. 이보다 벌어지면 정의가 어긋난 것이다.
DERIVED_TOLERANCE = 0.005

# 세그먼트 합계와 전체를 대조할 때 허용하는 상대 오차.
SUM_TOLERANCE = 0.005


# ── 4단계 추이 차트 ────────────────────────────────────────────────────

# 추이에 그릴 개월 수 (대상월 포함, 거꾸로 센다).
TREND_MONTHS = 6


# ── 경로 (전부 절대경로) ──────────────────────────────────────────────────

CATALOG_DIR = APP_DIR / "catalog"
PIPELINE_DIR = APP_DIR / "pipeline"
OUTPUTS_DIR = APP_DIR / "outputs"
FONTS_DIR = APP_DIR / "fonts"

# 사람이 쓰는 장의 원고. **앱 밖에서 편집하는 입력 파일**이지 산출물이 아니다.
# run 폴더에 두지 않는 이유: 재실행하면 새 폴더가 생겨 원고를 다시 써야 한다.
# 한 파일에 두고 프론트매터의 대상기간으로 어느 달 원고인지 밝힌다.
MANUAL_DIR = APP_DIR / "manual"
MANUAL_PATH = MANUAL_DIR / "sections.md"

# PDF 용 한글 폰트. 경로를 한 곳에만 둔다 — 폰트를 준비하는 스크립트와 PDF 를
# 만드는 모듈이 각자 경로를 적으면, 파일명을 바꿨을 때 한쪽만 고치게 된다.
# 준비: python scripts/get_fonts.py  (가변 폰트를 받아 정적으로 인스턴싱한다)
FONT_REGULAR = FONTS_DIR / "NotoSansKR-Regular.ttf"
FONT_BOLD = FONTS_DIR / "NotoSansKR-Bold.ttf"
FONT_SETUP_CMD = "python scripts/get_fonts.py"
FONT_SOURCE_PAGE = "https://fonts.google.com/noto/specimen/Noto+Sans+KR"

METRICS_CATALOG_PATH = CATALOG_DIR / "metrics_catalog.json"
SCHEMA_CATALOG_PATH = CATALOG_DIR / "schema_catalog.json"

# 04_insights 스냅샷. 지표 정의(무엇을 재는가)와 달리 **무엇을 알아냈는가**를
# 담는다. 앱은 이것으로 계산하지 않는다 — 리포트·메일에서 지표 옆에 "이 지표를
# 다룬 인사이트"를 붙여 주기 위한 참조용이다.
INSIGHTS_CATALOG_PATH = CATALOG_DIR / "insights_catalog.json"
