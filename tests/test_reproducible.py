"""재현성 테스트 — 같은 파일이 같은 결과를 내는가.

    python -m pytest tests/ -v
    python tests/test_reproducible.py      (pytest 없이도 돈다)

CLAUDE.md 5-5 가 요구하는 것을 코드로 지킨다.

    같은 파일을 같은 카탈로그로 넣으면 항상 같은 결과가 나와야 한다.
    계산에 현재 시각을 쓰지 않는다.

왜 가짜 BigQuery 로 도는가
─────────────────────────────────────────────────────────────────────
진짜 BigQuery 는 인증이 필요하고 느리며, 원천 테이블이 갱신되면 값이 바뀐다.
그러면 "재현되지 않았다" 가 코드 문제인지 데이터 문제인지 구분할 수 없다.
dev_tools 의 가짜 클라이언트는 **SQL 과 파라미터를 해시해** 값을 만들므로,
같은 질문에 언제나 같은 답을 준다 — 재현성만 보는 이 테스트에 맞는 도구다.

이 테스트가 잡지 못하는 것: 진짜 BigQuery 가 같은 SQL 에 다른 값을 주는 경우
(원천 갱신·비결정적 SQL). 그건 MCP 로 손검산해야 한다.
"""

from __future__ import annotations

import ast
import difflib
import re
import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(APP_DIR))
sys.path.insert(0, str(APP_DIR / "dev_tools"))

import common  # noqa: E402
import config  # noqa: E402
from pipeline import calculate as calc_step  # noqa: E402
from pipeline import profile as profile_step  # noqa: E402
from pipeline import report as report_step  # noqa: E402

# 현재 시각을 쓰면 안 되는 모듈 — 값과 판정을 만드는 곳.
CALC_MODULES = ("calculate.py", "compare.py", "validate.py", "profile.py",
                "phrasing.py")

# 현재 시각을 써도 되는 모듈과 그 이유. 기록·문서·입력 파일을 다루는 곳이다.
RECORD_MODULES = {
    "report.py": "생성일시 기본값 (ctx 에 없을 때만)",
    "report_pdf.py": "문서 메타",
    "run_log.py": "실행 기록의 시각",
    "manual_sections.py": "원고 신선도 판정 (today= 로 주입 가능)",
    "email_draft.py": "초안 생성 시각",
}

NOW_CALLS = {
    ("datetime", "now"),
    ("date", "today"),
    ("datetime", "today"),
    ("time", "time"),
}


# ── 재료 ────────────────────────────────────────────────────────────────


def sample_csv() -> Path | None:
    """테스트에 쓸 CSV. 수업 폴더 → 지난 실행 폴더 순으로 찾는다."""
    후보 = [
        APP_DIR.parent.parent / "usage_history_2025-01.csv",
        APP_DIR.parent / "usage_history_2025-01.csv",
    ]
    후보 += sorted(APP_DIR.glob("outputs/run_*/usage_history_*.csv"), reverse=True)
    return next((p for p in 후보 if p.exists()), None)


def fake_client():
    """가짜 BigQuery 클라이언트. 같은 SQL·파라미터면 같은 값을 준다."""
    import fast_test_server as fts

    schema = common.load_catalog(config.SCHEMA_CATALOG_PATH) or {}
    return fts.FakeBigQueryClient(
        project=config.BQ_PROJECT or "fake-project",
        dataset=config.BQ_DATASET,
        tables=sorted((schema.get("tables") or {}).keys()),
    )


def _skip(reason: str):
    """pytest 가 있으면 skip, 없으면 건너뛴 사실을 알리고 통과로 둔다."""
    try:
        import pytest
        pytest.skip(reason, allow_module_level=False)
    except ImportError:
        print(f"    건너뜀 — {reason}")
    return None


def calc_once():
    """계산을 한 번 돌린다. (metrics DataFrame, 판정 결과)"""
    csv = sample_csv()
    if csv is None:
        return None, None
    df, _enc = common.read_csv_with_fallback(csv.read_bytes())
    metrics_cat = common.load_catalog(config.METRICS_CATALOG_PATH) or {}
    schema_cat = common.load_catalog(config.SCHEMA_CATALOG_PATH) or {}

    judged = profile_step.judge_table(df, schema_cat)
    table = judged.get("테이블명")
    info = (schema_cat.get("tables") or {}).get(table) or {}
    prof = profile_step.profile_data(df, info)
    per = prof.get("기간") or {}
    관련 = profile_step.judge_metrics(
        table, per, metrics_cat,
        available_columns={str(c) for c in df.columns},
        catalog_columns={c["컬럼명"] for c in info.get("컬럼", [])},
    )
    가능 = [m for m in 관련 if m["상태"] in (profile_step.STATUS_CALCULABLE,
                                          profile_step.STATUS_NEED_RANGE)]
    client = fake_client()
    calc_step.load_staging(df, table, client)
    out = calc_step.calculate(
        가능, per, {table: f"{config.STAGING_PREFIX}{table}"}, client,
        override=True, metrics_catalog=metrics_cat,
        table_datasets={t: f"{config.BQ_PROJECT}.{config.BQ_DATASET}"
                        for t in (schema_cat.get("tables") or {})},
    )
    return out, {"table": table, "period": per, "metrics_cat": metrics_cat,
                 "schema_cat": schema_cat, "rows": len(df), "filename": csv.name}


# ── 테스트 1. 계산 재현성 ───────────────────────────────────────────────


def test_calculation_is_reproducible():
    """같은 파일을 두 번 계산하면 값이 완전히 같아야 한다.

    시각·폴더 경로는 비교하지 않는다 — 그것은 실행마다 달라도 되는 기록이다.
    비교하는 것은 값·상태·표본처럼 **결과를 이루는 것**뿐이다.
    """
    a, meta = calc_once()
    if a is None:
        return _skip("테스트용 CSV 를 찾지 못했습니다")
    b, _ = calc_once()

    assert list(a["metric_id"]) == list(b["metric_id"]), "지표 목록이 다릅니다"
    for col in ("value", "status", "sample_size", "month"):
        if col not in a.columns:
            continue
        같음 = a[col].equals(b[col])          # NaN 위치까지 같아야 한다
        if not 같음:
            다른행 = [
                f"  {a['metric_id'].iloc[i]}: {a[col].iloc[i]!r} vs {b[col].iloc[i]!r}"
                for i in range(len(a)) if not _same(a[col].iloc[i], b[col].iloc[i])
            ]
            raise AssertionError(
                f"'{col}' 이 두 실행에서 다릅니다:\n" + "\n".join(다른행))
    print(f"    지표 {len(a)}종 · value·status·sample_size 일치")


def _same(x, y) -> bool:
    import pandas as pd
    if pd.isna(x) and pd.isna(y):
        return True
    return x == y


# ── 테스트 2. 리포트 재현성 ─────────────────────────────────────────────

_TIME_LINE = re.compile(r"(생성일시|카탈로그 버전|작성일)")


def test_report_is_reproducible():
    """같은 run_context 로 두 번 만든 리포트가 같아야 한다.

    생성일시 줄만 뺀다. ctx 에 생성일시를 넣지 않고 부르므로 그 줄은 now() 로
    채워져 매번 다르다 — **그 줄 말고 다른 곳에 시각이 새어 들면 잡힌다.**
    """
    a, meta = calc_once()
    if a is None:
        return _skip("테스트용 CSV 를 찾지 못했습니다")
    per = meta["period"]
    month = (calc_step._months(per) or [None])[-1]
    ctx = {
        "filename": meta["filename"], "table_name": meta["table"],
        "period": month, "rows": meta["rows"],
        "metrics": a, "comparison": None, "validation": None,
        "metrics_catalog": meta["metrics_cat"], "schema_catalog": meta["schema_cat"],
        "insights_catalog": common.load_catalog(config.INSIGHTS_CATALOG_PATH),
        "run_log": {}, "coverage": {},
        # 생성일시를 일부러 넣지 않는다 (now() 경로를 태운다)
    }
    첫번째 = report_step.build_report(ctx).splitlines()
    두번째 = report_step.build_report(ctx).splitlines()

    def 시각뺀것(lines):
        return [ln for ln in lines if not _TIME_LINE.search(ln)]

    x, y = 시각뺀것(첫번째), 시각뺀것(두번째)
    if x != y:
        diff = "\n".join(difflib.unified_diff(
            x, y, fromfile="1회차", tofile="2회차", lineterm="", n=1))
        raise AssertionError("리포트가 두 번 생성에서 다릅니다:\n" + diff)
    print(f"    {len(x)}줄 일치 (생성일시 줄 {len(첫번째) - len(x)}개 제외)")


# ── 테스트 3. 현재 시각 의존성 ──────────────────────────────────────────


def find_now_calls(path: Path) -> list[tuple[int, str]]:
    """파일에서 현재 시각 호출을 찾는다. (줄번호, 표현)

    문자열이 아니라 **구문 트리**를 본다 — 주석이나 docstring 에 적힌
    'datetime.now()' 까지 세면 설명을 적을 수 없게 된다.
    """
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except SyntaxError:
        return []
    hits = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        owner = node.func.value
        이름 = owner.id if isinstance(owner, ast.Name) else (
            owner.attr if isinstance(owner, ast.Attribute) else "")
        if (이름, node.func.attr) in NOW_CALLS:
            hits.append((node.lineno, f"{이름}.{node.func.attr}()"))
    return sorted(hits)


def test_no_clock_in_calculation():
    """계산 모듈에 현재 시각이 있으면 실패한다.

    계산이 시계를 보면 같은 파일이 어제와 오늘 다른 값을 낼 수 있다.
    기록 모듈(리포트 생성일시·실행 기록)은 시각을 쓰는 것이 제 일이므로
    통과시키되, **어디에 있는지 항상 출력한다** — 목록이 조용히 늘어나면
    규칙이 무의미해진다.
    """
    금지, 허용 = [], []
    for path in sorted((APP_DIR / "pipeline").glob("*.py")):
        for lineno, expr in find_now_calls(path):
            줄 = f"pipeline/{path.name}:{lineno}  {expr}"
            if path.name in CALC_MODULES:
                금지.append(줄)
            else:
                이유 = RECORD_MODULES.get(path.name, "(분류되지 않은 모듈)")
                허용.append(f"{줄}  — {이유}")

    if 허용:
        print("    기록용으로 허용된 현재 시각:")
        for x in 허용:
            print(f"      {x}")
    if 금지:
        raise AssertionError(
            "계산 모듈이 현재 시각을 씁니다 (CLAUDE.md 5-5·9절):\n"
            + "\n".join(f"  {x}" for x in 금지)
        )
    print(f"    계산 모듈 {len(CALC_MODULES)}종에 현재 시각 없음")


# ── 테스트 4. 정렬 안정성 ───────────────────────────────────────────────


def test_row_order_is_stable():
    """행 순서가 두 실행에서 같아야 한다.

    순서가 흔들리면 정렬 기준이 없다는 뜻이고, 표·리포트·메일이 실행마다
    다르게 보인다. 값이 같아도 사람은 "결과가 바뀌었다" 고 읽는다.
    """
    a, _ = calc_once()
    if a is None:
        return _skip("테스트용 CSV 를 찾지 못했습니다")
    b, _ = calc_once()
    순서a, 순서b = list(a["metric_id"]), list(b["metric_id"])
    if 순서a != 순서b:
        diff = "\n".join(difflib.unified_diff(
            순서a, 순서b, fromfile="1회차", tofile="2회차", lineterm="", n=1))
        raise AssertionError("행 순서가 다릅니다 — 정렬 기준이 없습니다:\n" + diff)
    print(f"    {len(순서a)}행 순서 동일 · 첫 행 {순서a[0] if 순서a else '-'}")


# ── pytest 없이 실행 ────────────────────────────────────────────────────

TESTS = (
    ("1. 계산 재현성", test_calculation_is_reproducible),
    ("2. 리포트 재현성", test_report_is_reproducible),
    ("3. 현재 시각 의존성", test_no_clock_in_calculation),
    ("4. 정렬 안정성", test_row_order_is_stable),
)


def main() -> int:
    print("재현성 테스트 — 같은 파일이 같은 결과를 내는가\n")
    csv = sample_csv()
    print(f"  테스트 파일 · {csv if csv else '(찾지 못함 — 일부 테스트를 건너뜁니다)'}")
    print(f"  BigQuery   · 가짜 클라이언트 (SQL+파라미터 해시)\n")

    실패 = 0
    for 이름, fn in TESTS:
        print(f"  [{이름}]")
        try:
            fn()
        except AssertionError as e:
            실패 += 1
            print(f"    실패\n{_indent(str(e))}")
        except Exception as e:      # 테스트가 깨진 것도 알려야 한다
            실패 += 1
            print(f"    오류 — {type(e).__name__}: {e}")
        else:
            print("    통과")
        print()

    print("─" * 58)
    print(f"  {len(TESTS) - 실패}/{len(TESTS)} 통과"
          + (f" · 실패 {실패}" if 실패 else ""))
    return 1 if 실패 else 0


def _indent(text: str, prefix: str = "      ") -> str:
    return "\n".join(prefix + ln for ln in text.splitlines())


if __name__ == "__main__":
    raise SystemExit(main())
