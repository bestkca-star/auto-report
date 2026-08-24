"""명령줄에서 1~7단계를 실행한다.

    python run_pipeline.py --file 수업자료/usage_history_2025-01.csv
    python run_pipeline.py --file xxx.csv --approve-extension
    python run_pipeline.py --file xxx.csv --month 2025-01

무엇을 하고 무엇을 하지 않는가
─────────────────────────────────────────────────────────────────────
- **8단계(발송 확정)는 하지 않는다.** 확정은 사람이 판정하는 게이트다.
  명령줄에서 플래그 하나로 넘길 수 있으면 게이트가 아니라 절차가 된다
  (CLAUDE.md 2절). 마지막에 화면에서 이어 갈 방법을 안내하고 끝낸다.
- **4단계(대시보드)는 화면 전용**이라 건너뛴다.
- **유효구간 확장은 기본이 '중단'이다.** `--approve-extension` 이 없으면
  어느 지표가 왜 확장이 필요한지 적고 멈춘다. 승인은 사람이 하는 것이고,
  기본값으로 승인해 버리면 정의서 밖 값이 조용히 리포트에 실린다.
- **검증 차단이면 exit 1 로 멈춘다.** 차단은 값이 거짓일 수 있다는 뜻이라
  리포트를 만들 이유가 없다.

계산은 앱과 같은 함수를 쓴다
─────────────────────────────────────────────────────────────────────
pipeline/ 의 함수를 그대로 부른다. CLI 가 따로 계산하면 화면과 명령줄이 다른
숫자를 낼 수 있고, 그러면 어느 쪽이 맞는지 확인할 방법이 없다.

exit code
    0  정상
    1  검증 차단
    2  오류 또는 실행 중단(파일 없음·확장 미승인 등)
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(APP_DIR))

import common  # noqa: E402
import config  # noqa: E402
from pipeline import calculate as calc_step  # noqa: E402
from pipeline import compare as compare_step  # noqa: E402
from pipeline import email_draft  # noqa: E402
from pipeline import profile as profile_step  # noqa: E402
from pipeline import report as report_step  # noqa: E402
from pipeline import report_pdf  # noqa: E402
from pipeline import run_log as log_step  # noqa: E402
from pipeline import validate as validate_step  # noqa: E402

EXIT_OK = 0
EXIT_BLOCKED = 1
EXIT_ERROR = 2


# ── 로그 ────────────────────────────────────────────────────────────────


def say(단계: str, 요약: str) -> None:
    """진행 상황 한 줄. 시각을 함께 적는다 — 어디서 오래 걸렸는지 보여야 한다."""
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {단계:<12} {요약}", flush=True)


def fail(메시지: str, code: int = EXIT_ERROR) -> int:
    print(f"\n[중단] {메시지}", flush=True)
    return code


# ── 1단계 ───────────────────────────────────────────────────────────────


def read_file(path: Path) -> tuple:
    data = path.read_bytes()
    df, enc = common.read_csv_with_fallback(data)
    say("1. 투입", f"{path.name} · {len(df):,}행 × {len(df.columns)}열 · {enc}")
    return df, enc, len(data)


# ── 2단계 ───────────────────────────────────────────────────────────────


def judge(df, metrics_cat: dict, schema_cat: dict, month: str | None):
    judged = profile_step.judge_table(df, schema_cat)
    table_name = judged.get("테이블명")
    if not table_name:
        return None, None, None, "업로드 파일이 카탈로그의 어느 테이블과도 맞지 않습니다."

    info = (schema_cat.get("tables") or {}).get(table_name) or {}
    prof = profile_step.profile_data(df, info)
    per = dict(prof.get("기간") or {})
    if month:
        # 사용자가 기간을 지정하면 그대로 쓴다. 파일에 없는 달을 지정하면
        # 계산이 빈 값으로 나오므로, 지정했다는 사실을 남긴다.
        per = {"컬럼": per.get("컬럼"), "최소": month, "최대": month,
               "최소월": month, "최대월": month, "지정": True}
        prof["기간"] = per

    say("2. 판정", f"{table_name} · 일치율 {judged.get('일치율', 0):.0%} · "
                 f"기간 {per.get('최소월') or per.get('최소') or '?'}"
                 f"~{per.get('최대월') or per.get('최대') or '?'}")

    관련 = profile_step.judge_metrics(
        table_name, per, metrics_cat,
        available_columns={str(c) for c in df.columns},
        catalog_columns={c["컬럼명"] for c in info.get("컬럼", [])},
    )
    return judged, prof, (table_name, 관련), None


def print_extension_block(확장: list[dict]) -> None:
    print("\n유효구간 확장이 필요한 지표가 있습니다. 승인 없이는 계산하지 않습니다.")
    print("정의서에 적힌 유효구간 밖이라, 계산하면 정의서가 보증하지 않는 값이 나옵니다.\n")
    for m in 확장:
        print(f"  - {m['metric_id']} ({m.get('지표명', '')})")
        print(f"      사유 · {m.get('사유') or m.get('이유') or '유효구간 밖'}")
    print("\n승인하고 다시 실행하려면 --approve-extension 을 붙입니다.")
    print("승인은 이번 실행에만 적용되며 위키 정의서는 바뀌지 않습니다.")


# ── 실행 ────────────────────────────────────────────────────────────────


def make_run_dir(base: Path) -> Path:
    """실행 폴더. 앱과 같은 이름 규칙을 쓴다 — 두 경로가 만든 폴더가 섞여도
    구분이 필요 없어야 한다."""
    run_dir = base / datetime.now().strftime("run_%Y%m%d_%H%M")
    n = 2
    while run_dir.exists():
        run_dir = base / (datetime.now().strftime("run_%Y%m%d_%H%M") + f"_{n}")
        n += 1
    run_dir.mkdir(parents=True)
    return run_dir


def collect_coverage(관련, table_name, client, table_datasets, schema_cat) -> dict:
    """갱신되지 않은 테이블의 보유 시점. 리포트 7-2 가 쓴다."""
    tables = schema_cat.get("tables") or {}
    미갱신 = sorted({t for m in 관련 for t in (m.get("원천") or []) if t != table_name})
    out = {}
    for t in 미갱신:
        cols = [c["컬럼명"] for c in (tables.get(t) or {}).get("컬럼", [])
                if profile_step._is_period_column(c["컬럼명"])]
        prefix = (table_datasets or {}).get(t) or calc_step.dataset_ref(client)
        try:
            out[t] = calc_step.date_coverage(client, t, prefix, cols)
        except Exception as e:      # 안내용이라 실패해도 계산을 막지 않는다
            out[t] = {"_오류": f"{type(e).__name__}: {e}"}
    return out


def _prev_rows(current: Path, per: dict) -> int | None:
    """전월 파일의 행수. 같은 폴더에 파일명 규칙이 같은 파일이 있으면 읽는다.

    없으면 None 이고, 리포트는 "전월 파일의 행수를 확인하지 못했다" 고 적는다.
    추측해서 채우지 않는다.
    """
    월 = str(per.get("최소월") or per.get("최소") or "")
    if not 월 or 월 not in current.name:
        return None
    try:
        전월 = compare_step.previous_month(월)
    except ValueError:
        return None
    후보 = current.with_name(current.name.replace(월, 전월))
    if not 후보.exists():
        return None
    try:
        df, _enc = common.read_csv_with_fallback(후보.read_bytes())
        return int(len(df))
    except Exception:
        return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="auto-report 1~7단계를 명령줄에서 실행합니다 (8단계는 화면에서).")
    ap.add_argument("--file", required=True, type=Path, help="업로드할 CSV 경로")
    ap.add_argument("--month", default=None,
                    help="대상 기간(YYYY-MM). 생략하면 파일에서 판정합니다")
    ap.add_argument("--approve-extension", action="store_true",
                    help="유효구간 확장을 승인합니다 (없으면 확장 필요 시 중단)")
    ap.add_argument("--output-dir", type=Path, default=config.OUTPUTS_DIR,
                    help=f"실행 폴더를 만들 위치 (기본 {config.OUTPUTS_DIR})")
    ap.add_argument("--skip-pdf", action="store_true", help="PDF 생성을 건너뜁니다")
    args = ap.parse_args(argv)

    if not args.file.exists():
        return fail(f"파일을 찾지 못했습니다: {args.file}")

    metrics_cat = common.load_catalog(config.METRICS_CATALOG_PATH)
    schema_cat = common.load_catalog(config.SCHEMA_CATALOG_PATH)
    if not metrics_cat or not schema_cat:
        return fail("카탈로그가 없습니다. python catalog/export_catalog.py 를 먼저 실행하세요.")
    cat_meta = metrics_cat.get("_meta") or {}
    say("0. 카탈로그", f"지표 {cat_meta.get('항목수', '?')}종 · "
                    f"생성 {cat_meta.get('생성일시', '?')}")

    # ── 1단계 ───────────────────────────────────────────────────────
    try:
        df, enc, size = read_file(args.file)
    except Exception as e:
        return fail(f"파일을 읽지 못했습니다 — {type(e).__name__}: {e}")

    # ── 2단계 판정 ──────────────────────────────────────────────────
    judged, prof, 결과, 오류 = judge(df, metrics_cat, schema_cat, args.month)
    if 오류:
        return fail(오류)
    table_name, 관련 = 결과
    가능 = [m for m in 관련 if m["상태"] in (profile_step.STATUS_CALCULABLE,
                                          profile_step.STATUS_NEED_RANGE)]
    확장 = [m for m in 가능 if m["상태"] == profile_step.STATUS_NEED_RANGE]
    불가 = [m for m in 관련 if m["상태"] == profile_step.STATUS_NO_COLUMN]
    if not 가능:
        return fail(f"'{table_name}' 로 계산할 수 있는 지표가 없습니다.")
    if 확장 and not args.approve_extension:
        print_extension_block(확장)
        return EXIT_ERROR

    run_dir = make_run_dir(args.output_dir)
    # 원본 CSV 를 폴더에 함께 둔다. 실행 폴더 하나만 있으면 무엇으로 만든
    # 결과인지 알 수 있어야 하고, 화면에서 불러올 때도 이 파일을 쓴다.
    try:
        (run_dir / args.file.name).write_bytes(args.file.read_bytes())
    except OSError as e:
        say("실행 폴더", f"원본 CSV 복사 실패 — {e}")
    say("실행 폴더", str(run_dir))
    now = datetime.now().isoformat(timespec="seconds")
    per = prof.get("기간") or {}

    log_step.start(run_dir)
    log_step.record(run_dir, log_step.S_CATALOG, {
        "생성일시": cat_meta.get("생성일시"),
        "지표수": cat_meta.get("항목수"),
        "테이블수": ((schema_cat.get("_meta") or {}).get("항목수")),
        "인사이트수": ((common.load_catalog(config.INSIGHTS_CATALOG_PATH) or {})
                   .get("_meta") or {}).get("항목수"),
    })
    log_step.record(run_dir, log_step.S_INTAKE, {
        "파일명": args.file.name, "경로": str(args.file), "크기bytes": size,
        "행수": prof.get("행수"), "컬럼수": prof.get("컬럼수"), "인코딩": enc,
        "업로드시각": now, "실행경로": "CLI",
    })
    log_step.record(run_dir, log_step.S_JUDGE, {
        "테이블": table_name,
        "테이블명_추정": judged.get("테이블명_추정"),
        "일치율": judged.get("일치율"),
        "기간컬럼": per.get("컬럼"),
        "기간": f"{per.get('최소')} ~ {per.get('최대')}",
        "기간_사용자지정": bool(args.month),
        # profile 의 결측은 {컬럼명: 건수} dict 다. 리스트로 다루면 문자열을
        # dict 처럼 읽어 터진다 — 결측이 있는 파일에서만 드러났다(2026-08-22).
        "결측": {k: int(v) for k, v in (prof.get("결측") or {}).items() if v},
        "그레인중복": (prof.get("그레인") or {}).get("중복행수"),
        "계산대상지표": [{"metric_id": m["metric_id"], "상태": m["상태"]} for m in 관련],
    })
    # CLI 에서 승인했다는 사실을 화면 승인과 **구분해서** 남긴다. 나중에
    # "누가 이 확장을 승인했나" 를 되짚을 때 경로가 다르면 답도 다르다.
    log_step.record(run_dir, log_step.S_GATE1, {
        "상태": "확정",
        "확정시각": now,
        "승인경로": "CLI (--approve-extension)" if 확장 and args.approve_extension
                else "CLI",
        "유효구간확장_필요": bool(확장),
        "유효구간확장_승인": bool(확장 and args.approve_extension),
        "유효구간확장_대상": [m["metric_id"] for m in 확장],
        "비고": "확장은 이번 실행에만 적용되며 위키 정의서는 변경되지 않는다",
    })

    # ── 2단계 계산 ──────────────────────────────────────────────────
    months = calc_step._months(per)
    try:
        client = calc_step.get_client()
        table_datasets = calc_step.discover_table_datasets(client)
        calc_step.load_staging(df, table_name, client)
        say("2. 적재", f"{config.STAGING_PREFIX}{table_name} 교체 완료")
        qlog: list[dict] = []
        metrics_df = calc_step.calculate(
            가능, per, {table_name: f"{config.STAGING_PREFIX}{table_name}"},
            client, override=bool(확장 and args.approve_extension),
            metrics_catalog=metrics_cat, table_datasets=table_datasets,
            query_log=qlog,
        )
    except Exception as e:
        return fail(f"계산에 실패했습니다 — {type(e).__name__}: {e}")

    metrics_df.to_csv(run_dir / "metrics.csv", index=False, encoding="utf-8-sig")
    (run_dir / "queries.json").write_text(
        json.dumps(qlog, ensure_ascii=False, indent=2), encoding="utf-8")
    상태별 = metrics_df["status"].value_counts().to_dict() if len(metrics_df) else {}
    say("2. 계산", f"{len(metrics_df)}행 · "
                 + " · ".join(f"{k} {v}" for k, v in 상태별.items()))
    log_step.record(run_dir, log_step.S_CALC, {
        "실행시각": datetime.now().isoformat(timespec="seconds"),
        "대상월": months,
        "스테이징테이블": f"{config.STAGING_PREFIX}{table_name}",
        "행수": int(len(metrics_df)),
        "상태별": {str(k): int(v) for k, v in 상태별.items()},
        "결과파일": "metrics.csv",
        "제외지표": [{"metric_id": m["metric_id"], "누락컬럼": m.get("누락컬럼") or []}
                 for m in 불가],
    })

    # ── 전월 비교 ───────────────────────────────────────────────────
    month = months[-1] if months else None
    cmp_df = None
    try:
        prev = compare_step.previous_month(per)
        prev_df = compare_step.calc_previous(
            [m["metric_id"] for m in 가능], prev, client,
            metrics_catalog=metrics_cat, table_datasets=table_datasets)
        cmp_df = compare_step.compare(metrics_df, prev_df, metrics_catalog=metrics_cat)
        cmp_df.to_csv(run_dir / "comparison.csv", index=False, encoding="utf-8-sig")
        가능비교 = int((cmp_df["비교상태"] == compare_step.CMP_OK).sum())
        say("전월 비교", f"{prev} 기준 · 비교 가능 {가능비교}종 / {len(cmp_df)}종")
    except Exception as e:
        say("전월 비교", f"건너뜀 — {type(e).__name__}: {e}")

    # ── 3단계 검증 ──────────────────────────────────────────────────
    result = validate_step.validate(metrics_df, cmp_df, metrics_catalog=metrics_cat,
                                    target_month=month)
    (run_dir / "validation.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    요약 = result["요약"]
    say("3. 검증", f"판정 {result['판정']} · 차단 {요약[validate_step.SEV_BLOCK]} · "
                 f"경고 {요약[validate_step.SEV_WARN]} · "
                 f"확인불가 {요약[validate_step.SEV_UNKNOWN]}")
    log_step.record(run_dir, log_step.S_VALIDATE, {
        "판정": result["판정"],
        "차단수": 요약[validate_step.SEV_BLOCK],
        "경고수": 요약[validate_step.SEV_WARN],
        "통과수": 요약[validate_step.SEV_PASS],
        "확인불가수": 요약[validate_step.SEV_UNKNOWN],
        "항목별": [{"검증": i["검증"], "대상": i["대상"], "판정": i["판정"]}
                for i in (result.get("항목") or [])],
        "자동검증_안한_항목": [x["항목"] for x in
                        (result.get("수행하지_않은_검증") or [])],
    })

    if 요약[validate_step.SEV_BLOCK]:
        print("\n[차단] 검증에서 차단 항목이 나왔습니다. 리포트를 만들지 않습니다.")
        for it in result.get("항목") or []:
            if it["판정"] == validate_step.SEV_BLOCK:
                print(f"  - {it['검증']} · {it['대상']}\n      {it['상세']}")
        print(f"\n계산 결과는 남아 있습니다 · {run_dir}")
        return EXIT_BLOCKED

    # ── 6단계 리포트 ────────────────────────────────────────────────
    coverage = collect_coverage(가능, table_name, client, table_datasets, schema_cat)
    ctx = {
        "filename": args.file.name, "table_name": table_name, "period": month,
        "prev_period": compare_step.previous_month(per) if month else None,
        "rows": int(len(df)), "run_dir": str(run_dir),
        "metrics": metrics_df, "comparison": cmp_df, "validation": result,
        "metrics_catalog": metrics_cat, "schema_catalog": schema_cat,
        "insights_catalog": common.load_catalog(config.INSIGHTS_CATALOG_PATH),
        "run_log": log_step.load(run_dir), "coverage": coverage,
        # 7장 "입력 데이터 품질" 재료. 전월 파일 행수는 같은 폴더에 있으면 읽는다.
        "profile": prof, "prev_rows": _prev_rows(args.file, per),
        "생성일시": datetime.now().isoformat(timespec="seconds"),
    }
    상세 = report_step.build_report_detail(ctx)
    md = 상세["마크다운"]
    (run_dir / "report.md").write_text(md, encoding="utf-8")
    for w in 상세["경고"]:
        say("6. 원고", f"경고 · {w}")
    say("6. 리포트", f"report.md · 원고 반영 {len(상세['치환됨'])}자리 · "
                  f"미작성 {len(상세['남음'])}자리")

    pdf_ok, 없는폰트 = report_pdf.fonts_ready()
    if args.skip_pdf:
        say("6. PDF", "건너뜀 (--skip-pdf)")
    elif not pdf_ok:
        say("6. PDF", "건너뜀 — 한글 폰트 없음 (" +
            ", ".join(p.name for p in 없는폰트) + "). python scripts/get_fonts.py")
    else:
        try:
            report_pdf.write_pdf(md, run_dir / "report.pdf", {
                "대상 기간": month or "-",
                "생성일시": ctx["생성일시"],
                "카탈로그 버전": f"{cat_meta.get('생성일시', '-')} "
                            f"(지표 {cat_meta.get('항목수', '-')}종)",
            })
            say("6. PDF", "report.pdf 생성")
        except Exception as e:
            say("6. PDF", f"실패 — {type(e).__name__}: {e}")

    log_step.record(run_dir, log_step.S_REPORT, {
        "생성시각": ctx["생성일시"],
        "자동생성_장": list(report_step.AUTO_SECTIONS),
        "미작성_자리": 상세["남음"],
        "원고로_채운_자리": 상세["치환됨"],
        "원고파일": str((상세["원고"] or {}).get("경로") or "-"),
        "금지표현_검사": report_step.find_banned_expressions(
            report_step.auto_text(ctx)) or "걸린 표현 없음",
        "결과파일": ["report.md"] + ([] if args.skip_pdf else ["report.pdf"]),
    })

    # ── 7단계 이메일 ────────────────────────────────────────────────
    draft = email_draft.build_email(ctx, md)
    (run_dir / "email.html").write_text(
        '<!doctype html><html lang="ko"><head><meta charset="utf-8">'
        f'<title>{draft["subject"]}</title></head><body style="margin:0;">'
        f'{draft["body_html"]}</body></html>', encoding="utf-8")
    (run_dir / "email.txt").write_text(draft["body_text"], encoding="utf-8")
    (run_dir / "email_meta.json").write_text(json.dumps({
        "subject": draft["subject"], "to": draft["to"], "from": draft["from"],
        "attachments": draft["attachments"],
        "발송": "하지 않음 — 발송 확정은 화면(8단계)에서 합니다.",
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    say("7. 이메일", draft["subject"])
    log_step.record(run_dir, log_step.S_EMAIL, {
        "생성시각": datetime.now().isoformat(timespec="seconds"),
        "제목": draft["subject"], "수신자": draft["to"], "발신자": draft["from"],
        "첨부목록": [a["filename"] for a in draft["attachments"]],
        "결과파일": ["email.html", "email.txt", "email_meta.json"],
    })

    # ── 요약 ────────────────────────────────────────────────────────
    print("\n" + "─" * 62)
    print(f"  계산 지표     {len(metrics_df)}종 · "
          + " · ".join(f"{k} {v}" for k, v in 상태별.items()))
    print(f"  검증 판정     {result['판정']} "
          f"(경고 {요약[validate_step.SEV_WARN]} · "
          f"확인불가 {요약[validate_step.SEV_UNKNOWN]})")
    print(f"  미작성 자리   {len(상세['남음'])}개"
          + (f" · {', '.join(상세['남음'])}" if 상세["남음"] else ""))
    print(f"  실행 폴더     {run_dir}")
    print("─" * 62)
    print("\n이메일 초안이 준비되었습니다. 발송 확정은 화면에서 진행하세요:")
    print(f"    streamlit run app.py   (run 폴더: {run_dir})")
    return EXIT_OK


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(fail("사용자가 중단했습니다."))
