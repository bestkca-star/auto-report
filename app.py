"""월간 리포트 자동화 — Streamlit 진입점.

    streamlit run app.py

CLAUDE.md 2절의 8단계 흐름을 화면으로 옮긴 것이다. 앞 단계가 끝나야 다음
단계가 열리고, 단계를 건너뛸 수 없다. 지금은 1단계(파일 투입)만 구현돼 있고
2~8단계는 자리만 잡아 뒀다.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
import pathlib
from pathlib import Path

import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

import common
import config
import plotly.graph_objects as go

from pipeline import calculate as calc_step
from pipeline import charts as charts_step
from pipeline import compare as compare_step
from pipeline import email_draft
from pipeline import manual_sections
from pipeline import phrasing
from pipeline import profile as profile_step
from pipeline import report as report_step
from pipeline import run_log as log_step
from pipeline import report_pdf
from pipeline import validate as validate_step

# ── 8단계 정의 (CLAUDE.md 2절) ──────────────────────────────────────────
# 이 순서를 바꾸지 않는다. gate 는 사용자 승인 없이 통과할 수 없는 지점이다.

STEPS = [
    {"n": 1, "title": "데이터 파일 투입", "actor": "사용자", "gate": None},
    {"n": 2, "title": "스키마 점검 → 지표 계산", "actor": "시스템",
     "gate": "지표 확인 후 확정"},
    {"n": 3, "title": "검증 실행", "actor": "시스템", "gate": None},
    {"n": 4, "title": "대시보드 렌더링", "actor": "시스템", "gate": None},
    {"n": 5, "title": "내용·검증 결과 확인", "actor": "사용자", "gate": "확인"},
    {"n": 6, "title": "리포트 생성", "actor": "시스템", "gate": None},
    {"n": 7, "title": "이메일 초안 생성", "actor": "시스템", "gate": None},
    {"n": 8, "title": "발송 확정", "actor": "사용자", "gate": "발송 확정"},
]

# 대시보드 상단 카드에 세울 지표. 바꾸려면 여기만 고친다.
DASHBOARD_CARDS = [
    "billed_revenue",
    "active_customers_contract",
    "arpu",
    "avg_data_usage",
]

# 지금 구현된 단계. 여기 없는 단계는 "미구현"으로 정직하게 표시한다.
IMPLEMENTED = {1, 2, 3, 4, 5, 6, 7, 8}

# 파일이 바뀌면 폐기해야 하는 상태. 2단계로 돌아가면 3단계 이후 결과는
# 남기지 않는다 (CLAUDE.md 2절).
DOWNSTREAM_KEYS = (
    "df", "filename", "filesize", "filebytes", "encoding", "file_key", "load_error",
    "uploaded_at", "profile_result",
    "approved", "approved_at", "run_dir", "last_run_dir", "range_ext_at",
    "calc_df", "calc_error", "calc_for_run", "calc_month", "calc_tables",
    "cmp_df", "cmp_error", "cmp_month", "calc_sql", "table_name",
    "judged_metrics", "coverage", "card_reference", "trend_df",
    "confirmed5", "confirmed5_at", "checked5",
    "report_md", "report_error", "report_for_run", "report_warn", "report_meta",
    "pdf_error", "manual_state",
    "email_draft", "email_error", "email_for_run",
    "sent_confirmed", "sent_at", "sent_checks", "sent_paths",
    "loaded_run",
    "val_result", "val_error", "val_for_run",
)

# 위젯이 들고 있는 키. None 을 넣으면 위젯이 깨지므로 지워서 되돌린다.
WIDGET_KEYS = (("range_ext_ok", "partial_ok", "manual_edit")
               + tuple(f"chk5_{i}" for i in range(4))
               + tuple(f"chk8_{i}" for i in range(6)))


# ── 세션 상태 ───────────────────────────────────────────────────────────


def init_state() -> None:
    st.session_state.setdefault("step", 1)
    for k in DOWNSTREAM_KEYS:
        st.session_state.setdefault(k, None)


def reset_downstream() -> None:
    """업로드가 바뀌면 이후 단계 결과를 전부 버리고 1단계로 되돌린다."""
    for k in DOWNSTREAM_KEYS:
        st.session_state[k] = None
    for k in WIDGET_KEYS:
        st.session_state.pop(k, None)
    st.session_state.step = 1


def step_status(n: int) -> str:
    """사이드바·본문이 같은 규칙으로 상태를 판정한다."""
    current = st.session_state.step
    if n < current:
        return "완료"
    if n > current:
        return "대기"
    # 게이트를 통과해 열렸지만 아직 만들지 않은 단계는 "준비됨"이다.
    # 아직 구현하지 않았다는 사실은 본문에서 그대로 밝힌다.
    return "진행중" if n in IMPLEMENTED else "준비됨"


def is_unlocked(n: int) -> bool:
    return n <= st.session_state.step


@st.cache_data(show_spinner=False)
def read_csv_cached(data: bytes):
    return common.read_csv_with_fallback(data)


# ── 사이드바 ────────────────────────────────────────────────────────────


def render_sidebar(metrics: dict | None, schema: dict | None) -> None:
    st.sidebar.header("카탈로그")

    if metrics is None or schema is None:
        st.sidebar.markdown(common.badge_html("차단", "카탈로그 없음"),
                            unsafe_allow_html=True)
        st.sidebar.warning("export를 먼저 실행하세요.")
        st.sidebar.code("python catalog/export_catalog.py", language="bash")
        missing = [
            p.name for p, v in
            ((config.METRICS_CATALOG_PATH, metrics), (config.SCHEMA_CATALOG_PATH, schema))
            if v is None
        ]
        st.sidebar.caption("없는 파일: " + ", ".join(missing))
    else:
        c1, c2 = st.sidebar.columns(2)
        c1.metric("지표", f"{metrics['_meta']['항목수']}개")
        c2.metric("테이블", f"{schema['_meta']['항목수']}개")

        made_m = metrics["_meta"]["생성일시"]
        made_s = schema["_meta"]["생성일시"]
        st.sidebar.caption(f"카탈로그 생성일시 · {made_m}")
        if made_m != made_s:
            st.sidebar.caption(f"스키마 카탈로그는 {made_s} — 함께 다시 export 하세요")

        # 테이블명을 추정한 건 조용히 넘기지 않는다 (CLAUDE.md 3절).
        guessed = [t for t, v in schema["tables"].items() if v.get("테이블명_추정")]
        if guessed:
            st.sidebar.caption(
                f"테이블명 추정 {len(guessed)}개 — 위키 노트에 bq_table을 쓰면 없어집니다"
            )

    render_run_loader()

    st.sidebar.divider()
    st.sidebar.header("진행 상태")
    for s in STEPS:
        status = step_status(s["n"])
        mark = "✓" if status == "완료" else str(s["n"])
        st.sidebar.markdown(
            f'<div style="display:flex;align-items:center;gap:8px;margin:6px 0;">'
            f'<span style="color:{common.status_color(status)};font-weight:700;'
            f'width:1.2rem;text-align:center;">{mark}</span>'
            f'<span style="flex:1;font-size:0.86rem;">{s["title"]}</span>'
            f'{common.badge_html(status)}</div>',
            unsafe_allow_html=True,
        )
        if s["gate"]:
            st.sidebar.caption(f"　└ 게이트 · {s['gate']} (사용자 승인)")


# ── 기존 실행 불러오기 ──────────────────────────────────────────────────
#
# CLI(run_pipeline.py)가 초안까지 만들어 두고, 사람이 화면에서 확인한 뒤
# 확정만 하는 흐름을 위한 것이다 (8주차에 CLI 를 스케줄러에 걸면 그대로 쓴다).
#
# **불러온 실행은 다시 계산하지 않는다.** 폴더에 남은 산출물을 읽어 8단계만
# 진행한다. 화면에서 다시 계산하면 CLI 가 낸 숫자와 달라질 수 있고, 그러면
# 확정한 것이 무엇인지 알 수 없다.


def list_runs(limit: int = 40) -> list[pathlib.Path]:
    """최근 run 폴더. run_log.json 이 있는 것만 (계산이 시작된 실행)."""
    base = Path(config.OUTPUTS_DIR)
    if not base.exists():
        return []
    폴더 = [p for p in base.glob("run_*") if (p / "run_log.json").exists()]
    return sorted(폴더, key=lambda p: p.name, reverse=True)[:limit]


def _read_csv(path: Path):
    return pd.read_csv(path, encoding="utf-8-sig") if path.exists() else None


def load_run(run_dir: Path) -> str | None:
    """run 폴더의 산출물을 세션에 복원한다. 문제가 있으면 사유를 돌려준다."""
    log = log_step.load(run_dir)
    if not log:
        return "run_log.json 을 읽지 못했습니다."
    단계 = log.get("단계") or {}
    report_path = run_dir / "report.md"
    if not report_path.exists():
        return "report.md 가 없습니다. 6단계까지 끝난 실행만 불러올 수 있습니다."

    reset_downstream()
    ss = st.session_state
    ss.loaded_run = str(run_dir)
    ss.run_dir = str(run_dir)
    ss.last_run_dir = str(run_dir)
    ss.approved = True
    ss.approved_at = (단계.get(log_step.S_GATE1) or {}).get("확정시각")
    ss.filename = (단계.get(log_step.S_INTAKE) or {}).get("파일명")
    ss.table_name = (단계.get(log_step.S_JUDGE) or {}).get("테이블")
    ss.calc_df = _read_csv(run_dir / "metrics.csv")
    ss.cmp_df = _read_csv(run_dir / "comparison.csv")
    ss.calc_for_run = str(run_dir)
    월 = (단계.get(log_step.S_CALC) or {}).get("대상월") or []
    ss.calc_month = 월[-1] if 월 else None
    if ss.cmp_df is not None and ss.calc_month:
        try:
            ss.cmp_month = compare_step.previous_month(ss.calc_month)
        except ValueError:
            ss.cmp_month = None

    val_path = run_dir / "validation.json"
    if val_path.exists():
        ss.val_result = json.loads(val_path.read_text(encoding="utf-8"))
        ss.val_for_run = str(run_dir)
    ss.confirmed5 = True
    ss.confirmed5_at = (단계.get(log_step.S_GATE2) or {}).get("확인_완료_시각")

    ss.report_md = report_path.read_text(encoding="utf-8")
    ss.report_for_run = str(run_dir)
    보고 = 단계.get(log_step.S_REPORT) or {}
    ss.report_meta = {
        "대상 기간": ss.calc_month or "-",
        "생성일시": 보고.get("생성시각") or "-",
        "카탈로그 버전": (f"{(단계.get(log_step.S_CATALOG) or {}).get('생성일시', '-')} "
                    f"(지표 {(단계.get(log_step.S_CATALOG) or {}).get('지표수', '-')}종)"),
    }
    ss.manual_state = {
        "경고": [], "치환됨": 보고.get("원고로_채운_자리") or [],
        "남음": 보고.get("미작성_자리") or [], "경로": 보고.get("원고파일"),
        "메타": 보고.get("원고메타") or {},
    }

    # 이메일 초안은 **다시 만들지 않고 저장된 것을 읽는다.** 다시 만들면
    # 확정하려는 문서와 화면에 보이는 문서가 달라질 수 있다.
    meta_path = run_dir / "email_meta.json"
    if meta_path.exists():
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        html_path = run_dir / EMAIL_FILES["html"]
        text_path = run_dir / EMAIL_FILES["text"]
        ss.email_draft = {
            "subject": meta.get("subject", ""),
            "to": meta.get("to") or [],
            "from": meta.get("from", ""),
            "body_html": html_path.read_text(encoding="utf-8") if html_path.exists() else "",
            "body_text": text_path.read_text(encoding="utf-8") if text_path.exists() else "",
            "attachments": meta.get("attachments") or [],
        }
        ss.email_for_run = str(run_dir)

    확정 = run_dir / APPROVED_FILE
    if 확정.exists():
        try:
            기록 = json.loads(확정.read_text(encoding="utf-8"))
        except ValueError:
            기록 = {}
        ss.sent_confirmed = True
        ss.sent_at = 기록.get("발송확정_시각")
        ss.sent_checks = 기록.get("확인한_체크항목") or []
        ss.sent_paths = [str(확정), str(run_dir / EMAIL_FINAL_FILE),
                         str(log_step.path_for(run_dir))]

    ss.step = 8
    return None


def render_run_loader() -> None:
    """사이드바 — 기존 실행 불러오기."""
    st.sidebar.divider()
    st.sidebar.header("기존 실행 불러오기")

    if st.session_state.loaded_run:
        확정 = bool(st.session_state.sent_confirmed)
        st.sidebar.markdown(
            common.badge_html("확정됨" if 확정 else "준비됨",
                              "확정 완료된 실행" if 확정 else "불러온 실행"),
            unsafe_allow_html=True)
        st.sidebar.caption(Path(st.session_state.loaded_run).name)
        st.sidebar.caption(
            "다시 계산하지 않습니다. 폴더에 남은 산출물로 8단계만 진행합니다."
        )
        if st.sidebar.button("불러오기 해제", key="unload_run",
                             use_container_width=True):
            reset_downstream()
            st.rerun()
        return

    runs = list_runs()
    if not runs:
        st.sidebar.caption(
            "불러올 실행이 없습니다. `python run_pipeline.py --file <CSV>` 로 "
            "만든 폴더가 여기 나옵니다."
        )
        return

    def _label(p: Path) -> str:
        확정 = (p / APPROVED_FILE).exists()
        메일 = (p / "email_meta.json").exists()
        표시 = "확정됨" if 확정 else ("초안 준비" if 메일 else "리포트까지")
        return f"{p.name} · {표시}"

    고른것 = st.sidebar.selectbox(
        "run 폴더", runs, format_func=_label, key="pick_run",
        label_visibility="collapsed")
    if st.sidebar.button("불러오기", key="load_run", type="primary",
                         use_container_width=True):
        오류 = load_run(Path(고른것))
        if 오류:
            st.sidebar.error(오류)
        else:
            st.rerun()


def render_loaded_step(s: dict) -> None:
    """불러온 실행에서 1~7단계 자리에 보여 줄 요약.

    이 단계들을 다시 그리지 않는 이유: 화면 렌더는 계산·조회를 다시 하게 되어
    있고, 그러면 CLI 가 낸 숫자와 어긋날 수 있다. 무엇이 있었는지는 실행
    기록으로 보여 주고, 사람이 확인할 것은 6·7단계 산출물과 8단계 확정이다.
    """
    log = log_step.load(st.session_state.loaded_run)
    이름 = {1: log_step.S_INTAKE, 2: log_step.S_CALC, 3: log_step.S_VALIDATE,
          5: log_step.S_GATE2, 6: log_step.S_REPORT, 7: log_step.S_EMAIL}.get(s["n"])
    행 = log_step.rows_for_step(log, 이름) if 이름 else []
    if s["n"] == 4:
        st.caption("대시보드는 화면 전용이라 불러온 실행에서는 그리지 않습니다.")
        return
    if not 행:
        st.caption("이 단계의 기록이 없습니다.")
        return
    st.markdown(common.badge_html("참조", "불러온 기록"), unsafe_allow_html=True)
    st.markdown(common.html_table(
        ["항목", "값"], [[common.esc(k), common.esc(v)] for k, v in 행]),
        unsafe_allow_html=True)
    if s["n"] == 6 and st.session_state.report_md:
        with st.expander("리포트 보기", expanded=False):
            st.markdown(_report_body(st.session_state.report_md),
                        unsafe_allow_html=True)


# ── 1단계 ───────────────────────────────────────────────────────────────


def render_step1() -> None:
    uploaded = st.file_uploader("CSV 파일을 올리세요", type=["csv"])

    if uploaded is None:
        if st.session_state.file_key is not None:
            reset_downstream()
        st.info("알려진 스키마의 새 기간 데이터만 받습니다. 임의 형식 파일은 2단계에서 중단됩니다.")
        return

    key = (uploaded.name, uploaded.size)
    if key != st.session_state.file_key:
        # 파일이 바뀌었다 — 이후 단계 결과를 먼저 폐기한다.
        reset_downstream()
        data = uploaded.getvalue()
        try:
            df, enc = read_csv_cached(data)
        except Exception as e:  # 읽기 실패해도 1단계에 머문다
            st.session_state.load_error = str(e)
            st.session_state.file_key = key
        else:
            st.session_state.df = df
            st.session_state.encoding = enc
            st.session_state.file_key = key
            st.session_state.step = 2
        st.session_state.filename = uploaded.name
        st.session_state.filesize = uploaded.size
        # 실행 기록의 "1. 투입" 에 들어간다. 파일이 언제 들어왔는지는 나중에
        # "이 결과가 어느 파일에서 나왔나" 를 되짚을 때 쓰인다.
        st.session_state.uploaded_at = datetime.now().isoformat(timespec="seconds")
        st.session_state.filebytes = data

    if st.session_state.load_error:
        st.markdown(common.badge_html("차단", "읽기 실패"), unsafe_allow_html=True)
        st.error(st.session_state.load_error)
        return

    df = st.session_state.df
    if df is None:
        return

    st.markdown(common.badge_html("통과", "읽기 완료"), unsafe_allow_html=True)

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("파일명", st.session_state.filename)
    c2.metric("크기", common.format_kb(st.session_state.filesize))
    c3.metric("행수", f"{len(df):,}")
    c4.metric("컬럼 수", f"{df.shape[1]}")
    st.caption(f"인코딩 · {st.session_state.encoding} 로 읽었습니다")

    st.markdown("**컬럼 목록**")
    st.code(", ".join(str(c) for c in df.columns), language=None)

    st.markdown("**앞 5행 미리보기**")
    st.dataframe(df.head(5), width="stretch")


# ── 2단계 ───────────────────────────────────────────────────────────────


def _cols_line(cols: list[str], limit: int = 30) -> str:
    """컬럼 목록 한 줄. 너무 길면 자르되, 자른 사실을 숨기지 않는다."""
    shown = ", ".join(common.esc(c) for c in cols[:limit])
    if len(cols) > limit:
        shown += f" … 외 {len(cols) - limit}개"
    return shown


def render_step2(metrics_cat: dict | None, schema_cat: dict | None) -> None:
    df = st.session_state.df
    if df is None:
        st.caption("1단계에서 파일을 먼저 올리세요.")
        return

    if metrics_cat is None or schema_cat is None:
        st.markdown(common.badge_html("차단", "카탈로그 없음"), unsafe_allow_html=True)
        st.error("카탈로그가 없어 판정할 수 없습니다. export를 먼저 실행하세요.")
        st.code("python catalog/export_catalog.py", language="bash")
        return

    # 1. 테이블 판정 ────────────────────────────────────────────────
    judged = profile_step.judge_table(df, schema_cat)
    st.markdown("#### 1. 테이블 판정")

    if judged["판정가능"]:
        st.markdown(
            common.badge_html("통과", f"{judged['테이블명']} · 일치율 {judged['일치율']:.0%}"),
            unsafe_allow_html=True,
        )
    else:
        st.markdown(common.badge_html("차단", "판정 불가"), unsafe_allow_html=True)

    st.caption(judged["이유"])

    if judged["판정가능"] and judged["테이블명_추정"]:
        # 조용히 추측하지 않는다 (CLAUDE.md 3절).
        st.caption(
            f"테이블명 '{judged['테이블명']}' 은 노트명에서 유도한 **추정값**입니다. "
            "확정하려면 위키 노트에 bq_table 을 적으세요."
        )

    if judged["누락컬럼"]:
        st.markdown(
            common.badge_html("경고", f"누락 컬럼 {len(judged['누락컬럼'])}개"),
            unsafe_allow_html=True,
        )
        st.caption("카탈로그에는 있는데 업로드 파일에 없습니다 — " + _cols_line(judged["누락컬럼"]))

    if judged["추가컬럼"]:
        st.markdown(
            common.badge_html("데이터 없음", f"추가 컬럼 {len(judged['추가컬럼'])}개"),
            unsafe_allow_html=True,
        )
        st.caption("카탈로그에 없는 컬럼입니다(정보용, 계산에 쓰지 않음) — "
                   + _cols_line(judged["추가컬럼"]))

    if not judged["판정가능"]:
        if judged["후보"]:
            st.caption(
                "후보 · "
                + " / ".join(f"{c['테이블명']} {c['일치율']:.0%}" for c in judged["후보"])
            )
        st.error("스키마가 어느 원천 테이블과도 맞지 않아 2단계에서 중단합니다.")
        # 중단이라도 게이트는 그린다 — 왜 확정할 수 없는지 그 자리에서 보여야 한다.
        render_gate2({"차단": ["테이블을 판정하지 못했습니다."], "judged": judged})
        return

    table_name = judged["테이블명"]
    table_info = schema_cat["tables"][table_name]

    # 2. Profile ───────────────────────────────────────────────────
    prof = profile_step.profile_data(df, table_info)
    # 리포트 7장 "입력 데이터 품질" 이 이 결과를 쓴다. 계산이 끝난 뒤에도
    # 재료가 남아 있어야 한계 절을 만들 수 있다.
    st.session_state.profile_result = prof
    st.markdown("#### 2. Profile")

    per, grain = prof["기간"], prof["그레인"]

    if per["컬럼"]:
        기간상태, 기간값 = "통과", f"{per['컬럼']} · {per['최소']} ~ {per['최대']}"
        기간설명 = per.get("비고", f"고유 {per['고유월수']}개월")
    else:
        기간상태, 기간값 = "데이터 없음", "판정 불가"
        기간설명 = per["사유"]

    if prof["결측"]:
        결측상태 = "경고"
        결측값 = f"{prof['결측있는컬럼수']}개 컬럼"
        결측설명 = ", ".join(f"{k} {v:,}" for k, v in prof["결측"].items())
    else:
        결측상태, 결측값, 결측설명 = "통과", "없음", "결측이 있는 컬럼이 없습니다"

    if not grain["검사함"]:
        그레인상태, 그레인값, 그레인설명 = "데이터 없음", "미검사", grain["사유"]
    elif grain["유일함"]:
        그레인상태, 그레인값, 그레인설명 = "통과", "중복 없음", grain["설명"]
    else:
        그레인상태 = "경고"
        그레인값 = f"중복 {grain['중복행수']:,}행"
        그레인설명 = grain["설명"]

    rows = [
        ["행수", f"{prof['행수']:,}", "통과" if prof["행수"] > 0 else "차단",
         "빈 파일이 아닙니다" if prof["행수"] > 0 else "행이 없습니다"],
        ["컬럼 수", f"{prof['컬럼수']}", "통과",
         f"카탈로그 {table_info['컬럼수']}개 대비 일치율 {judged['일치율']:.0%}"],
        ["기간", 기간값, 기간상태, 기간설명],
        ["결측", 결측값, 결측상태, 결측설명],
        ["그레인 중복", 그레인값, 그레인상태, 그레인설명],
    ]
    st.markdown(
        common.html_table(
            ["항목", "값", "판정", "설명"],
            [
                [common.esc(a), common.esc(b), common.badge_html(c), common.esc(d)]
                for a, b, c, d in rows
            ],
        ),
        unsafe_allow_html=True,
    )

    # 3. 지표 판정 ─────────────────────────────────────────────────
    metrics = profile_step.judge_metrics(
        table_name,
        prof["기간"],
        metrics_cat,
        available_columns={str(c).strip() for c in df.columns},
        catalog_columns={str(c["컬럼명"]).strip() for c in table_info.get("컬럼", [])},
    )
    관련 = [m for m in metrics if m["상태"] != profile_step.STATUS_IRRELEVANT]
    무관 = [m for m in metrics if m["상태"] == profile_step.STATUS_IRRELEVANT]
    st.session_state.judged_metrics = metrics

    st.markdown("#### 3. 지표 판정")

    def metric_rows(items: list[dict]) -> list[list[str]]:
        out = []
        for m in items:
            이유 = common.esc(m["이유"])
            if m["부분갱신"]:
                남 = [s for s in m["원천"] if s != table_name]
                이유 = (
                    f'<div style="color:{common.COLOR_WARN};font-weight:600;">'
                    f'{common.esc("·".join(남))}는 갱신되지 않음</div>{이유}'
                )
            out.append(
                [
                    common.esc(m["지표명"]),
                    f'<code>{common.esc(m["metric_id"])}</code>',
                    common.badge_html(m["상태"]),
                    이유,
                    common.esc(" + ".join(m["원천"]) or "-"),
                ]
            )
        return out

    headers = ["지표명", "metric_id", "상태", "이유", "원천"]
    if 관련:
        st.markdown(common.html_table(headers, metric_rows(관련)), unsafe_allow_html=True)
    else:
        st.info(f"'{table_name}' 을 원천으로 쓰는 지표가 없습니다.")

    if 무관:
        with st.expander(f"이 파일과 무관한 지표 {len(무관)}종", expanded=False):
            st.markdown(common.html_table(headers, metric_rows(무관)),
                        unsafe_allow_html=True)

    # 4. 요약 ──────────────────────────────────────────────────────
    확장 = sum(1 for m in 관련 if m["상태"] == profile_step.STATUS_NEED_RANGE)
    미상 = sum(1 for m in 관련 if m["상태"] == profile_step.STATUS_UNKNOWN_PERIOD)
    요약 = (
        f"**계산 대상 {len(관련)}종** (그중 유효구간 확장 필요 {확장}종), "
        f"무관 {len(무관)}종"
    )
    if 미상:
        # 기간을 대조하지 못한 지표를 요약에서 빼면 통과처럼 읽힌다.
        요약 += f" · 기간 판정 불가 {미상}종"
    불가수 = sum(1 for m in 관련 if m["상태"] == profile_step.STATUS_NO_COLUMN)
    if 불가수:
        요약 += f" · 계산불가(컬럼 없음) {불가수}종"
    st.markdown("#### 4. 요약")
    st.markdown(요약)
    made = (metrics_cat.get("_meta") or {}).get("생성일시", "?")
    st.caption(
        f"카탈로그 {made} 기준 지표 {len(metrics)}종으로 판정했습니다."
    )

    # ── 게이트 ────────────────────────────────────────────────────
    부분갱신 = [m for m in 관련 if m["부분갱신"]]
    불가 = [m for m in 관련 if m["상태"] == profile_step.STATUS_NO_COLUMN]
    가능 = [m for m in 관련 if m["상태"] != profile_step.STATUS_NO_COLUMN]

    차단 = []
    if not 관련:
        차단.append(f"'{table_name}' 을 원천으로 쓰는 지표가 없어 계산할 것이 없습니다.")
    elif not 가능:
        # 쓸 수 있는 지표가 하나도 없으면 진행할 이유가 없다.
        없는컬럼 = sorted({c for m in 불가 for c in (m.get("누락컬럼") or [])})
        차단.append(
            f"계산 대상 {len(관련)}종이 모두 계산불가입니다. "
            f"없는 컬럼 · {', '.join(없는컬럼)}"
        )

    render_gate2(
        {
            "차단": 차단,
            "judged": judged,
            "prof": prof,
            "table_name": table_name,
            "관련": 관련,
            "무관": 무관,
            "확장필요": [m for m in 가능 if m["상태"] == profile_step.STATUS_NEED_RANGE],
            "부분갱신": 부분갱신,
            "가능": 가능,
            "불가": 불가,
            "카탈로그생성일시": made,
            "metrics_cat": metrics_cat,
            "지표수": len(metrics),
        }
    )



# ── 게이트 1 (2단계 뒤) ──────────────────────────────────────────────────
# CLAUDE.md 2절: 승인 없이 다음 단계로 넘어가지 않는다. 승인은 되돌릴 수 있고,
# 각 승인 시점과 승인 대상을 기록한다.


def _new_run_dir() -> Path:
    """실행 단위 폴더를 만든다.

    이름에 현재 시각을 쓰는 것은 '계산에 현재 시각을 쓰지 않는다'(CLAUDE.md 5-5)에
    어긋나지 않는다 — 계산 입력이 아니라 실행 기록이기 때문이다. 같은 분에 두 번
    확정해도 이전 실행을 덮어쓰지 않도록 뒤에 번호를 붙인다 (CLAUDE.md 8절).
    """
    stamp = datetime.now().strftime("run_%Y%m%d_%H%M")
    d, i = config.OUTPUTS_DIR / stamp, 2
    while d.exists():
        d = config.OUTPUTS_DIR / f"{stamp}_{i}"
        i += 1
    d.mkdir(parents=True)
    return d


def _confirm(ctx: dict) -> None:
    now = datetime.now().isoformat(timespec="seconds")
    run_dir = _new_run_dir()

    # 원본을 그대로 복사한다. df 를 다시 쓰면 인코딩·서식이 바뀌어 재현이 깨진다.
    src_name = Path(st.session_state.filename or "upload.csv").name
    (run_dir / src_name).write_bytes(st.session_state.filebytes or b"")

    per = ctx["prof"]["기간"]
    확장 = ctx["확장필요"]
    승인 = bool(st.session_state.get("range_ext_ok"))

    prof = ctx["prof"]
    log_step.start(run_dir)
    log_step.record(run_dir, log_step.S_CATALOG, {
        "생성일시": ctx["카탈로그생성일시"],
        "지표수": ctx["지표수"],
        "테이블수": ((common.load_catalog(config.SCHEMA_CATALOG_PATH) or {})
                  .get("_meta") or {}).get("항목수"),
        "인사이트수": ((common.load_catalog(config.INSIGHTS_CATALOG_PATH) or {})
                   .get("_meta") or {}).get("항목수"),
    })
    log_step.record(run_dir, log_step.S_INTAKE, {
        "파일명": src_name,
        "크기bytes": st.session_state.filesize,
        "행수": prof["행수"],
        "컬럼수": prof["컬럼수"],
        "인코딩": st.session_state.encoding,
        "업로드시각": st.session_state.get("uploaded_at"),
    })
    log_step.record(run_dir, log_step.S_JUDGE, {
        "테이블": ctx["table_name"],
        "테이블명_추정": ctx["judged"]["테이블명_추정"],
        "일치율": ctx["judged"]["일치율"],
        "기간컬럼": per.get("컬럼"),
        "기간": f"{per['최소']} ~ {per['최대']}" if per.get("컬럼") else None,
        # profile 의 결측은 {컬럼명: 건수} dict 다. 리스트로 다루면 문자열을
        # dict 처럼 읽어 터진다 — 결측이 있는 파일에서만 드러났다(2026-08-22).
        "결측": {k: int(v) for k, v in (prof.get("결측") or {}).items() if v},
        "그레인중복": (prof.get("그레인") or {}).get("중복행수"),
        "계산대상지표": [
            {"metric_id": m["metric_id"], "지표명": m["지표명"], "상태": m["상태"]}
            for m in ctx["관련"]
        ],
        "부분갱신지표": [
            {"metric_id": m["metric_id"],
             "갱신되지_않는_원천": [x for x in m["원천"] if x != ctx["table_name"]]}
            for m in ctx["부분갱신"]
        ],
    })
    log_step.record(run_dir, log_step.S_GATE1, {
        "상태": "확정",
        "확정시각": now,
        "유효구간확장_필요": bool(확장),
        "유효구간확장_승인": 승인 if 확장 else None,
        "유효구간확장_승인시각": now if (확장 and 승인) else None,
        "유효구간확장_대상": [m["metric_id"] for m in 확장],
        "비고": "확장은 이번 실행에만 적용되며 위키 정의서는 변경되지 않는다",
    })

    st.session_state.run_dir = str(run_dir)
    st.session_state.last_run_dir = str(run_dir)
    st.session_state.approved = True
    st.session_state.approved_at = now
    st.session_state.range_ext_at = now if (확장 and 승인) else None
    st.session_state.step = 3


def _cancel() -> None:
    """승인을 되돌린다. run 폴더는 지우지 않고 취소 사실을 기록에 남긴다."""
    run_dir = st.session_state.run_dir
    if run_dir:
        log_step.amend(run_dir, log_step.S_GATE1, {
            "상태": "확정 취소됨",
            "취소시각": datetime.now().isoformat(timespec="seconds"),
        })
    st.session_state.approved = False
    st.session_state.approved_at = None
    st.session_state.run_dir = None
    st.session_state.range_ext_at = None
    for k in ("val_result", "val_error", "val_for_run",
              "confirmed5", "confirmed5_at", "checked5",
              "report_md", "report_error", "report_for_run", "report_warn",
              "report_meta", "pdf_error", "manual_state",
              "email_draft", "email_error", "email_for_run"):
        st.session_state[k] = None
    for k in (f"chk5_{i}" for i in range(4)):
        st.session_state.pop(k, None)
    st.session_state.step = 2


def render_gate2(ctx: dict) -> None:
    st.divider()
    st.markdown("#### 게이트 · 지표 확인 후 확정")

    if st.session_state.approved and st.session_state.run_dir:
        st.markdown(common.badge_html("확정됨", "확정 완료"), unsafe_allow_html=True)
        st.caption(f"확정 시각 · {st.session_state.approved_at}")
        st.caption(f"실행 폴더 · {st.session_state.run_dir}")
        if st.session_state.range_ext_at:
            st.caption(f"유효구간 확장 승인 · {st.session_state.range_ext_at} (이번 실행에만)")
        if st.button("확정 취소", key="cancel_gate2"):
            _cancel()
            st.rerun()
        st.caption("취소해도 이미 만들어진 run 폴더는 지우지 않습니다. 기록은 남습니다.")

        st.divider()
        st.markdown("#### 5. 지표 계산")
        _run_calculation(ctx)
        render_calc_result(ctx)

        if st.session_state.cmp_df is not None or st.session_state.cmp_error:
            st.divider()
            st.markdown("#### 6. 전월 대비")
            render_comparison(ctx)
        return

    judged = ctx["judged"]
    차단 = ctx["차단"]
    확장 = ctx.get("확장필요") or []
    부분 = ctx.get("부분갱신") or []

    # 확정 전 요약 ────────────────────────────────────────────────
    with st.container(border=True):
        prof = ctx.get("prof") or {}
        per = (prof.get("기간") or {})
        기간 = f"{per['최소']} ~ {per['최대']}" if per.get("컬럼") else "판정 불가"
        rows = [
            ["대상 파일", st.session_state.filename or "-"],
            ["판정 테이블",
             (ctx.get("table_name") or "판정 불가")
             + (" (테이블명 추정)" if judged.get("테이블명_추정") else "")],
            ["기간", 기간 + (f"  ·  {per['컬럼']}" if per.get("컬럼") else "")],
            ["행수", f"{prof.get('행수', 0):,}"],
            ["계산 대상 지표", f"{len(ctx.get('관련') or [])}종"],
            ["계산 가능", f"{len(ctx.get('가능') or [])}종"],
            ["계산불가(컬럼 없음)", f"{len(ctx.get('불가') or [])}종"],
            ["유효구간 확장 필요", f"{len(확장)}종"],
            ["부분 갱신", f"{len(부분)}종"],
            ["사용한 카탈로그", ctx.get("카탈로그생성일시", "-")],
        ]
        st.markdown(
            common.html_table(
                ["항목", "값"],
                [[common.esc(a), common.esc(b)] for a, b in rows],
            ),
            unsafe_allow_html=True,
        )

    # 유효구간 확장 승인 ──────────────────────────────────────────
    확장승인 = True
    if 확장:
        st.markdown(
            common.badge_html("경고", f"유효구간 확장 필요 {len(확장)}종"),
            unsafe_allow_html=True,
        )
        st.caption("대상 · " + ", ".join(m["metric_id"] for m in 확장))
        확장승인 = st.checkbox(
            "유효구간 확장을 승인합니다 (이번 실행에만 적용)", key="range_ext_ok"
        )
        st.caption(
            "위키의 지표 정의서는 변경되지 않습니다. 이번 실행에만 유효구간 밖 기간을 "
            "계산하며, 그 사실과 대상 지표가 run_log.json 과 리포트에 명시됩니다."
        )

    # 계산불가 — 일부만 계산할지 확인 ────────────────────────────
    불가 = ctx.get("불가") or []
    가능 = ctx.get("가능") or []
    부분계산승인 = True
    if 불가 and 가능:
        st.markdown(
            common.badge_html("계산불가", f"계산불가 {len(불가)}종"),
            unsafe_allow_html=True,
        )
        없는컬럼 = sorted({c for m in 불가 for c in (m.get("누락컬럼") or [])})
        st.caption(
            f"업로드 파일에 {', '.join(없는컬럼)} 이(가) 없어 "
            + ", ".join(m["metric_id"] for m in 불가)
            + " 을(를) 계산할 수 없습니다."
        )
        부분계산승인 = st.checkbox(
            f"일부만 계산합니다 — 계산 가능한 {len(가능)}종만 진행 (계산불가 {len(불가)}종 제외)",
            key="partial_ok",
        )
        st.caption(
            "제외된 지표는 리포트에 '계산불가'로 남고, 어느 컬럼이 없어서 빠졌는지 "
            "run_log.json 에 기록됩니다. 빈 값이나 0 으로 채우지 않습니다."
        )

    # 부분 갱신 경고 (차단하지 않음) ────────────────────────────────
    if 부분:
        st.markdown(
            common.badge_html("경고", f"부분 갱신 {len(부분)}종"),
            unsafe_allow_html=True,
        )
        미갱신 = sorted({x for m in 부분 for x in m["원천"] if x != ctx.get("table_name")})
        st.caption(
            f"{', '.join(미갱신)} 은(는) 이번 업로드로 갱신되지 않습니다. "
            "기존 테이블과 조인해 계산하므로 값이 최신이 아닐 수 있습니다. "
            "진행은 막지 않습니다."
        )

    # 확정 버튼 ──────────────────────────────────────────────────
    disabled = bool(차단) or (bool(확장) and not 확장승인) or not 부분계산승인
    if st.button(
        "이 판정으로 계산 진행", type="primary", disabled=disabled, key="confirm_gate2"
    ):
        _confirm(ctx)
        st.rerun()

    if 차단:
        st.markdown(common.badge_html("차단", "확정할 수 없음"), unsafe_allow_html=True)
        for r in 차단:
            st.error(r)
    elif 확장 and not 확장승인:
        st.caption("유효구간 확장을 승인해야 확정할 수 있습니다.")
    elif not 부분계산승인:
        st.caption("일부만 계산할지 확인해야 확정할 수 있습니다.")




def _collect_coverage(ctx, 관련, client, table_datasets) -> dict:
    """부분 갱신으로 남겨진 테이블이 언제까지 데이터를 갖고 있는지 조회한다.

    "customers 는 churn_date 최대 2024-12-28" 같은 안내를 코드에 적어 두면
    원천이 갱신된 뒤 거짓말이 된다. 그래서 실제 값을 물어본다.
    """
    schema = common.load_catalog(config.SCHEMA_CATALOG_PATH) or {}
    tables = schema.get("tables") or {}
    업로드 = ctx["table_name"]
    미갱신 = sorted({t for m in 관련 for t in (m.get("원천") or []) if t != 업로드})

    out = {}
    for t in 미갱신:
        info = tables.get(t) or {}
        cols = [c["컬럼명"] for c in info.get("컬럼", [])
                if profile_step._is_period_column(c["컬럼명"])]
        prefix = (table_datasets or {}).get(t) or calc_step.dataset_ref(client)
        try:
            out[t] = calc_step.date_coverage(client, t, prefix, cols)
        except Exception as e:  # 안내용이라 실패해도 계산을 막지 않는다
            out[t] = {"_오류": f"{type(e).__name__}: {e}"}
    return out



def _reference_month(client, tables, table_datasets, schema_tables) -> str | None:
    """원천 테이블이 실제로 갖고 있는 가장 최근 월.

    유효구간의 끝을 그대로 믿지 않고 **데이터에 물어본다** — 기간 컬럼의
    MAX 를 조회해 그 달을 쓴다 (부분 갱신 안내가 MAX(churn_date) 를 조회하는
    것과 같은 방식).

    원천이 여러 개면 **가장 이른 최댓값**을 쓴다. 조인해서 계산하므로 모든
    원천이 덮는 달이어야 값이 성립한다.
    """
    months = []
    for t in tables:
        info = schema_tables.get(t) or {}
        cols = [c["컬럼명"] for c in info.get("컬럼", [])
                if profile_step._is_period_column(c["컬럼명"])]
        prefix = (table_datasets or {}).get(t) or calc_step.dataset_ref(client)
        cov = calc_step.date_coverage(client, t, prefix, cols)
        ms = [profile_step._to_month(v) for k, v in cov.items() if not k.startswith("_")]
        ms = [m for m in ms if m]
        if ms:
            months.append(max(ms))
    return min(months) if months else None


def _collect_card_reference(ctx, 관련, client, table_datasets) -> dict:
    """카드에 세울 지표 중 이번 계산에 없는 것을 원본 테이블로 따로 구한다.

    "이번 업로드로 갱신됐는가"와 "값이 얼마인가"는 다른 질문이다. 업로드가
    usage_history 뿐이어도 active_customers_contract 의 최신값은 여전히
    존재하며, 그 값을 비워 두면 대시보드가 정보를 잃는다.

    다만 이번 계산값과 **같은 것처럼 보이면 안 된다.** 여기서 구한 값은
    화면에서 slate 로 표시하고 어느 달 기준인지 함께 밝힌다.

    스테이징을 쓰지 않고(원본 테이블), override 도 하지 않는다. 유효구간
    밖이면 값을 만들지 않고 그대로 비워 둔다.
    """
    specs = (ctx["metrics_cat"].get("metrics") or {})
    schema_tables = ((common.load_catalog(config.SCHEMA_CATALOG_PATH) or {})
                     .get("tables") or {})
    계산됨 = {m["metric_id"] for m in 관련}
    빠진 = [mid for mid in DASHBOARD_CARDS if mid in specs and mid not in 계산됨]

    out: dict[str, dict] = {}
    for mid in 빠진:
        try:
            sources = sorted(profile_step._resolve_sources(mid, specs))
            month = _reference_month(client, sources, table_datasets, schema_tables)
            if not month:
                out[mid] = {"사유": "원천 테이블에서 기간 컬럼을 찾지 못했습니다."}
                continue
            # 유효구간을 넘어서까지 계산하지 않는다. override 없이 낼 수 있는
            # 가장 최근 달로 맞춘다.
            rng = calc_step._parse_range(specs[mid].get("유효구간"))
            if rng and month > rng[1]:
                month = rng[1]

            prev = compare_step.previous_month(month)
            # _months 는 2원소 목록을 (시작, 끝) 구간으로 읽는다. 오름차순으로 준다.
            df = calc_step.calculate(
                [{"metric_id": mid}], [prev, month], {}, client,
                override=False, metrics_catalog=ctx["metrics_cat"],
                table_datasets=table_datasets,
            )
            cur_row = df[df["month"] == month]
            prev_row = df[df["month"] == prev]
            rec = {
                "month": month,
                "전월": prev,
                "원천": sources,
                "value": None,
                "prev_value": None,
                "status": None,
            }
            if len(cur_row):
                r = cur_row.iloc[0]
                rec["status"] = r["status"]
                if pd.notna(r["value"]):
                    rec["value"] = float(r["value"])
                else:
                    rec["사유"] = r["이유"] or f"{month} 값을 내지 못했습니다."
            if len(prev_row) and pd.notna(prev_row.iloc[0]["value"]):
                rec["prev_value"] = float(prev_row.iloc[0]["value"])
            out[mid] = rec
        except Exception as e:  # 참조값이라 실패해도 본 계산을 막지 않는다
            out[mid] = {"사유": f"{type(e).__name__}: {e}"}
    return out


# ── 계산 실행 (게이트 확정 직후) ─────────────────────────────────────────

# 인증·프로젝트 문제로 보이는 신호. 이 경우엔 지표를 하나도 못 돌리므로
# 중단하고 해결 명령을 보여준다.
_AUTH_SIGNS = (
    "DefaultCredentialsError",
    "could not automatically determine credentials",
    "was not passed and could not be determined",
    "Reauthentication is needed",
    "invalid_grant",
    "Request had invalid authentication credentials",
    "PermissionDenied",
    "403",
)


def _auth_problem(exc: Exception) -> bool:
    blob = f"{type(exc).__name__}: {exc}"
    return any(sign.lower() in blob.lower() for sign in _AUTH_SIGNS)


def _run_calculation(ctx: dict) -> None:
    """확정된 판정으로 지표를 계산한다. run 폴더 하나당 한 번만 돈다."""
    run_dir = st.session_state.run_dir
    if st.session_state.calc_for_run == run_dir:
        return

    관련 = ctx.get("가능") or ctx.get("관련") or []
    per = (ctx.get("prof") or {}).get("기간") or {}
    months = calc_step._months(per)
    staging_map = {ctx["table_name"]: f"{config.STAGING_PREFIX}{ctx['table_name']}"}

    st.session_state.calc_df = None
    st.session_state.calc_error = None
    try:
        with st.spinner("스테이징 적재 중…"):
            client = calc_step.get_client()
            # 원천 테이블이 어느 데이터셋에 있는지 BigQuery 에 물어본다.
            table_datasets = calc_step.discover_table_datasets(client)
            calc_step.load_staging(st.session_state.df, ctx["table_name"], client)
        qlog: list[dict] = []
        with st.spinner(f"지표 계산 중… {len(관련)}종 × {len(months)}개월"):
            df = calc_step.calculate(
                관련,
                per,
                staging_map,
                client,
                override=bool(st.session_state.range_ext_at),
                metrics_catalog=ctx["metrics_cat"],
                table_datasets=table_datasets,
                query_log=qlog,
            )
        for q in qlog:
            q["구분"] = "당월"
        st.session_state.calc_sql = qlog
    except Exception as e:
        st.session_state.calc_error = {
            "인증": _auth_problem(e),
            "메시지": f"{type(e).__name__}: {e}",
        }
    else:
        st.session_state.calc_df = df
        st.session_state.calc_month = months[-1] if months else None
        st.session_state.table_name = ctx["table_name"]
        st.session_state.coverage = _collect_coverage(
            ctx, 관련, client, table_datasets
        )
        st.session_state.card_reference = _collect_card_reference(
            ctx, 관련, client, table_datasets
        )
        쓴테이블 = sorted({t for m in 관련 for t in (m.get("원천") or [])})
        st.session_state.calc_tables = {
            t: (
                f"{ctx['table_name']} → {config.BQ_DATASET}.{config.STAGING_PREFIX}{t} (이번 업로드)"
                if t == ctx["table_name"]
                else table_datasets.get(t, "찾지 못함")
            )
            for t in 쓴테이블
        }
        out = Path(run_dir) / "metrics.csv"
        # Excel 에서 한글이 깨지지 않게 BOM 을 붙인다.
        df.to_csv(out, index=False, encoding="utf-8-sig")
        _append_run_log(run_dir, df, months, ctx.get("불가") or [])
        _run_comparison(ctx, df, months, client, table_datasets, run_dir)
    st.session_state.calc_for_run = run_dir


def _append_run_log(run_dir: str, df, months: list[str], 불가: list[dict] | None = None) -> None:
    """2단계 계산 결과를 기록한다. 지표별 값·상태를 그대로 남긴다 —
    metrics.csv 를 잃어도 무엇이 얼마였는지 여기 남아 있어야 한다."""
    counts = df["status"].value_counts().to_dict() if len(df) else {}
    log_step.record(run_dir, log_step.S_CALC, {
        "실행시각": datetime.now().isoformat(timespec="seconds"),
        "대상월": months,
        "스테이징테이블": (config.STAGING_PREFIX + str(st.session_state.table_name)
                    if st.session_state.table_name else None),
        "행수": int(len(df)),
        "상태별": {str(k): int(v) for k, v in counts.items()},
        "결과파일": "metrics.csv",
        "지표별": [
            {"metric_id": r["metric_id"], "값": (None if pd.isna(r["value"])
                                              else float(r["value"])),
             "상태": r["status"], "표본": (None if pd.isna(r["sample_size"])
                                        else int(r["sample_size"]))}
            for _i, r in df.iterrows()
        ] if len(df) else [],
        "제외지표": [
            {"metric_id": m["metric_id"], "사유": "컬럼 없음",
             "누락컬럼": m.get("누락컬럼") or []}
            for m in (불가 or [])
        ],
    })


def _render_calc_error(err: dict) -> None:
    st.markdown(common.badge_html("차단", "계산 중단"), unsafe_allow_html=True)
    if err["인증"]:
        st.error("BigQuery 인증에 실패했습니다. 아래를 실행한 뒤 다시 시도하세요.")
        st.code(
            "gcloud auth application-default login"
            + chr(10)
            + "gcloud auth application-default set-quota-project <프로젝트ID>",
            language="bash",
        )
        st.caption(
            f"config.BQ_PROJECT 는 현재 {config.BQ_PROJECT!r} 입니다. "
            "None 이면 ADC 기본 프로젝트를 쓰므로, 기본 프로젝트가 없으면 "
            "config.py 에 프로젝트 ID를 직접 적어야 합니다."
        )
    else:
        st.error("계산을 시작하지 못했습니다.")
    st.caption(err["메시지"])


def render_calc_result(ctx: dict) -> None:
    if st.session_state.calc_error:
        _render_calc_error(st.session_state.calc_error)
        return

    df = st.session_state.calc_df
    if df is None or not len(df):
        st.caption("계산 결과가 없습니다.")
        return

    specs = (ctx["metrics_cat"].get("metrics") or {})
    month = st.session_state.calc_month
    cur = df[df["month"] == month] if month else df

    # 요약 카드 ──────────────────────────────────────────────────
    n = cur["status"].value_counts()
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("계산 성공", f"{int(n.get(calc_step.ST_OK, 0))}종")
    c2.metric("구간확장", f"{int(n.get(calc_step.ST_EXTENDED, 0))}종")
    c3.metric("표본부족", f"{int(n.get(calc_step.ST_SMALL_SAMPLE, 0))}종")
    c4.metric("계산오류", f"{int(n.get(calc_step.ST_ERROR, 0))}종")

    기타 = {
        k: int(v) for k, v in n.items()
        if k not in (calc_step.ST_OK, calc_step.ST_EXTENDED,
                     calc_step.ST_SMALL_SAMPLE, calc_step.ST_ERROR)
    }
    if 기타:
        st.caption("그 외 · " + ", ".join(f"{k} {v}종" for k, v in 기타.items()))
    st.caption(
        f"대상 월 {month} 기준입니다. {len(df['month'].unique())}개월 전체 결과는 "
        "run 폴더의 metrics.csv 에 있습니다."
    )
    # 어느 테이블을 어디서 읽었는지 밝힌다 — 데이터셋이 흩어져 있어 조용히 넘기면
    # 나중에 값이 이상할 때 원인을 못 찾는다.
    if st.session_state.calc_tables:
        with st.expander("읽은 테이블 위치", expanded=False):
            st.markdown(
                common.html_table(
                    ["테이블", "위치"],
                    [[common.esc(k), common.esc(v)]
                     for k, v in st.session_state.calc_tables.items()],
                ),
                unsafe_allow_html=True,
            )

    # 결과 표 ────────────────────────────────────────────────────
    rows = []
    for _, r in cur.iterrows():
        spec = specs.get(r["metric_id"], {})
        이름 = common.esc(r["지표명"])
        if r["부분갱신"]:
            이름 += (
                f' <span style="color:{common.COLOR_WARN};font-size:0.72rem;'
                f'font-weight:700;">부분갱신</span>'
            )
        rows.append(
            [
                이름,
                common.esc(common.format_metric(r["value"], spec, specs)),
                common.esc(f"{int(r['sample_size']):,}" if pd.notna(r["sample_size"]) else "-"),
                common.badge_html(r["status"]),
                common.esc(r["원천"]),
            ]
        )
    st.markdown(
        common.html_table(["지표명", "값", "표본", "상태", "원천"], rows),
        unsafe_allow_html=True,
    )

    render_sql_section()

    문제 = cur[cur["이유"] != ""]
    if len(문제):
        with st.expander(f"상태 사유 {len(문제)}건", expanded=False):
            st.markdown(
                common.html_table(
                    ["지표", "상태", "사유"],
                    [
                        [common.esc(r["metric_id"]), common.badge_html(r["status"]),
                         common.esc(r["이유"])]
                        for _, r in 문제.iterrows()
                    ],
                ),
                unsafe_allow_html=True,
            )



def _run_comparison(ctx, df, months, client, table_datasets, run_dir) -> None:
    """전월을 계산해 당월과 비교한다.

    비교가 실패해도 당월 계산 결과는 그대로 둔다 — 이미 나온 값을 비교
    실패 때문에 버릴 이유가 없다. 실패 사실은 화면에 남긴다.
    """
    if not months:
        return
    관련 = ctx.get("가능") or ctx.get("관련") or []
    try:
        prev_month = compare_step.previous_month(months[-1])
        plog: list[dict] = []
        with st.spinner(f"전월({prev_month}) 계산 중…"):
            prev_df = compare_step.calc_previous(
                [m["metric_id"] for m in 관련],
                prev_month,
                client,
                metrics_catalog=ctx["metrics_cat"],
                table_datasets=table_datasets,
                query_log=plog,
            )
        for q in plog:
            q["구분"] = "전월"
        st.session_state.calc_sql = (st.session_state.calc_sql or []) + plog
        cmp_df = compare_step.compare(
            df[df["month"] == months[-1]],
            prev_df,
            metrics_catalog=ctx["metrics_cat"],
        )
    except Exception as e:
        st.session_state.cmp_error = f"{type(e).__name__}: {e}"
        return
    cmp_df.to_csv(Path(run_dir) / "comparison.csv", index=False, encoding="utf-8-sig")
    if st.session_state.calc_sql:
        (Path(run_dir) / "queries.json").write_text(
            json.dumps(st.session_state.calc_sql, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    st.session_state.cmp_df = cmp_df
    st.session_state.cmp_month = prev_month


def _delta_cell(row, spec, specs) -> str:
    """변화 칸. 비율 지표는 퍼센트포인트, 나머지는 방향 화살표 + 절대값."""
    pp = row["퍼센트포인트변화"]
    if pp is not None and not pd.isna(pp):
        return common.esc(f"{pp:+.1f}%p")
    d = row["절대변화"]
    if d is None or pd.isna(d):
        return "-"
    화살표 = "▲" if d > 0 else ("▼" if d < 0 else "―")
    return common.esc(f"{화살표} {common.format_metric(abs(d), spec, specs)}")


def _rate_cell(row) -> str:
    """변화율 칸. 색은 **방향만** 나타낸다 — 좋고 나쁨의 판단이 아니다."""
    r = row["상대변화율"]
    if r is None or pd.isna(r):
        return f'<span style="color:{common.COLOR_NONE};">-</span>'
    color = (
        common.COLOR_PASS if r > 0 else common.COLOR_BLOCK if r < 0 else common.COLOR_NONE
    )
    return f'<span style="color:{color};font-weight:600;">{r:+.1f}%</span>'


def render_comparison(ctx: dict) -> None:
    if st.session_state.cmp_error:
        st.markdown(common.badge_html("경고", "전월 비교 실패"), unsafe_allow_html=True)
        st.caption("당월 계산 결과는 그대로 유효합니다. " + st.session_state.cmp_error)
        return

    cmp_df = st.session_state.cmp_df
    if cmp_df is None or not len(cmp_df):
        return

    specs = ctx["metrics_cat"].get("metrics") or {}
    당월, 전월 = st.session_state.calc_month, st.session_state.cmp_month
    가능 = int((cmp_df["비교상태"] == compare_step.CMP_OK).sum())
    st.caption(
        f"당월 {당월} ↔ 전월 {전월} · 비교 가능 {가능}종 / "
        f"비교 불가 {len(cmp_df) - 가능}종. 전월은 원본 테이블로 계산했습니다."
    )

    rows = []
    for _, r in cmp_df.iterrows():
        spec = specs.get(r["metric_id"], {})
        불가 = r["비교상태"] != compare_step.CMP_OK
        변화 = (
            common.badge_html("비교 불가") if 불가 else _delta_cell(r, spec, specs)
        )
        rows.append(
            [
                common.esc(r["지표명"]),
                common.esc(common.format_metric(r["당월"], spec, specs)),
                common.esc(common.format_metric(r["전월"], spec, specs)),
                변화,
                '<span style="color:%s;">-</span>' % common.COLOR_NONE if 불가 else _rate_cell(r),
            ]
        )
    st.markdown(
        common.html_table(["지표명", "당월", "전월", "변화", "변화율"], rows),
        unsafe_allow_html=True,
    )
    st.caption(
        "변화율 색은 **방향만** 나타냅니다 — 증가 emerald · 감소 rose. "
        "증가가 좋은지 나쁜지는 판단하지 않으며, 해석은 리포트에서 사람이 씁니다."
    )

    사유 = cmp_df[(cmp_df["비교상태"] != compare_step.CMP_OK) & (cmp_df["이유"] != "")]
    if len(사유):
        with st.expander(f"비교 불가 사유 {len(사유)}건", expanded=False):
            st.markdown(
                common.html_table(
                    ["지표", "사유"],
                    [[common.esc(x["metric_id"]), common.esc(x["이유"])]
                     for _, x in 사유.iterrows()],
                ),
                unsafe_allow_html=True,
            )



# ── 3단계 (검증) ────────────────────────────────────────────────────────


def _run_validation(metrics_cat: dict | None) -> None:
    """전월 대비까지 끝난 뒤 검증을 돌린다. run 폴더 하나당 한 번만."""
    run_dir = st.session_state.run_dir
    if not run_dir or st.session_state.val_for_run == run_dir:
        return
    try:
        with st.spinner("검증 실행 중…"):
            result = validate_step.validate(
                st.session_state.calc_df,
                st.session_state.cmp_df,
                metrics_catalog=metrics_cat,
                target_month=st.session_state.calc_month,
            )
    except Exception as e:
        st.session_state.val_error = f"{type(e).__name__}: {e}"
    else:
        st.session_state.val_result = result
        (Path(run_dir) / "validation.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        # 차단이면 4단계로 넘기지 않는다. 우회 수단을 만들지 않는다.
        if result["판정"] != validate_step.SEV_BLOCK:
            st.session_state.step = max(st.session_state.step, 4)
    st.session_state.val_for_run = run_dir


def _render_val_table(items: list[dict]) -> None:
    st.markdown(
        common.html_table(
            ["검증", "대상", "판정", "상세"],
            [
                [common.esc(i["검증"]), common.esc(i["대상"]),
                 common.badge_html(i["판정"]), common.esc(i["상세"])]
                for i in items
            ],
        ),
        unsafe_allow_html=True,
    )


def render_step3(metrics_cat: dict | None) -> None:
    if not st.session_state.approved or st.session_state.calc_df is None:
        st.caption("2단계 확정과 계산이 끝나야 검증할 수 있습니다.")
        return

    _run_validation(metrics_cat)

    if st.session_state.val_error:
        st.markdown(common.badge_html("차단", "검증 실행 실패"), unsafe_allow_html=True)
        st.error(st.session_state.val_error)
        return

    result = st.session_state.val_result
    if not result:
        return

    요약, 판정 = result["요약"], result["판정"]

    # 1. 전체 판정 ─────────────────────────────────────────────────
    색 = common.status_color(판정)
    꼬리 = f"차단 {요약[validate_step.SEV_BLOCK]}건, 경고 {요약[validate_step.SEV_WARN]}건"
    if 요약[validate_step.SEV_UNKNOWN]:
        꼬리 += f", 확인불가 {요약[validate_step.SEV_UNKNOWN]}건"
    st.markdown(
        f'<div style="display:flex;align-items:center;gap:14px;padding:14px 18px;'
        f'border-radius:10px;background:{색}14;border:1px solid {색}59;">'
        f'<span style="font-size:1.5rem;font-weight:800;color:{색};">{판정}</span>'
        f'<span style="font-size:0.95rem;color:{색};">{꼬리}</span></div>',
        unsafe_allow_html=True,
    )
    st.caption(
        f"대상 월 {result['대상월']} · 통과 {요약[validate_step.SEV_PASS]}건"
    )
    render_threshold_note(result)

    # 2. 항목별 결과 ───────────────────────────────────────────────
    문제 = [i for i in result["항목"]
          if i["판정"] in (validate_step.SEV_BLOCK, validate_step.SEV_WARN)]
    확인불가 = [i for i in result["항목"] if i["판정"] == validate_step.SEV_UNKNOWN]
    통과 = [i for i in result["항목"] if i["판정"] == validate_step.SEV_PASS]

    if 문제:
        st.markdown("**경고·차단 항목**")
        _render_val_table(문제)
    if 확인불가:
        st.markdown("**확인불가 항목** — 검사에 필요한 재료가 없어 검사하지 못했습니다")
        _render_val_table(확인불가)
    if 통과:
        with st.expander(f"통과 항목 {len(통과)}건", expanded=False):
            _render_val_table(통과)

    # 3. 자동 검증하지 않은 항목 ──────────────────────────────────
    render_not_automated(result)

    # 4. 차단이면 여기서 멈춘다 ────────────────────────────────────
    if 판정 == validate_step.SEV_BLOCK:
        st.divider()
        st.markdown(common.badge_html("차단", "4단계로 진행할 수 없습니다"),
                    unsafe_allow_html=True)
        for i in [x for x in result["항목"] if x["판정"] == validate_step.SEV_BLOCK]:
            st.error(f"{i['검증']} · {i['대상']} — {i['상세']}")
        st.caption(
            "차단을 우회하는 수단은 두지 않습니다. 원인을 고쳐 2단계부터 다시 실행하세요."
        )



def render_sql_section() -> None:
    """계산에 실제로 쓴 SQL. 기본은 접어 두고 필요할 때 펼쳐 본다.

    같은 지표는 달이 바뀌어도 SQL 이 같고 **파라미터만 다르다**. 96 개를 그대로
    나열하면 읽을 수 없으므로 SQL 원문으로 묶고, 어떤 파라미터로 몇 번 돌았는지
    함께 보여 준다. 무엇을 보냈는지 숨기지 않으면서 읽을 수 있게 하려는 것이다.
    """
    log = st.session_state.calc_sql
    if not log:
        return

    묶음: dict[str, dict] = {}
    for q in log:
        key = q["sql"]
        g = 묶음.setdefault(key, {"sql": key, "실행": [], "지표": [], "구분": set()})
        g["실행"].append(q)
        if q["metric_id"] not in g["지표"]:
            g["지표"].append(q["metric_id"])
        g["구분"].add(q.get("구분", "당월"))

    with st.expander(f"실행한 SQL {len(묶음)}개 (총 {len(log)}회 실행)", expanded=False):
        st.caption(
            "정의서의 원천·집계·조인·조건으로 조립한 실제 쿼리입니다. "
            "스테이징 테이블에는 논리 이름으로 별칭을 달아, 정의서의 SQL 조각을 "
            "고치지 않고 그대로 씁니다."
        )
        for i, g in enumerate(묶음.values(), 1):
            역할 = g["실행"][0].get("역할", "")
            달 = sorted({q["month"] for q in g["실행"]})
            기간 = 달[0] if len(달) == 1 else f"{달[0]} ~ {달[-1]} ({len(달)}개월)"
            st.markdown(
                f"**{i}. {', '.join(g['지표'])}**"
                f"{f' · {역할}' if 역할 and 역할 != '본체' else ''}"
                f" · {' / '.join(sorted(g['구분']))} · {기간} · {len(g['실행'])}회"
            )
            st.code(g["sql"], language="sql")
            보기 = g["실행"][0].get("파라미터") or {}
            if 보기:
                예 = ", ".join(f"@{k} = {v}" for k, v in 보기.items())
                st.caption(f"파라미터(첫 실행 {g['실행'][0]['month']}) · {예}")
            else:
                st.caption("파라미터 없음")



# ── 4단계 (대시보드) ────────────────────────────────────────────────────


def _cmp_row(mid: str):
    """전월 비교 결과에서 이 지표의 행. 없으면 None."""
    cmp_df = st.session_state.cmp_df
    if cmp_df is None or not len(cmp_df):
        return None
    hit = cmp_df[cmp_df["metric_id"] == mid]
    return hit.iloc[0] if len(hit) else None


def _delta_text(mid: str) -> str | None:
    """st.metric 의 delta 문자열. 비교 불가면 None (아무것도 표시하지 않는다).

    비율 지표는 퍼센트포인트로 준다 — 5%→6% 를 '+20%' 로만 적으면 크기를 오해한다.
    """
    r = _cmp_row(mid)
    if r is None or r["비교상태"] != compare_step.CMP_OK:
        return None
    pp = r["퍼센트포인트변화"]
    if pp is not None and not pd.isna(pp):
        return f"{pp:+.1f}%p"
    rate = r["상대변화율"]
    if rate is None or pd.isna(rate):
        return None
    return f"{rate:+.1f}%"


def _anomaly_chips(result: dict) -> list[str]:
    """이상 신호 목록. 검증에서 경고·차단으로 잡힌 것만 옮긴다.

    앱이 새로 판단하지 않는다 — 3단계 검증이 이미 내린 판정을 그대로 보여 준다.
    """
    chips = []
    for i in result["항목"]:
        if i["판정"] not in (validate_step.SEV_BLOCK, validate_step.SEV_WARN):
            continue
        대상 = i["대상"]
        delta = _delta_text(대상)
        if i["검증"] == "전월 대비 이상 변동" and delta:
            chips.append(f"{대상} {delta}")
        else:
            chips.append(f"{대상} · {i['검증']}")
    return chips


def render_step4(metrics_cat: dict | None) -> None:
    result = st.session_state.val_result
    calc_df = st.session_state.calc_df
    if not result or calc_df is None:
        st.caption("3단계 검증이 끝나야 대시보드를 그립니다.")
        return
    if result["판정"] == validate_step.SEV_BLOCK:
        st.caption("검증이 차단이라 대시보드를 그리지 않습니다.")
        return

    specs = (metrics_cat or {}).get("metrics") or {}
    month = st.session_state.calc_month
    cur = calc_df[calc_df["month"] == month] if month else calc_df
    values = {r["metric_id"]: r for _, r in cur.iterrows()}

    # ── 한눈에 ────────────────────────────────────────────────────
    판정 = result["판정"]
    색 = common.status_color(판정)
    요약 = result["요약"]
    st.markdown(
        f'<div style="display:flex;align-items:center;gap:12px;">'
        f'{common.badge_html(판정)}'
        f'<span style="font-size:0.95rem;color:{색};font-weight:600;">'
        f'차단 {요약[validate_step.SEV_BLOCK]} / 경고 {요약[validate_step.SEV_WARN]}</span>'
        f'</div>',
        unsafe_allow_html=True,
    )

    chips = _anomaly_chips(result)
    if chips:
        st.markdown(
            '<div style="display:flex;flex-wrap:wrap;gap:6px;margin:8px 0 2px;">'
            + "".join(
                f'<span style="padding:2px 9px;border-radius:6px;font-size:0.78rem;'
                f'color:{common.COLOR_WARN};background:{common.COLOR_WARN}1f;'
                f'border:1px solid {common.COLOR_WARN}59;">{common.esc(c)}</span>'
                for c in chips
            )
            + "</div>",
            unsafe_allow_html=True,
        )

    made = (metrics_cat or {}).get("_meta", {}).get("생성일시", "?")
    전월 = st.session_state.cmp_month
    st.caption(
        f"대상 기간 {month}"
        + (f" (전월 {전월} 대비)" if 전월 else "")
        + f" · 카탈로그 생성일시 {made}"
    )

    # ── 핵심 지표 카드 ────────────────────────────────────────────
    st.markdown("")
    cols = st.columns(len(DASHBOARD_CARDS))
    for col, mid in zip(cols, DASHBOARD_CARDS):
        spec = specs.get(mid, {})
        이름 = spec.get("지표명", mid)
        row = values.get(mid)

        if row is None:
            _render_reference_card(col, mid, 이름, spec, specs)
            continue

        값 = common.format_metric(row["value"], spec, specs, compact=True)
        col.metric(이름, 값, delta=_delta_text(mid), delta_color="normal")

        주석 = []
        if row["부분갱신"]:
            업로드 = st.session_state.table_name
            남 = [x for x in str(row["원천"]).split(" + ") if x != 업로드]
            주석.append("부분 갱신 — " + ", ".join(남) + " 은(는) 이번 업로드로 갱신되지 않았습니다")
        if row["status"] != calc_step.ST_OK:
            주석.append(f"상태 · {row['status']}")
        for t in 주석:
            col.caption(t)

    st.caption(
        "delta 색은 **방향만** 나타냅니다 — 증가·감소가 좋은지 나쁜지는 앱이 판단하지 "
        "않으며, 해석은 리포트에서 사람이 씁니다."
    )
    # ── 추이 ─────────────────────────────────────────────────────
    st.divider()
    render_trends(specs)

    # ── 전체 지표 표 ──────────────────────────────────────────────
    st.divider()
    st.markdown("#### 전체 지표")
    render_metrics_table(specs, cur)

    render_irrelevant(specs)

    render_validation_detail(result)

    # 4단계에는 게이트가 없다. 대시보드를 그렸으면 5단계(사람 확인)를 연다.
    st.session_state.step = max(st.session_state.step, 5)

    안내 = _partial_note(list(cur.to_dict("records")))
    if 안내:
        st.markdown(
            f'<div style="padding:12px 16px;border-radius:10px;'
            f'background:{common.COLOR_NONE}14;border:1px solid {common.COLOR_NONE}59;'
            f'font-size:0.86rem;">{common.esc(안내)}</div>',
            unsafe_allow_html=True,
        )



def _partial_note(관련rows) -> str | None:
    """부분 갱신 안내 문장. 실제 커버리지를 조회한 값으로 만든다."""
    업로드 = st.session_state.table_name
    부분 = [r for r in 관련rows if r["부분갱신"]]
    if not 부분:
        return None
    미갱신 = sorted({t for r in 부분 for t in str(r["원천"]).split(" + ") if t != 업로드})
    지표 = ", ".join(r["metric_id"] for r in 부분)
    cov = st.session_state.coverage or {}

    조각 = []
    for t in 미갱신:
        c = cov.get(t) or {}
        보유 = ", ".join(f"{k} 최대 {v}" for k, v in c.items() if not k.startswith("_"))
        조각.append(f"{t} 는 이전 상태({보유})를 반영합니다" if 보유
                  else f"{t} 는 이전 상태를 반영합니다")
    return (
        f"{지표} 는 {', '.join(미갱신)} 테이블을 함께 사용합니다. "
        f"업로드된 것은 {업로드} 뿐이므로 " + ". ".join(조각) + "."
    )


def render_metrics_table(specs: dict, cur) -> None:
    """계산된 지표 전체 표. 임계값을 넘은 행은 배경으로 표시한다."""
    업로드 = st.session_state.table_name
    rows, styles = [], []
    for _, r in cur.iterrows():
        mid = r["metric_id"]
        spec = specs.get(mid, {})
        c = _cmp_row(mid)

        이름 = common.esc(r["지표명"])
        if r["부분갱신"]:
            남 = [x for x in str(r["원천"]).split(" + ") if x != 업로드]
            tip = f"{', '.join(남)} 은(는) 이번 업로드로 갱신되지 않았습니다"
            이름 += (
                f' <span title="{common.esc(tip)}" style="color:{common.COLOR_WARN};'
                f'font-size:0.7rem;font-weight:700;cursor:help;">부분갱신</span>'
            )

        전월 = "-"
        변화 = '<span style="color:%s;">-</span>' % common.COLOR_NONE
        변화율 = 변화
        넘음 = False
        if c is not None and c["비교상태"] == compare_step.CMP_OK:
            전월 = common.esc(common.format_metric(c["전월"], spec, specs))
            변화 = _delta_cell(c, spec, specs)
            변화율 = _rate_cell(c)
            rate = c["상대변화율"]
            # 검증과 같은 창구로 임계값을 구한다. 여기서 따로 해석하면
            # 표의 강조와 3단계 검증 결과가 어긋난다.
            th, _src = validate_step.threshold_for(specs.get(mid))
            넘음 = rate is not None and not pd.isna(rate) and abs(rate) > th
        elif c is not None:
            변화 = common.badge_html("비교 불가")

        rows.append([
            이름,
            common.esc(common.format_metric(r["value"], spec, specs)),
            전월,
            변화,
            변화율,
            common.esc(f"{int(r['sample_size']):,}" if pd.notna(r["sample_size"]) else "-"),
            common.badge_html(r["status"]),
        ])
        styles.append(f"background:{common.COLOR_WARN}14;" if 넘음 else "")

    st.markdown(
        common.html_table(
            ["지표명", "당월", "전월", "변화", "변화율", "표본", "상태"], rows, styles
        ),
        unsafe_allow_html=True,
    )
    if any(styles):
        st.caption(
            "배경이 표시된 행은 전월 대비 변화율이 **그 지표의 임계값**을 넘은 "
            f"지표입니다 (기본 ±{config.MOM_THRESHOLD:g}%, 정의서에 변동임계값이 "
            "있으면 그 값). 왜 변했는지는 앱이 판단하지 않습니다."
        )


def render_irrelevant(specs: dict) -> None:
    """이번 실행에서 계산하지 않은 지표. 왜 무관인지 함께 적는다."""
    judged = st.session_state.judged_metrics or []
    무관 = [m for m in judged if m["상태"] == profile_step.STATUS_IRRELEVANT]
    if not 무관:
        return
    with st.expander(f"이번 실행에서 계산하지 않은 지표 {len(무관)}종", expanded=False):
        st.caption(
            f"업로드한 {st.session_state.table_name} 을 원천으로 쓰지 않아 "
            "이번 실행의 계산 대상이 아닙니다."
        )
        st.markdown(
            common.html_table(
                ["지표명", "metric_id", "쓰는 테이블", "유효구간"],
                [
                    [
                        common.esc(m["지표명"]),
                        f'<code>{common.esc(m["metric_id"])}</code>',
                        common.esc(" + ".join(m["원천"]) or "-"),
                        common.esc(m.get("유효구간") or "-"),
                    ]
                    for m in 무관
                ],
            ),
            unsafe_allow_html=True,
        )



def render_not_automated(result: dict) -> None:
    """자동 검증하지 않은 항목. 3·4단계가 **같은 함수**를 쓴다.

    복제해서 두 벌로 만들면 한쪽만 고쳐져 화면끼리 어긋난다. 화면과 문서의
    시각 언어를 맞추는 것이 원칙이므로(DESIGN.md 8), 렌더 코드도 한 곳에 둔다.
    """
    미수행 = "".join(
        f'<li style="margin:3px 0;"><b>{common.esc(x["항목"])}</b> — '
        f'{common.esc(x["이유"])}</li>'
        for x in result["수행하지_않은_검증"]
    )
    st.markdown(
        f'<div style="padding:14px 18px;border-radius:10px;'
        f'background:{common.COLOR_NONE}14;border:1px solid {common.COLOR_NONE}59;">'
        f'<div style="font-weight:700;color:{common.COLOR_NONE};margin-bottom:6px;">'
        f'이 검증은 수행되지 않았습니다</div>'
        f'<ul style="margin:0 0 0 18px;padding:0;font-size:0.86rem;">{미수행}</ul></div>',
        unsafe_allow_html=True,
    )
    st.caption(
        "이 항목들은 판단이 필요해 자동화하지 않았습니다. 리포트 한계 절에 명시됩니다."
    )


def render_validation_detail(result: dict) -> None:
    """검증 상세를 4단계 안에서 다시 보여 준다.

    3단계와 같은 내용이지만 중복이 아니다 — 두 화면의 목적이 다르다.
      · 3단계 = 검증 **전용** 화면. 문제를 찾고, 차단이면 진행을 막는 곳이다.
      · 4단계 = 결과 **확인** 화면. 지표와 검증을 함께 놓고 전체를 보는 곳이다.
    게이트 2에서 사람이 "이대로 리포트를 내도 되는가"를 판단할 때, 숫자를 보다가
    검증 결과를 확인하러 위로 스크롤해 올라가야 한다면 그 판단은 부실해진다.
    한 화면에서 다 보이게 하는 것이 목적이다.

    표와 미수행 목록은 3단계와 **같은 함수**로 그린다. 렌더를 복제하면 한쪽만
    고쳐져 두 화면이 서로 다른 말을 하게 된다.
    """
    요약, 판정 = result["요약"], result["판정"]
    꼬리 = f"차단 {요약[validate_step.SEV_BLOCK]} / 경고 {요약[validate_step.SEV_WARN]}"
    if 요약[validate_step.SEV_UNKNOWN]:
        꼬리 += f" / 확인불가 {요약[validate_step.SEV_UNKNOWN]}"

    # 문제가 있으면 펼쳐 둔다 — 접힌 채로 두면 게이트에서 못 보고 넘어간다.
    with st.expander(f"검증 상세 · {판정} ({꼬리})",
                     expanded=판정 != validate_step.SEV_PASS):
        st.markdown(
            f'<div style="display:flex;align-items:center;gap:10px;margin-bottom:8px;">'
            f'{common.badge_html(판정)}'
            f'<span style="font-size:0.86rem;color:{common.COLOR_NONE};">'
            f'대상 월 {common.esc(result["대상월"])} · 통과 '
            f'{요약[validate_step.SEV_PASS]}건</span></div>',
            unsafe_allow_html=True,
        )
        render_threshold_note(result)

        문제 = [i for i in result["항목"]
              if i["판정"] in (validate_step.SEV_BLOCK, validate_step.SEV_WARN)]
        확인불가 = [i for i in result["항목"] if i["판정"] == validate_step.SEV_UNKNOWN]
        통과 = [i for i in result["항목"] if i["판정"] == validate_step.SEV_PASS]

        if 문제:
            st.markdown("**경고·차단 항목**")
            _render_val_table(문제)
        if 확인불가:
            st.markdown("**확인불가 항목** — 검사에 필요한 재료가 없어 검사하지 못했습니다")
            _render_val_table(확인불가)
        if 통과:
            st.markdown(f"**통과 항목 {len(통과)}건**")
            _render_val_table(통과)

        st.markdown("")
        render_not_automated(result)



def _render_reference_card(col, mid: str, 이름: str, spec: dict, specs: dict) -> None:
    """이번 업로드로 갱신되지 않은 지표의 카드.

    값은 보여 주되 **이번 계산값과 섞이지 않게** 한다.
    - 배지·캡션을 slate 로 두어 '정상/최신'으로 읽히지 않게 한다.
    - delta 는 delta_color="off" 로 회색 처리한다. 초록/빨강이면 이번 기간의
      증감으로 오해된다.
    - 값을 구하지 못했으면 '-' 그대로 두고 사유를 밝힌다. 지어내지 않는다.
    """
    ref = (st.session_state.card_reference or {}).get(mid) or {}
    값 = ref.get("value")

    if 값 is None:
        col.metric(이름, "-")
        col.markdown(common.badge_html("참조", "값 없음"), unsafe_allow_html=True)
        col.caption(
            "이번 업로드와 무관 — " + (ref.get("사유") or "이번 업로드의 계산 대상이 아닙니다")
        )
        return

    delta = None
    prev = ref.get("prev_value")
    if prev not in (None, 0):
        kind = common.value_kind(spec, specs)
        변화 = (값 - prev) / prev * 100
        delta = (f"{(값 - prev) * 100:+.1f}%p" if kind == "ratio" else f"{변화:+.1f}%")

    col.metric(
        이름,
        common.format_metric(값, spec, specs, compact=True),
        delta=delta,
        delta_color="off",  # 이번 기간의 증감이 아니므로 초록/빨강을 쓰지 않는다
    )
    col.markdown(common.badge_html("참조", "원본 기준"), unsafe_allow_html=True)
    col.caption(f"이번 업로드와 무관 — 원본 데이터 기준 최신값({ref['month']})")
    if delta:
        col.caption(f"delta 도 원본 데이터 기준 — 전월 {ref['전월']} 대비")



# ── 4단계 추이 차트 ─────────────────────────────────────────────────────
# 지키는 규칙 세 가지
#  ① 이중 축은 단위가 다를 때만 쓴다. 쓰면 두 축 범위를 명시하고 "교차점은
#     의미 없다"를 캡션에 적는다. 단위가 같으면 단일 축으로 그린다.
#  ② y축 범위를 코드에서 정한다. 자동에 맡기면 데이터가 바뀔 때 눈금이 함께
#     움직여, 같은 그림이 다른 이야기를 하게 된다.
#  ③ 추세선을 넣지 않는다. 6개월로는 추세와 계절성을 가를 수 없다.

TREND_METRICS = [
    "billed_revenue", "billed_revenue_active",
    "avg_data_usage", "low_usage_customer_rate",
    "active_customers_contract", "active_users_product",
]


@st.cache_data(show_spinner=False)
def _trend_cached(mids: tuple, end_period: str, months: int, staging: tuple,
                  td: tuple, run_dir: str, stamp: str, _progress=None):
    """추이 계산. 인자가 같으면 다시 돌지 않는다.

    _progress 는 앞에 밑줄이 있어 캐시 키에서 빠진다(Streamlit 규칙).
    캐시가 맞으면 본문이 실행되지 않으므로 진행바도 뜨지 않는다.
    """
    client = calc_step.get_client()
    return charts_step.build_trend(
        list(mids), end_period, months, dict(staging), client,
        metrics_catalog=common.load_catalog(config.METRICS_CATALOG_PATH),
        table_datasets=dict(td),
        progress=_progress,
    )


def _get_trend(end_period: str):
    """진행바를 띄우고 추이를 구한다. 실패해도 대시보드 나머지는 살린다."""
    bar = st.progress(0.0, text="추이 계산 준비 중…")

    def cb(done, total, label):
        bar.progress(min(done / max(total, 1), 1.0),
                     text=f"추이 계산 {done}/{total} · {label}")

    try:
        client = calc_step.get_client()
        table_datasets = calc_step.discover_table_datasets(client)
        업로드 = st.session_state.table_name
        staging = {업로드: f"{config.STAGING_PREFIX}{업로드}"} if 업로드 else {}
        stamp = str((common.load_catalog(config.METRICS_CATALOG_PATH) or {})
                    .get("_meta", {}).get("생성일시", ""))
        df = _trend_cached(
            tuple(TREND_METRICS), end_period, config.TREND_MONTHS,
            tuple(sorted(staging.items())), tuple(sorted(table_datasets.items())),
            st.session_state.run_dir or "", stamp, _progress=cb,
        )
    except Exception as e:
        bar.empty()
        st.markdown(common.badge_html("경고", "추이 계산 실패"), unsafe_allow_html=True)
        st.caption(f"{type(e).__name__}: {e}")
        return None
    bar.empty()
    return df


def _axis_range(values, pad: float = 0.08):
    """축 범위를 값에서 정한다. autorange 에 맡기지 않는다."""
    vals = [float(v) for v in values if v is not None and not pd.isna(v)]
    if not vals:
        return None
    lo, hi = min(vals), max(vals)
    if lo == hi:
        step = abs(lo) * 0.05 or 1.0
        return [lo - step, hi + step]
    span = hi - lo
    return [lo - span * pad, hi + span * pad]


def _add_line(fig, wide, mid: str, name: str, color: str, 당월: str, axis: str = "y") -> bool:
    """선 하나. 결측을 이어 붙이지 않고, 당월 점을 크게 찍는다."""
    if mid not in wide.columns:
        return False
    xs = [str(x) for x in wide.index]
    ys = [None if pd.isna(v) else float(v) for v in wide[mid]]
    if all(y is None for y in ys):
        return False
    fig.add_trace(go.Scatter(
        x=xs, y=ys, name=name, mode="lines+markers",
        connectgaps=False,  # 계산하지 않은 달을 이어 그리면 없는 값을 지어내는 셈이다
        line=dict(color=color, width=2),
        marker=dict(
            color=color,
            size=[13 if x == 당월 else 7 for x in xs],
            symbol=["diamond" if x == 당월 else "circle" for x in xs],
            line=dict(color="#ffffff", width=[2 if x == 당월 else 0 for x in xs]),
        ),
        yaxis=axis,
        hovertemplate="%{x} · %{y}<extra>" + name + "</extra>",
    ))
    return True


def _layout(fig, **kw) -> None:
    fig.update_layout(
        height=300,
        margin=dict(l=10, r=10, t=10, b=10),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, x=0),
        hovermode="x unified",
        xaxis=dict(showgrid=False),
        **kw,
    )


def render_trends(specs: dict) -> None:
    당월 = st.session_state.calc_month
    if not 당월:
        return
    trend = st.session_state.trend_df
    if trend is None:
        trend = _get_trend(당월)
        st.session_state.trend_df = trend
    if trend is None or not len(trend):
        return

    wide = charts_step.to_wide(trend)   # 결측을 채우지 않는다
    이름 = {m: (specs.get(m) or {}).get("지표명", m) for m in TREND_METRICS}
    공통 = (f"{당월}은 업로드 파일로 계산, 그 이전은 기존 테이블. "
          "추세선은 넣지 않았습니다 — 6개월로는 계절성을 판별할 수 없습니다.")
    C = common.CHART_SERIES

    st.markdown("#### 추이")

    # 1. 매출 — 같은 단위(원)라 단일 축
    f1 = go.Figure()
    ok = _add_line(f1, wide, "billed_revenue", 이름["billed_revenue"], C[0], 당월)
    ok = _add_line(f1, wide, "billed_revenue_active", 이름["billed_revenue_active"],
                   C[1], 당월) or ok
    if ok:
        vals = [v for m in ("billed_revenue", "billed_revenue_active")
                if m in wide.columns for v in wide[m]]
        rng = _axis_range(vals)
        _layout(f1, yaxis=dict(range=rng, title="원", tickformat=",.0f"))
        st.markdown("**1. 매출 추이**")
        st.plotly_chart(f1, key="trend_revenue")
        st.caption(
            f"단일 축(원) — 같은 단위라 이중 축을 쓰지 않았습니다. "
            f"y축 범위 {rng[0]:,.0f} ~ {rng[1]:,.0f} (0에서 시작하지 않습니다). " + 공통
        )

    # 2. 사용량·저사용 비율 — 단위가 달라 이중 축
    있음 = ("avg_data_usage" in wide.columns) or ("low_usage_customer_rate" in wide.columns)
    if 있음:
        lr = _axis_range(wide["avg_data_usage"]) if "avg_data_usage" in wide.columns else None
        rr = (_axis_range(wide["low_usage_customer_rate"])
              if "low_usage_customer_rate" in wide.columns else None)
        st.markdown("**2. 사용량 · 저사용 비율**")
        st.plotly_chart(_usage_figure(wide, 이름, 당월, lr, rr), key="trend_usage")
        st.caption(
            "좌축 GB / 우축 % — 축이 다르므로 두 선의 교차점은 의미가 없습니다. "
            + (f"좌축 {lr[0]:.1f}~{lr[1]:.1f} GB · " if lr else "")
            + (f"우축 {rr[0] * 100:.1f}~{rr[1] * 100:.1f}% · " if rr else "")
            + 공통
        )
        render_axis_comparison(wide, 이름, 당월, rr)

    # 3. 활성 고객 — 같은 단위(명)라 단일 축
    f3 = go.Figure()
    ok3 = _add_line(f3, wide, "active_customers_contract",
                    이름["active_customers_contract"], C[4], 당월)
    ok3 = _add_line(f3, wide, "active_users_product",
                    이름["active_users_product"], C[5], 당월) or ok3
    if ok3:
        vals = [v for m in ("active_customers_contract", "active_users_product")
                if m in wide.columns for v in wide[m]]
        rng3 = _axis_range(vals)
        _layout(f3, yaxis=dict(range=rng3, title="명", tickformat=",.0f"))
        st.markdown("**3. 활성 고객 추이**")
        st.plotly_chart(f3, key="trend_active")
        st.caption(
            f"단일 축(명). y축 범위 {rng3[0]:,.0f} ~ {rng3[1]:,.0f}. "
            "계약 기준은 '계약이 살아 있는가', 사용 기준은 '실제로 썼는가'라 "
            "모집단이 다릅니다. " + 공통
        )

    note = charts_step.gap_note(trend)
    if note:
        st.markdown(
            f'<div style="padding:10px 14px;border-radius:8px;font-size:0.84rem;'
            f'background:{common.COLOR_NONE}14;border:1px solid {common.COLOR_NONE}59;">'
            f'{common.esc(note)}</div>',
            unsafe_allow_html=True,
        )



# 학습용 축 범위 비교. 같은 데이터를 두 축으로 그려 인상 차이를 보여 준다.
AXIS_AB = {
    "A안 · 좌축 20~24 GB (데이터 범위에 맞춤)": [20.0, 24.0],
    "B안 · 좌축 0~50 GB (0에서 시작)": [0.0, 50.0],
}


def _usage_figure(wide, 이름: dict, 당월: str, lr, rr):
    """사용량(좌축 GB) · 저사용 비율(우축 %) 그림 하나.

    좌축 범위만 바꿔 가며 같은 함수로 그린다 — 비교 대상이 축 하나뿐이어야
    "축을 바꿨더니 인상이 달라졌다"를 정확히 보여 줄 수 있다.
    """
    C = common.CHART_SERIES
    fig = go.Figure()
    _add_line(fig, wide, "avg_data_usage", 이름["avg_data_usage"], C[2], 당월)
    _add_line(fig, wide, "low_usage_customer_rate",
              이름["low_usage_customer_rate"], C[3], 당월, axis="y2")
    _layout(
        fig,
        yaxis=dict(range=lr, title="GB", tickformat=".1f"),
        yaxis2=dict(range=rr, title="%", overlaying="y", side="right",
                    tickformat=".0%", showgrid=False),
    )
    return fig


def render_axis_comparison(wide, 이름: dict, 당월: str, rr) -> None:
    """같은 데이터를 좌축만 바꿔 나란히 보여 준다 (학습용).

    우축(%)은 두 그림에서 똑같이 고정한다. 축을 둘 다 바꾸면 무엇 때문에
    인상이 달라졌는지 가려진다.
    """
    if "avg_data_usage" not in wide.columns:
        return
    vals = [float(v) for v in wide["avg_data_usage"] if v is not None and not pd.isna(v)]
    if len(vals) < 2:
        return
    lo, hi, 폭 = min(vals), max(vals), max(vals) - min(vals)

    with st.expander("축 범위 비교 — 같은 데이터, 다른 인상 (학습용)", expanded=False):
        cols = st.columns(len(AXIS_AB))
        for col, (label, rng) in zip(cols, AXIS_AB.items()):
            with col:
                st.markdown(f"**{label}**")
                st.plotly_chart(
                    _usage_figure(wide, 이름, 당월, rng, rr),
                    key=f"axis_ab_{rng[0]}_{rng[1]}",
                )
                차지 = 폭 / (rng[1] - rng[0]) * 100
                st.caption(f"실제 변동이 세로 높이의 {차지:.0f}% 를 차지합니다.")

        st.markdown(
            f"실제 변동은 **{lo:.1f} → {hi:.1f} GB** (폭 {폭:.1f} GB, "
            f"최솟값 대비 {폭 / lo * 100:.1f}%) 입니다. 데이터는 같고 축만 다릅니다."
        )
        st.markdown(
            f"**판단** — 평균 사용량은 0 에 근접하지 않는 값이고 막대가 아니라 "
            f"선으로 그리므로 0 기준선이 필수가 아니다. 범위를 캡션에 밝힌 "
            f"**A안이 더 정직하다** — B안은 실제 {폭 / lo * 100:.1f}% 변동을 "
            f"거의 평평하게 눌러 '변화가 없었다'고 읽히게 만든다."
        )
        st.caption(
            "다만 A안이 무조건 옳은 것은 아닙니다. 축을 좁히면 작은 변동도 커 "
            "보이므로, 범위 표기를 빼거나 같은 데이터를 막대로 그리면 그 순간 "
            "왜곡이 됩니다. 정직함을 만드는 것은 0 이라는 숫자가 아니라 "
            "**범위를 밝히는 것**과 **마크 선택**입니다."
        )



def render_threshold_note(result: dict) -> None:
    """적용된 전월 대비 임계값. 기본값과 정의서 값을 구분해 보여 준다.

    3·4단계가 같은 함수를 쓴다. 임계값이 지표마다 다르면 "무엇이 적용됐는지"
    가 보이지 않는 순간 결과를 신뢰할 근거가 사라진다.
    """
    th = (result.get("임계값") or {})
    지표별 = th.get("전월대비_지표별") or {}
    기본 = th.get("전월대비_기본")
    정의서 = {k: v for k, v in 지표별.items() if v.get("출처") == validate_step.SRC_CATALOG}

    줄 = f"전월 대비 임계값 · 기본 ±{기본:g}%"
    if 정의서:
        줄 += " · 정의서 지정 " + ", ".join(
            f"{k} ±{v['값']:g}%" for k, v in sorted(정의서.items())
        )
    else:
        줄 += " (정의서에 변동임계값을 지정한 지표 없음 — 전부 기본값)"
    st.caption(줄)



# ── 5단계 (사람 확인) + 게이트 ② ────────────────────────────────────────
# 이 게이트가 하는 일은 "사람이 봤다"를 기록하는 것이다. 앱이 대신 판단하지
# 않는다. 그래서 체크 문구는 실제 실행 결과에서 만들어 낸다 — 기간·경고 건수를
# 코드에 적어 두면 다음 실행에서 곧바로 거짓말이 된다.


def _warning_items(result: dict) -> list[dict]:
    return [i for i in result["항목"]
            if i["판정"] in (validate_step.SEV_BLOCK, validate_step.SEV_WARN)]


def _warning_phrase(result: dict) -> str:
    """경고를 '지표 ±x%' 형태로 짧게 요약한다. 없으면 '경고 없음'."""
    items = _warning_items(result)
    if not items:
        return "경고 없음"
    조각 = []
    for i in items[:4]:
        delta = _delta_text(i["대상"]) if i["검증"] == "전월 대비 이상 변동" else None
        조각.append(f"{i['대상']} {delta}" if delta else f"{i['대상']}·{i['검증']}")
    꼬리 = f" 외 {len(items) - 4}건" if len(items) > 4 else ""
    return f"{len(items)}건: " + ", ".join(조각) + 꼬리


def _partial_phrase() -> str:
    """부분 갱신으로 남은 테이블과 그 시점."""
    cov = st.session_state.coverage or {}
    if not cov:
        return "부분 갱신 지표 없음"
    조각 = []
    for t, c in sorted(cov.items()):
        보유 = ", ".join(f"{k} 최대 {v}" for k, v in c.items() if not k.startswith("_"))
        조각.append(f"{t}는 이전 상태({보유})" if 보유 else f"{t}는 이전 상태")
    return " · ".join(조각)


def _checklist(result: dict) -> list[dict]:
    """확인 항목 4개. 문구의 괄호 안은 전부 이번 실행의 실제 값이다."""
    당월 = st.session_state.calc_month
    미수행 = "·".join(x["항목"] for x in result["수행하지_않은_검증"])
    return [
        {"key": "chk5_0", "라벨": f"계산 대상 기간이 의도한 기간인가 ({당월})",
         "상세": "기간"},
        {"key": "chk5_1", "라벨": f"경고 항목을 확인했는가 ({_warning_phrase(result)})",
         "상세": "경고"},
        {"key": "chk5_2", "라벨": f"부분 갱신 지표의 한계를 이해했는가 ({_partial_phrase()})",
         "상세": "부분갱신"},
        {"key": "chk5_3", "라벨": f"자동 검증하지 않은 항목을 인지했는가 ({미수행})",
         "상세": "미수행"},
    ]


def _render_check_detail(kind: str, result: dict) -> None:
    """체크 항목 옆에서 펼쳐 보는 근거. 위로 스크롤해 올라가지 않아도 되게 한다."""
    if kind == "기간":
        prof_month = st.session_state.calc_month
        df = st.session_state.calc_df
        달 = sorted(df["month"].unique()) if df is not None else []
        st.markdown(
            common.html_table(
                ["항목", "값"],
                [
                    [common.esc("업로드 파일"), common.esc(st.session_state.filename or "-")],
                    [common.esc("판정 테이블"), common.esc(st.session_state.table_name or "-")],
                    [common.esc("리포트 대상 월"), common.esc(prof_month or "-")],
                    [common.esc("계산한 기간"),
                     common.esc(f"{달[0]} ~ {달[-1]} ({len(달)}개월)" if 달 else "-")],
                    [common.esc("전월 비교 기준"), common.esc(st.session_state.cmp_month or "-")],
                ],
            ),
            unsafe_allow_html=True,
        )
        st.caption("대상 월만 이번 업로드로 계산했고, 그 이전 달은 기존 테이블입니다.")
    elif kind == "경고":
        items = _warning_items(result)
        if items:
            _render_val_table(items)
        else:
            st.caption("경고·차단 항목이 없습니다.")
    elif kind == "부분갱신":
        df = st.session_state.calc_df
        안내 = _partial_note(list(df.to_dict("records"))) if df is not None else None
        st.caption(안내 or "부분 갱신으로 표시된 지표가 없습니다.")
    elif kind == "미수행":
        render_not_automated(result)


def _confirm_step5(items: list[dict], result: dict) -> None:
    now = datetime.now().isoformat(timespec="seconds")
    체크 = [i["라벨"] for i in items]
    st.session_state.checked5 = 체크
    st.session_state.confirmed5 = True
    st.session_state.confirmed5_at = now
    st.session_state.step = max(st.session_state.step, 6)

    run_dir = st.session_state.run_dir
    if not run_dir:
        return
    log_step.record(run_dir, log_step.S_VALIDATE, {
        "판정": result["판정"],
        "차단수": result["요약"][validate_step.SEV_BLOCK],
        "경고수": result["요약"][validate_step.SEV_WARN],
        "통과수": result["요약"][validate_step.SEV_PASS],
        "확인불가수": result["요약"][validate_step.SEV_UNKNOWN],
        "항목별": [
            {"검증": i["검증"], "대상": i["대상"], "판정": i["판정"]}
            for i in (result.get("항목") or [])
        ],
        "자동검증_안한_항목": [x["항목"] for x in
                        (result.get("수행하지_않은_검증") or [])],
        "한계문구": result.get("한계문구"),
    })
    log_step.record(run_dir, log_step.S_GATE2, {
        "확인_완료_시각": now,
        "확인한_체크항목": 체크,
    })


def _cancel_step5() -> None:
    """확인을 되돌린다. 6단계 이후가 다시 잠긴다. 기록은 지우지 않는다."""
    st.session_state.confirmed5 = False
    st.session_state.confirmed5_at = None
    st.session_state.checked5 = None
    # 확인을 되돌리면 그 확인 위에서 만든 리포트도 버린다.
    st.session_state.report_md = None
    st.session_state.report_error = None
    st.session_state.report_for_run = None
    st.session_state.report_warn = None
    st.session_state.report_meta = None
    st.session_state.pdf_error = None
    st.session_state.manual_state = None
    # 리포트가 바뀌면 그 리포트로 만든 초안도 버린다. 옛 초안이 남으면 화면의
    # 리포트와 메일이 다른 달·다른 숫자를 말하게 된다.
    st.session_state.email_draft = None
    st.session_state.email_error = None
    st.session_state.email_for_run = None
    for k in (f"chk5_{i}" for i in range(4)):
        st.session_state.pop(k, None)
    st.session_state.step = 5

    run_dir = st.session_state.run_dir
    if run_dir and log_step.path_for(run_dir).exists():
        path = log_step.path_for(run_dir)
        log = json.loads(path.read_text(encoding="utf-8"))
        log["확인_취소_시각"] = datetime.now().isoformat(timespec="seconds")
        path.write_text(json.dumps(log, ensure_ascii=False, indent=2), encoding="utf-8")


def render_step5(metrics_cat: dict | None) -> None:
    result = st.session_state.val_result
    if not result or st.session_state.calc_df is None:
        st.caption("4단계 대시보드가 그려져야 확인할 수 있습니다.")
        return

    # 차단이면 버튼을 만들지 않는다. 우회 수단을 두지 않는다.
    if result["판정"] == validate_step.SEV_BLOCK:
        st.markdown(common.badge_html("차단", "확인할 수 없습니다"), unsafe_allow_html=True)
        for i in result["항목"]:
            if i["판정"] == validate_step.SEV_BLOCK:
                st.error(f"{i['검증']} · {i['대상']} — {i['상세']}")
        st.caption("3단계 검증이 차단이라 이 게이트를 열지 않습니다. 원인을 고쳐 다시 실행하세요.")
        return

    if st.session_state.confirmed5:
        st.markdown(common.badge_html("확정됨", "확인 완료"), unsafe_allow_html=True)
        st.caption(f"확인 시각 · {st.session_state.confirmed5_at}")
        with st.expander("확인한 항목", expanded=False):
            for 라벨 in st.session_state.checked5 or []:
                st.markdown(f"- {common.esc(라벨)}")
        if st.button("확인 취소", key="cancel_gate5"):
            _cancel_step5()
            st.rerun()
        st.caption("취소하면 6단계 이후가 다시 잠깁니다. run_log 기록은 지우지 않습니다.")
        return

    items = _checklist(result)
    st.caption(
        "아래를 직접 확인하고 체크하세요. 앱이 대신 판단하지 않습니다 — "
        "이 게이트는 '사람이 봤다'를 기록하는 자리입니다."
    )

    체크됨 = []
    for i in items:
        체크됨.append(st.checkbox(i["라벨"], key=i["key"]))
        with st.expander("근거 보기", expanded=False):
            _render_check_detail(i["상세"], result)

    남은 = [i for i, ok in zip(items, 체크됨) if not ok]
    if st.button("확인 완료, 리포트 생성 단계로", type="primary",
                 disabled=bool(남은), key="confirm_gate5"):
        _confirm_step5(items, result)
        st.rerun()
    if 남은:
        st.caption(f"확인하지 않은 항목 {len(남은)}개가 남아 있습니다.")



# ── 6단계 (리포트 생성) ─────────────────────────────────────────────────


@st.cache_data(show_spinner=False, ttl=300)
def _bq_credentials_available() -> bool:
    """이 환경에서 BigQuery 에 붙을 수 있는가.

    배포 환경(Streamlit Cloud)에는 `gcloud` ADC 가 없다. 그 사실을 화면이 먼저
    알려 주지 않으면, 채점자는 2단계에서 인증 오류를 만나고 앱이 고장 났다고
    읽는다. **못 하는 것을 미리 말하는 편이 낫다.**
    """
    try:
        import google.auth
        google.auth.default()
        return True
    except Exception:
        return False


def _render_deploy_notice() -> None:
    """인증이 없는 환경에서만 뜨는 안내. 있으면 아무것도 그리지 않는다."""
    if _bq_credentials_available():
        return
    st.info(
        "**이 환경에는 BigQuery 인증이 없습니다.** 1~2단계 계산은 "
        "실행되지 않습니다.\n\n"
        "사이드바의 **「기존 실행 불러오기」** 에서 `run_20260822_1049 · 확정됨` 을 열면 "
        "실제로 완주한 실행의 리포트(6단계)·이메일 초안(7단계)·발송 확정(8단계)을 "
        "그대로 볼 수 있습니다.",
        icon="ℹ️",
    )


def _run_context(metrics_cat: dict | None, schema_cat: dict | None) -> dict:
    """리포트가 필요로 하는 것을 세션·run 폴더에서 모은다.

    리포트는 값을 다시 계산하지 않는다. 게이트에서 사람이 확인한 **그 숫자**를
    그대로 실어야 하기 때문이다. 여기서 재계산하면 화면과 문서가 달라질 수 있다.
    """
    run_dir = st.session_state.run_dir
    run_log = {}
    if run_dir and (Path(run_dir) / "run_log.json").exists():
        run_log = json.loads((Path(run_dir) / "run_log.json").read_text(encoding="utf-8"))

    df = st.session_state.df
    return {
        "filename": st.session_state.filename,
        "table_name": st.session_state.table_name,
        # 7단계가 이 폴더에서 첨부 후보를 찾는다.
        "run_dir": run_dir,
        "period": st.session_state.calc_month,
        "prev_period": st.session_state.cmp_month,
        "rows": int(len(df)) if df is not None else 0,
        "metrics": st.session_state.calc_df,
        "comparison": st.session_state.cmp_df,
        "validation": st.session_state.val_result,
        "metrics_catalog": metrics_cat,
        "schema_catalog": schema_cat,
        # 인사이트는 리포트 5장에서만 쓰므로 여기서 읽는다. 단계 렌더 함수마다
        # 세 번째 카탈로그 인자를 달고 다니게 하지 않는다.
        "insights_catalog": common.load_catalog(config.INSIGHTS_CATALOG_PATH),
        "run_log": run_log,
        "coverage": st.session_state.coverage,
        # 7장 "입력 데이터 품질" 재료 (전월 파일 행수는 화면에서 알 수 없어 None)
        "profile": st.session_state.get("profile_result"),
        "생성일시": datetime.now().isoformat(timespec="seconds"),
    }


def _record_manual(run_dir: str, state: dict | None) -> None:
    """어느 원고로 만든 리포트인지 실행 기록에 남긴다.

    입력이 (데이터 파일, 카탈로그, 원고) 셋으로 늘었으므로 셋 다 기록해야
    나중에 같은 결과를 다시 만들 수 있다 (CLAUDE.md 5-5).
    실패해도 리포트 생성을 막지 않는다 — 기록이 본체보다 중요하지는 않다.
    """
    if not state:
        return
    log_step.record(run_dir, log_step.S_REPORT, {
        "생성시각": datetime.now().isoformat(timespec="seconds"),
        "자동생성_장": list(report_step.AUTO_SECTIONS),
        "미작성_자리": state.get("남음") or [],
        "원고로_채운_자리": state.get("치환됨") or [],
        "원고파일": state.get("경로"),
        "원고메타": state.get("메타") or {},
        "금지표현_검사": st.session_state.report_warn or "걸린 표현 없음",
        "결과파일": ["report.md", "report.pdf"],
    })


def _generate_report(metrics_cat: dict | None, schema_cat: dict | None) -> None:
    run_dir = st.session_state.run_dir
    st.session_state.report_error = None
    st.session_state.report_warn = None
    try:
        with st.spinner("리포트 생성 중…"):
            ctx = _run_context(metrics_cat, schema_cat)
            # 원고 병합까지 report.py 가 한다. 화면은 문서를 다시 조립하지 않고
            # 결과만 받는다 — 조립이 두 곳에 있으면 두 곳이 어긋난다.
            결과 = report_step.build_report_detail(ctx)
            md = 결과["마크다운"]
            # 자체 검사 — 자동 생성 장에서 인용을 뺀 문장만 본다.
            # (report.auto_text 가 _generated_only 를 통과시킨다)
            st.session_state.report_warn = phrasing.forbidden_warning(
                report_step.auto_text(ctx))
            manual = 결과["원고"]
            merged = 결과
            st.session_state.manual_state = {
                "경고": 결과["경고"],
                "치환됨": 결과["치환됨"],
                "남음": 결과["남음"],
                "경로": str(manual["경로"]),
                "메타": manual["메타"],
            }
            # 어느 카탈로그로 만든 문서인지 화면에 남긴다. 리포트를 다시 만들지
            # 않고도 추적할 수 있어야 한다 (CLAUDE.md 3절).
            cat_meta = (ctx.get("metrics_catalog") or {}).get("_meta") or {}
            st.session_state.report_meta = {
                "대상 기간": ctx.get("period") or "-",
                "생성일시": ctx.get("생성일시") or "-",
                "카탈로그 버전": (f"{cat_meta.get('생성일시', '-')} "
                            f"(지표 {cat_meta.get('항목수', '-')}종)"),
            }
            # 어느 원고로 만든 문서인지 남긴다. 카탈로그 갱신일을 찍는 것과 같은
            # 이유다 — 나중에 "이 문장이 어디서 왔나" 를 되짚을 수 있어야 한다.
            m_meta = manual["메타"] or {}
            if merged["치환됨"] or m_meta:
                st.session_state.report_meta["원고"] = (
                    f"{m_meta.get('작성일', '작성일 미상')} · "
                    f"{m_meta.get('작성자', '작성자 미상')} · "
                    f"{len(merged['치환됨'])}자리 반영"
                )
    except Exception as e:
        st.session_state.report_error = f"{type(e).__name__}: {e}"
        return
    st.session_state.report_md = md
    st.session_state.report_for_run = run_dir
    # 리포트가 새로 만들어졌으므로 이전 초안은 낡았다.
    st.session_state.email_draft = None
    st.session_state.email_error = None
    st.session_state.email_for_run = None
    if run_dir:
        (Path(run_dir) / "report.md").write_text(md, encoding="utf-8")
        _record_manual(run_dir, st.session_state.manual_state)
        # PDF 도 같은 자리에 남긴다. 실패해도 마크다운 리포트는 살아 있어야
        # 하므로 여기서 예외를 삼키고 이유만 화면에 띄운다.
        st.session_state.pdf_error = None
        ok, _없음 = report_pdf.fonts_ready()
        if ok:
            try:
                report_pdf.write_pdf(md, Path(run_dir) / "report.pdf",
                                     st.session_state.report_meta)
            except Exception as e:
                st.session_state.pdf_error = f"{type(e).__name__}: {e}"
    st.session_state.step = max(st.session_state.step, 7)


# 한 문단에 `**굵게**` 가 여러 개면 일부만 굵게 처리되고 나머지는 `**` 가 그대로
# 노출되는 Streamlit 렌더러 버그가 있다 (DESIGN.md "굵은 글씨 렌더링"). 리포트
# 본문은 굵은 글씨가 많아 그 버그를 그대로 맞으므로, 네이티브 파서를 우회한다.
# 줄을 넘는 매칭은 하지 않는다 — 짝이 맞지 않는 `**` 가 있으면 엉뚱한 구간을 묶는다.
_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")


def _report_body(text: str) -> str:
    return _BOLD_RE.sub(r"<strong>\1</strong>", text)


@st.cache_data(show_spinner=False)
def _pdf_bytes(md: str, meta_json: str) -> bytes:
    """리포트 PDF. 같은 문서·같은 표지 정보면 다시 만들지 않는다.

    meta 를 dict 가 아니라 JSON 문자열로 받는 이유: st.cache_data 는 인자를
    해시해 캐시 키를 만드는데 dict 는 해시할 수 없다.
    """
    return report_pdf.build_pdf(md, json.loads(meta_json))


def _report_info(meta: dict | None) -> str:
    """리포트 생성 정보를 마크다운 표로.

    st.dataframe 을 쓰지 않는다 — canvas 기반이라 CSS 를 못 먹이고, 이 표는
    값 세 줄짜리라 격자가 필요 없다 (DESIGN.md 표 스타일).
    """
    m = meta or {}
    줄 = ["| 항목 | 값 |", "|---|---|"]
    줄 += [f"| {k} | {v} |" for k, v in m.items()]
    return "\n".join(줄)


def _render_manual_editor(원고: dict, 남은자리: list,
                          metrics_cat: dict | None,
                          schema_cat: dict | None) -> None:
    """사람이 쓰는 장의 원고를 화면에서 고친다.

    원고의 **원본은 여전히 manual/sections.md 파일**이다. 이 편집기는 그 파일을
    열고 저장하는 창구일 뿐, 앱 안에 따로 원고를 들고 있지 않다. 그래서 밖에서
    에디터로 고쳐도 되고, 여기서 고쳐도 되며, 둘이 어긋나지 않는다.

    저장하면 곧바로 리포트를 다시 만든다. 고쳐 놓고 재생성을 잊으면 화면의
    문서와 파일이 달라지는데, 그 상태를 사람이 알아채기 어렵다.
    """
    if not 원고.get("경로"):
        return
    기간 = (st.session_state.report_meta or {}).get("대상 기간") or ""
    with st.expander("사람 작성분 편집", expanded=bool(남은자리)):
        st.caption(
            f"{원고['경로']} — 이 파일은 **입력**입니다. 리포트를 다시 만들어도 "
            "덮어써지지 않습니다. 비워 두면 자리표시자가 그대로 남습니다."
        )
        st.text_area(
            "manual/sections.md",
            value=manual_sections.read_manual_text(),
            height=420,
            key="manual_edit",
            label_visibility="collapsed",
        )
        c1, c2 = st.columns([1, 2])
        if c1.button("저장하고 리포트 재생성", type="primary", key="save_manual",
                     use_container_width=True):
            try:
                manual_sections.save_manual(st.session_state.manual_edit, 기간)
            except OSError as e:
                st.error(f"원고를 저장하지 못했습니다 — {e}")
                return
            # 위젯 상태를 지워야 저장하며 갱신된 프론트매터가 화면에 보인다.
            st.session_state.pop("manual_edit", None)
            _generate_report(metrics_cat, schema_cat)
            st.rerun()
        c2.caption(
            f"저장할 때 프론트매터의 `작성일`은 오늘로, `대상기간`은 "
            f"`{기간 or '대상 기간'}` 으로 갱신됩니다. 작성자는 적은 그대로 둡니다."
        )


def render_step6(metrics_cat: dict | None, schema_cat: dict | None) -> None:
    """6단계 화면 — 만들어진 문서를 **장별로** 보여 준다.

    통짜로 뿌리면 사람이 쓸 자리가 자동 생성된 문장에 묻힌다. 장을 접어 두고,
    사람이 채워야 하는 장만 경고 색으로 세워 둔다. 화면이 장을 새로 만들지 않고
    저장된 report.md 를 쪼개 보여 주므로 화면과 파일이 갈라지지 않는다.
    """
    if not st.session_state.confirmed5:
        st.caption("5단계 확인이 끝나야 리포트를 생성합니다.")
        return

    if st.session_state.report_error:
        st.markdown(common.badge_html("차단", "리포트 생성 실패"), unsafe_allow_html=True)
        st.error(st.session_state.report_error)

    md = st.session_state.report_md
    if md is None:
        st.caption(
            "확인된 계산 결과로 8장 구조의 마크다운 리포트를 만듭니다. "
            "값을 다시 계산하지 않고, 게이트에서 확인한 숫자를 그대로 씁니다."
        )
        if st.button("리포트 생성", type="primary", key="make_report"):
            _generate_report(metrics_cat, schema_cat)
            st.rerun()
        return

    머리말, 장들, 개발용 = report_step.split_chapters(md)
    원고 = st.session_state.manual_state or {}
    # 미작성은 **실제 문서에 남은 자리표시자**로 센다. HUMAN_SECTIONS 로 세면
    # 원고를 채운 뒤에도 "미작성" 이라고 말하게 된다.
    남은자리 = 원고.get("남음")
    if 남은자리 is None:
        남은자리 = [str(n) for n, _제목, 본문 in 장들
                 if report_step.PLACEHOLDER_MARK in 본문]

    # ── 상단 ────────────────────────────────────────────────────────
    경고 = st.session_state.report_warn
    st.markdown(
        common.badge_html("경고" if 경고 else "통과",
                          "문구 점검 필요" if 경고 else "리포트 생성됨"),
        unsafe_allow_html=True)
    if 경고:
        # 막지 않고 알린다 — 걸린 표현이 진짜 문제인지는 문맥을 봐야 안다.
        st.warning(경고)

    st.markdown(_report_info(st.session_state.report_meta))
    if st.session_state.run_dir:
        st.caption(f"저장 위치 · {Path(st.session_state.run_dir) / 'report.md'}")

    for w in 원고.get("경고") or []:
        st.warning(w)

    if 남은자리:
        st.warning(
            f"{len(남은자리)}개 자리가 미작성 상태입니다 — "
            + ", ".join(str(n) for n in 남은자리)
            + ". 앱은 이 자리를 채우지 않습니다."
        )
    if 원고.get("경로"):
        # 반영된 자리는 emerald, 남은 자리는 amber — 화면·리포트·PDF 가 같은
        # 색 대응을 쓴다 (CLAUDE.md 7절).
        채움 = 원고.get("치환됨") or []
        배지 = []
        if 채움:
            배지.append(common.badge_html(
                "통과", f"원고 반영 {len(채움)}자리 · {', '.join(채움)}"))
        if 남은자리:
            배지.append(common.badge_html(
                "경고", f"미작성 {len(남은자리)}자리 · "
                       f"{', '.join(str(x) for x in 남은자리)}"))
        if 배지:
            st.markdown(" ".join(배지), unsafe_allow_html=True)
        st.caption(f"원고 · {원고['경로']}")

    # ── 장별 ────────────────────────────────────────────────────────
    st.divider()
    for n, 제목, 본문 in 장들:
        # 사람 자리인지가 아니라 **아직 비어 있는지**로 판정한다. 원고를 채우면
        # 배지가 사라지고 장이 펼쳐진다 — 화면이 문서의 실제 상태를 말한다.
        미작성 = report_step.PLACEHOLDER_MARK in 본문
        if 미작성:
            # 배지를 expander 안에 두면 접혀 있을 때 보이지 않는다. 무엇을
            # 채워야 하는지는 펼치기 전에 보여야 한다.
            # 자리 이름을 그대로 쓴다 — 1장은 장 전체가 아니라 소절(1-4)만 비었다.
            자리 = [str(x) for x in 남은자리
                  if str(x) == str(n) or str(x).startswith(f"{n}-")]
            라벨 = ", ".join(f"{x}장" if x == str(n) else x for x in 자리) or f"{n}장"
            st.markdown(common.badge_html("경고", f"{라벨} 작성 필요"),
                        unsafe_allow_html=True)
        # **접는 것은 본문 전체가 사람 자리인 장뿐이다.** 1장은 자동 생성 장이라
        # 소절 하나가 비었다고 접으면 요약이 통째로 가려진다.
        접는다 = 미작성 and n in report_step.HUMAN_SECTIONS
        with st.expander(f"{n}. {제목}", expanded=not 접는다):
            st.markdown(_report_body(본문), unsafe_allow_html=True)

    _render_manual_editor(원고, 남은자리, metrics_cat, schema_cat)

    if 개발용:
        with st.expander("개발용 — 문구 자체 검사", expanded=False):
            st.caption(
                "학습용으로 문서에 남긴 블록입니다. 운영에서는 "
                "`report.SHOW_SELF_CHECK = False` 로 두고 로그로만 남깁니다."
            )
            st.markdown(_report_body(개발용), unsafe_allow_html=True)

    # ── 하단 ────────────────────────────────────────────────────────
    st.divider()
    기간 = (st.session_state.report_meta or {}).get("대상 기간") or "report"
    폰트있음, 없는폰트 = report_pdf.fonts_ready()

    c1, c2, c3 = st.columns([1, 1, 1])
    c1.download_button(
        "마크다운 다운로드",
        data=md.encode("utf-8"),
        file_name=f"report_{기간}.md",
        mime="text/markdown",
        key="dl_report_md",
        use_container_width=True,
    )

    # PDF — 폰트가 없으면 **버튼만 잠그고** 마크다운은 그대로 쓰게 둔다.
    pdf = None
    if 폰트있음 and not st.session_state.pdf_error:
        try:
            pdf = _pdf_bytes(md, json.dumps(st.session_state.report_meta or {},
                                            ensure_ascii=False, sort_keys=True))
        except Exception as e:
            st.session_state.pdf_error = f"{type(e).__name__}: {e}"
    if pdf:
        c2.download_button(
            "PDF 다운로드",
            data=pdf,
            file_name=f"report_{기간}.pdf",
            mime="application/pdf",
            key="dl_report_pdf",
            use_container_width=True,
        )
    else:
        c2.button("PDF 다운로드", disabled=True, key="dl_pdf_off",
                  use_container_width=True,
                  help="한글 폰트가 없어 PDF 를 만들지 못합니다"
                  if not 폰트있음 else "PDF 생성에 실패했습니다")

    if c3.button("리포트 재생성", key="regen_report", use_container_width=True):
        _generate_report(metrics_cat, schema_cat)
        st.rerun()

    if not 폰트있음:
        st.markdown(common.badge_html("경고", "PDF 잠김 — 한글 폰트 없음"),
                    unsafe_allow_html=True)
        st.caption("없는 파일: " + ", ".join(p.name for p in 없는폰트))
        with st.expander("한글 폰트 준비하기", expanded=True):
            st.markdown(report_pdf.font_help())
    elif st.session_state.pdf_error:
        st.markdown(common.badge_html("차단", "PDF 생성 실패"), unsafe_allow_html=True)
        st.error(st.session_state.pdf_error)
    elif st.session_state.run_dir:
        st.caption(f"PDF 저장 위치 · {Path(st.session_state.run_dir) / 'report.pdf'}")
    st.caption(
        "재생성은 5단계에서 확인한 같은 계산 결과로 문서만 다시 만듭니다. "
        "값을 다시 계산하지 않습니다."
    )


# ── 본문 ────────────────────────────────────────────────────────────────


EMAIL_FILES = {"html": "email.html", "text": "email.txt", "meta": "email_meta.json"}


def _generate_email(metrics_cat: dict | None, schema_cat: dict | None) -> None:
    """이메일 초안을 만들고 run 폴더에 남긴다. **보내지 않는다.**

    리포트를 다시 계산하지 않는다 — 화면에 떠 있는 그 문서(report_md)로 만든다.
    여기서 다시 만들면 메일이 리포트와 다른 숫자를 말할 수 있다.
    """
    run_dir = st.session_state.run_dir
    st.session_state.email_error = None
    md = st.session_state.report_md
    if not md:
        st.session_state.email_error = "리포트가 없습니다. 6단계에서 먼저 생성하세요."
        return
    try:
        with st.spinner("이메일 초안 생성 중…"):
            ctx = _run_context(metrics_cat, schema_cat)
            draft = email_draft.build_email(ctx, md)
    except Exception as e:
        st.session_state.email_error = f"{type(e).__name__}: {e}"
        return

    st.session_state.email_draft = draft
    st.session_state.email_for_run = run_dir
    if run_dir:
        base = Path(run_dir)
        # email.html 은 브라우저로 열어 볼 수 있게 문서 껍데기를 씌워 저장한다.
        # 메일에 실을 본문은 이 안의 <table> 부분이다 (email_meta.json 참고).
        (base / EMAIL_FILES["html"]).write_text(
            '<!doctype html><html lang="ko"><head><meta charset="utf-8">'
            f'<title>{draft["subject"]}</title></head><body style="margin:0;">'
            f'{draft["body_html"]}</body></html>',
            encoding="utf-8")
        (base / EMAIL_FILES["text"]).write_text(draft["body_text"], encoding="utf-8")
        log_step.record(run_dir, log_step.S_EMAIL, {
            "생성시각": datetime.now().isoformat(timespec="seconds"),
            "제목": draft["subject"],
            "수신자": draft["to"],
            "발신자": draft["from"],
            "첨부목록": [a["filename"] for a in draft["attachments"]],
            "결과파일": list(EMAIL_FILES.values()),
        })
        (base / EMAIL_FILES["meta"]).write_text(
            json.dumps({
                "subject": draft["subject"],
                "to": draft["to"],
                "from": draft["from"],
                "attachments": draft["attachments"],
                "본문파일": {"html": EMAIL_FILES["html"], "text": EMAIL_FILES["text"]},
                "발송": "하지 않음 — 6주차 범위는 초안과 확정까지입니다.",
            }, ensure_ascii=False, indent=2),
            encoding="utf-8")
    st.session_state.step = max(st.session_state.step, 8)


def render_step7(metrics_cat: dict | None, schema_cat: dict | None) -> None:
    """7단계 — 이메일 초안. 만들기만 하고 보내지 않는다 (CLAUDE.md 5-3)."""
    if not st.session_state.report_md:
        st.caption("6단계에서 리포트를 만들면 초안을 생성할 수 있습니다.")
        return

    if st.session_state.email_error:
        st.markdown(common.badge_html("차단", "초안 생성 실패"), unsafe_allow_html=True)
        st.error(st.session_state.email_error)

    draft = st.session_state.email_draft
    if draft is None:
        st.caption(
            "화면에 있는 리포트로 제목·수신자·본문·첨부 목록을 만듭니다. "
            "**메일을 보내지 않습니다** — 8주차에 이 지점에 SMTP 를 꽂습니다."
        )
        if st.button("이메일 초안 생성", type="primary", key="make_email"):
            _generate_email(metrics_cat, schema_cat)
            st.rerun()
        return

    st.markdown(common.badge_html("통과", "초안 생성됨"), unsafe_allow_html=True)

    # ── 경고 ────────────────────────────────────────────────────────
    미작성 = email_draft.unwritten_slots(st.session_state.report_md)
    if 미작성:
        st.warning(
            f"리포트 {len(미작성)}개 자리가 미작성 상태입니다 "
            f"({', '.join(미작성)}). 제목에 **(초안)** 이 붙습니다."
        )
    ctx_val = st.session_state.val_result or {}
    요약 = ctx_val.get("요약") or {}
    경고수 = int(요약.get(validate_step.SEV_WARN) or 0)
    차단수 = int(요약.get(validate_step.SEV_BLOCK) or 0)
    if 경고수 or 차단수:
        st.warning(
            f"검증 경고 {경고수}건 · 차단 {차단수}건이 있습니다. "
            "제목에 **(확인 필요)** 가 붙습니다."
        )

    # ── 헤더 ────────────────────────────────────────────────────────
    st.markdown(common.html_table(
        ["항목", "값"],
        [["제목", common.esc(draft["subject"])],
         ["수신", common.esc(", ".join(draft["to"]))],
         ["발신", common.esc(draft["from"])]],
    ), unsafe_allow_html=True)
    st.caption(
        "수신자는 `config.EMAIL_TO` 의 예시값입니다. 실제 주소를 코드에 쓰지 않습니다."
    )

    # ── 본문 ────────────────────────────────────────────────────────
    st.markdown("**본문 미리보기**")
    components.html(draft["body_html"], height=600, scrolling=True)
    with st.expander("텍스트 버전 보기", expanded=False):
        st.caption("HTML 을 지원하지 않는 클라이언트가 받는 본문입니다.")
        st.code(draft["body_text"], language=None)

    # ── 첨부 ────────────────────────────────────────────────────────
    st.markdown("**첨부 목록**")
    있는것 = {a["filename"]: a for a in draft["attachments"]}
    rows = []
    for name in email_draft.ATTACHMENT_FILES:
        a = 있는것.get(name)
        if a:
            rows.append([common.esc(name), f"{a['size']:,} bytes",
                         common.badge_html("통과", "있음")])
        else:
            rows.append([common.esc(name), "-",
                         common.badge_html("차단", "없음")])
    st.markdown(common.html_table(["파일", "크기", "상태"], rows),
                unsafe_allow_html=True)
    if len(있는것) < len(email_draft.ATTACHMENT_FILES):
        st.caption(
            "없는 파일은 첨부 목록에서 빠지고, 메일 본문에 그 사실이 적힙니다 — "
            "목록에 있으면 받는 사람은 첨부됐다고 읽습니다."
        )
    st.caption("실제 첨부는 8주차에 붙입니다. 지금은 파일명·경로·크기만 적습니다.")

    # ── 하단 ────────────────────────────────────────────────────────
    st.divider()
    기간 = (st.session_state.report_meta or {}).get("대상 기간") or "email"
    c1, c2 = st.columns([1, 1])
    c1.download_button(
        "HTML 다운로드",
        data=('<!doctype html><html lang="ko"><head><meta charset="utf-8">'
              f'<title>{draft["subject"]}</title></head><body style="margin:0;">'
              f'{draft["body_html"]}</body></html>').encode("utf-8"),
        file_name=f"email_{기간}.html",
        mime="text/html",
        key="dl_email_html",
        use_container_width=True,
    )
    if c2.button("초안 다시 생성", key="regen_email", use_container_width=True):
        _generate_email(metrics_cat, schema_cat)
        st.rerun()
    if st.session_state.run_dir:
        st.caption("저장 위치 · " + " · ".join(
            str(Path(st.session_state.run_dir) / f) for f in EMAIL_FILES.values()))


APPROVED_FILE = "APPROVED"
EMAIL_FINAL_FILE = "email_final.html"

# 확정 버튼만 rose 로 칠한다. Streamlit 은 버튼 색을 인자로 받지 않으므로,
# 키가 있는 컨테이너에 붙는 클래스(st-key-…)만 노려 좁게 준다. 전역 CSS 로
# 버튼을 칠하면 앱의 모든 버튼이 같이 붉어진다.
CONFIRM_BOX_KEY = "confirm_send_box"
CONFIRM_CSS = f"""<style>
.st-key-{CONFIRM_BOX_KEY} button {{
  background:{common.COLOR_BLOCK} !important;
  border-color:{common.COLOR_BLOCK} !important;
  color:#ffffff !important;
}}
.st-key-{CONFIRM_BOX_KEY} button:hover {{ background:#e11d48 !important; }}
</style>"""


def _slot_titles(report_md: str) -> dict[str, str]:
    """자리 이름 → 그 자리의 제목. **문서에서 읽는다.**

    "5·6장(원인 분석·개선 제안)" 처럼 제목을 코드에 적으면, 장 구성이 바뀐 날
    확인 문구가 조용히 거짓말을 한다. 실제로 2장에 "원인 분석" 이라고 적힌 채
    나올 뻔했다.
    """
    _머리, 장들, _개발용 = report_step.split_chapters(report_md or "")
    제목 = {f"{n}장": t for n, t, _b in 장들}
    for _n, _t, 본문 in 장들:
        for line in 본문.splitlines():
            m = re.match(r"^###\s+(\d+-\d+)\.\s*(.+)$", line.strip())
            if m:
                제목[m.group(1)] = m.group(2).strip()
    return 제목


def _final_checklist(draft: dict, 미작성: list[str], 경고수: int,
                     기간: str, 제목: dict[str, str] | None = None) -> list[dict]:
    """마지막 게이트에서 사람이 확인할 항목.

    다른 게이트보다 많다. 여기서 통과하면 되돌릴 수 없고, 이 뒤에 오는 것은
    실제 발송이기 때문이다 (CLAUDE.md 1절). 항목마다 **확인할 값을 문구에 넣는다**
    — "수신자가 맞다" 만으로는 무엇을 확인했는지 기록에 남지 않는다.
    """
    항목 = [
        {"라벨": f"대상 기간이 맞다 ({기간})"},
        {"라벨": f"수신자가 맞다 ({', '.join(draft['to'])})"},
    ]
    if 경고수:
        항목.append({"라벨": f"검증 경고 {경고수}건을 확인했다"})
    if 미작성:
        # 문구를 강하게 쓴다. "알고 있다" 로는 비어 있는 채 나가는 것을 승인한
        # 것인지 알 수 없다. 제목은 문서에서 읽어 붙인다.
        이름 = ", ".join(
            f"{x}({(제목 or {}).get(x)})" if (제목 or {}).get(x) else x
            for x in 미작성
        )
        항목.append({"라벨": f"{이름}이 비어 있는 상태로 발송하는 것을 "
                          "확인했습니다"})
    항목.append({"라벨": f"첨부 파일 {len(draft['attachments'])}개 목록을 확인했다"})
    return 항목


def _confirm_send(draft: dict, 미작성: list[str], 경고수: int,
                  체크: list[str]) -> None:
    """발송 준비 최종본을 확정 저장한다. **메일을 보내지 않는다.**

    확정본을 email_final.html 로 따로 복사하는 이유: email.html 은 초안을 다시
    만들면 덮어써진다. 확정한 그 순간의 본문이 남아 있지 않으면 "무엇을
    확정했는가" 를 나중에 확인할 수 없다.
    """
    now = datetime.now().isoformat(timespec="seconds")
    st.session_state.sent_checks = 체크
    st.session_state.sent_at = now
    st.session_state.sent_confirmed = True

    run_dir = st.session_state.run_dir
    if not run_dir:
        st.session_state.sent_paths = []
        return
    base = Path(run_dir)
    기록 = {
        "발송확정_시각": now,
        "확인한_체크항목": 체크,
        "제목": draft["subject"],
        "수신자": draft["to"],
        "미작성_장_목록": 미작성,
        "검증_경고수": 경고수,
        "첨부_목록": draft["attachments"],
        "실제_발송": "하지 않음 — 이 앱은 메일 서버에 연결하지 않습니다 (8주차)",
    }
    (base / APPROVED_FILE).write_text(
        json.dumps(기록, ensure_ascii=False, indent=2), encoding="utf-8")
    (base / EMAIL_FINAL_FILE).write_text(
        '<!doctype html><html lang="ko"><head><meta charset="utf-8">'
        f'<title>{draft["subject"]}</title></head><body style="margin:0;">'
        f'{draft["body_html"]}</body></html>', encoding="utf-8")

    log_step.record(run_dir, log_step.S_GATE3, dict(기록, 상태="발송 확정"))

    # ── 8주차: 실제 발송이 붙는 자리 ────────────────────────────────
    # 여기까지가 6주차 범위다. 확정된 최종본이 저장됐고, 보낼 재료는 draft 에
    # 다 들어 있다(subject·to·from·body_html·body_text·attachments).
    #
    #   from pipeline import send
    #   if send.can_send(run_dir)[0]:
    #       결과 = send.send_email(draft, draft["attachments"])
    #       log_step.amend(run_dir, log_step.S_GATE3, {"발송": 결과})
    #
    # 지금은 부르지 않는다. pipeline/send.py 는 서명만 있고 NotImplementedError
    # 를 낸다 — 필요한 것(앱 비밀번호·SMTP 설정·첨부 인코딩·수신자 검증·인증
    # 오류 처리)은 그 파일의 설명에 적어 두었다.
    st.session_state.sent_paths = [str(base / APPROVED_FILE),
                                   str(base / EMAIL_FINAL_FILE),
                                   str(log_step.path_for(run_dir))]


def render_step8(metrics_cat: dict | None) -> None:
    """8단계 — 발송 확정. 최종본을 저장하는 데서 끝난다 (CLAUDE.md 5-3)."""
    draft = st.session_state.email_draft
    if draft is None:
        st.caption("7단계에서 이메일 초안을 만들면 확정할 수 있습니다.")
        return

    미작성 = email_draft.unwritten_slots(st.session_state.report_md or "")
    요약 = (st.session_state.val_result or {}).get("요약") or {}
    경고수 = int(요약.get(validate_step.SEV_WARN) or 0)
    차단수 = int(요약.get(validate_step.SEV_BLOCK) or 0)
    기간 = (st.session_state.report_meta or {}).get("대상 기간") or "-"

    # ── 이미 확정됨 ─────────────────────────────────────────────────
    if st.session_state.sent_confirmed:
        st.markdown(common.badge_html("확정됨", "확정 완료"), unsafe_allow_html=True)
        st.success(f"발송 준비 최종본을 확정했습니다 · {st.session_state.sent_at}")
        for p in st.session_state.sent_paths or []:
            st.caption(f"저장 위치 · {p}")
        with st.expander("확인한 항목", expanded=False):
            for c in st.session_state.sent_checks or []:
                st.markdown(f"- {c}")
        st.caption(
            "**되돌리기는 없습니다.** 확정은 이 실행의 끝이며, 되돌릴 수 있으면 "
            "확정이 아닙니다. 다시 만들려면 새 실행을 시작합니다."
        )
        if st.button("새 실행 시작", key="new_run"):
            reset_downstream()
            st.rerun()
        return

    # ── 검증 차단이면 확정 버튼을 만들지 않는다 ──────────────────────
    if 차단수:
        st.markdown(common.badge_html("차단", "확정할 수 없음"), unsafe_allow_html=True)
        st.error(
            f"검증 차단 {차단수}건이 남아 있습니다. 차단은 값이 거짓일 수 있다는 "
            "뜻이므로 확정 버튼을 만들지 않습니다. 3단계 검증 상세를 확인하고 "
            "원인을 해결한 뒤 다시 계산하세요."
        )
        return

    # ── 최종 확인 ───────────────────────────────────────────────────
    st.caption(
        "마지막 게이트입니다. 앞 게이트보다 확인할 항목이 많습니다 — 이 뒤에 "
        "오는 것은 실제 발송이고, 확정은 되돌릴 수 없습니다."
    )
    if 미작성:
        st.warning(
            f"리포트 {', '.join(미작성)}이 비어 있습니다. "
            "**차단하지 않습니다** — 초안 공유가 목적일 수 있기 때문입니다. "
            "대신 제목에 **(초안)** 이 표시됩니다."
        )

    항목 = _final_checklist(draft, 미작성, 경고수, 기간,
                          _slot_titles(st.session_state.report_md or ""))
    st.markdown("**최종 확인**")
    체크됨 = []
    for i, it in enumerate(항목):
        if st.checkbox(it["라벨"], key=f"chk8_{i}"):
            체크됨.append(it["라벨"])
    남은 = len(항목) - len(체크됨)

    st.markdown(common.html_table(
        ["항목", "값"],
        [["제목", common.esc(draft["subject"])],
         ["수신", common.esc(", ".join(draft["to"]))],
         ["첨부", common.esc(", ".join(a["filename"] for a in draft["attachments"])
                            or "없음")]],
    ), unsafe_allow_html=True)

    st.warning(
        "확정하면 발송 준비 최종본이 저장됩니다. "
        "**이 앱은 실제로 메일을 보내지 않습니다** (8주차에 구현)."
    )
    st.markdown(CONFIRM_CSS, unsafe_allow_html=True)
    with st.container(key=CONFIRM_BOX_KEY):
        st.markdown(common.badge_html("차단", "되돌릴 수 없음"),
                    unsafe_allow_html=True)
        if st.button("발송 확정", type="primary", key="confirm_send",
                     disabled=bool(남은)):
            _confirm_send(draft, 미작성, 경고수, 체크됨)
            st.rerun()
    if 남은:
        st.caption(f"확인 항목 {남은}개가 남아 확정할 수 없습니다.")


def render_run_log() -> None:
    """실행 기록을 사람이 읽는 표로 보여 준다.

    JSON 을 그대로 뿌리지 않는 이유: 이 파일은 "무엇을 확인했는지" 를 나중에
    되짚는 자리인데, 중첩된 JSON 은 눈으로 훑기 어렵다. 단계 순서대로 표를
    세워 8단계 흐름과 나란히 놓고 볼 수 있게 한다.
    """
    run_dir = st.session_state.run_dir or st.session_state.last_run_dir
    if not run_dir:
        return
    log = log_step.load(run_dir)
    if not log:
        return

    st.divider()
    with st.expander("실행 기록 보기", expanded=False):
        st.caption(
            f"{log_step.path_for(run_dir)} — 같은 파일·같은 카탈로그·같은 원고로 "
            "다시 만들면 같은 결과가 나와야 합니다 (CLAUDE.md 5-5)."
        )
        st.markdown("**실행 요약**")
        st.markdown(common.html_table(
            ["항목", "값"],
            [[common.esc(k), common.esc(v)] for k, v in log_step.summary_rows(log)],
        ), unsafe_allow_html=True)

        for 단계 in log_step.steps_present(log):
            행 = log_step.rows_for_step(log, 단계)
            if not 행:
                continue
            st.markdown(f"**{common.esc(단계)}**")
            st.markdown(common.html_table(
                ["항목", "값"],
                [[common.esc(k), common.esc(v)] for k, v in 행],
            ), unsafe_allow_html=True)

        st.download_button(
            "run_log.json 다운로드",
            data=json.dumps(log, ensure_ascii=False, indent=2).encode("utf-8"),
            file_name="run_log.json",
            mime="application/json",
            key="dl_run_log",
        )


def render_step_header(s: dict) -> None:
    status = step_status(s["n"])
    st.markdown(
        f'<div style="display:flex;align-items:center;gap:10px;">'
        f'<h3 style="margin:0;">{s["n"]}. {s["title"]}</h3>'
        f'{common.badge_html(status)}'
        f'<span style="color:{common.COLOR_NONE};font-size:0.82rem;">'
        f'주체 · {s["actor"]}</span></div>',
        unsafe_allow_html=True,
    )


def main() -> None:
    st.set_page_config(page_title="월간 리포트 자동화", layout="wide")
    init_state()

    st.title("월간 리포트 자동화")
    st.caption(
        "데이터 파일 하나를 넣으면 지표 계산부터 이메일 초안까지 흐르고, "
        "사용자는 넣기 한 번과 승인 세 번만 합니다."
    )

    _render_deploy_notice()

    metrics_cat = common.load_catalog(config.METRICS_CATALOG_PATH)
    schema_cat = common.load_catalog(config.SCHEMA_CATALOG_PATH)
    # 사이드바는 단계 렌더가 끝난 뒤에 그린다. 계산·검증이 st.session_state.step 을
    # 바꾸므로, 먼저 그리면 진행 상태가 한 박자 늦게 보인다 (st.sidebar 는 호출
    # 순서와 무관하게 사이드바 영역에 들어간다).
    for s in STEPS:
        st.divider()
        render_step_header(s)

        if not is_unlocked(s["n"]):
            st.caption("앞 단계가 끝나면 열립니다.")
            continue

        if st.session_state.loaded_run and s["n"] < 8:
            render_loaded_step(s)
        elif s["n"] == 1:
            render_step1()
        elif s["n"] == 2:
            render_step2(metrics_cat, schema_cat)
        elif s["n"] == 3:
            render_step3(metrics_cat)
        elif s["n"] == 4:
            render_step4(metrics_cat)
        elif s["n"] == 5:
            render_step5(metrics_cat)
        elif s["n"] == 6:
            render_step6(metrics_cat, schema_cat)
        elif s["n"] == 7:
            render_step7(metrics_cat, schema_cat)
        elif s["n"] == 8:
            render_step8(metrics_cat)
        else:
            st.caption("이 단계는 아직 구현하지 않았습니다.")

        if s["gate"]:
            st.caption(f"게이트 · {s['gate']} — 사용자 승인 없이 다음 단계로 넘어가지 않습니다.")

    render_run_log()
    render_sidebar(metrics_cat, schema_cat)


if __name__ == "__main__":
    main()
