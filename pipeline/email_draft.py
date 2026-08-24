"""7단계 — 이메일 초안.

**보내지 않는다.** 이 모듈은 제목·수신자·본문·첨부 목록을 만드는 데서 끝난다.
SMTP 를 쓰지 않고, 소켓을 열지 않는다 (CLAUDE.md 5-3). 8주차에 이 결과를
그대로 메일 서버에 넘기면 완성되는 형태여야 하므로, 반환 모양을 메일 라이브러리가
바로 받을 수 있는 키(subject·to·from·body_html·body_text·attachments)로 맞춘다.

본문에 무엇을 넣지 않는가
─────────────────────────────────────────────────────────────────────
- **리포트 전문** — 첨부로 보낸다. 메일 본문에 다 넣으면 어느 것이 원본인지
  흐려지고, 나중에 고친 리포트와 이미 보낸 메일이 어긋난다.
- **차트 이미지** — 많은 메일 클라이언트가 원격 이미지를 막고, 이 환경의
  kaleido 는 불안정하다 (DESIGN.md). 표와 글자만 쓴다.
- **해석·제안 문장** — 리포트 5·6장에 있고, 그마저 **비어 있을 수 있다.**
  앱이 대신 쓰지 않는다 (CLAUDE.md 1절).

문장은 phrasing 이 만든다
─────────────────────────────────────────────────────────────────────
"청구 매출은 전월 대비 +22.84% 로 임계값 5% 를 초과했다" 같은 문장을 여기서
다시 조립하지 않는다. 리포트와 메일이 같은 지표를 두고 다른 말을 하면 어느
쪽이 맞는지 확인할 방법이 없다.
"""

from __future__ import annotations

import html
import re
from pathlib import Path
from typing import Any

import pandas as pd

import common
import config
from pipeline import phrasing
from pipeline import report as report_step
from pipeline import validate as validate_step

# 본문 표에 넣을 지표 수. 4 미만이면 요약이라 하기 어렵고, 6 을 넘으면 메일에서
# 리포트를 다시 읽는 것과 다르지 않다.
KEY_METRIC_MIN = 4
KEY_METRIC_MAX = 6

# 첨부 후보. 없는 파일은 목록에서 빼고 본문에 그 사실을 적는다.
ATTACHMENT_FILES = ("report.pdf", "report.md", "metrics.csv", "comparison.csv")

_LIMIT_SUB_RE = re.compile(r"^###\s+7-\d+\.\s*(.+)$")
_SUBSECTION_RE = re.compile(r"^###\s+(\d+-\d+)\.")


# ── 재료 모으기 ─────────────────────────────────────────────────────────


def _period(run_context: dict) -> str:
    return str(run_context.get("period") or "-")


def unwritten_slots(report_md: str) -> list[str]:
    """아직 자리표시자가 남은 **자리**. 문서를 보고 판정한다.

    "사람이 쓰는 장" 목록으로 세면 원고를 채운 뒤에도 초안이라고 말하게 된다.
    실제 문서에 표식이 남아 있는지가 유일한 근거다.

    장이 아니라 자리로 센다 — 1장은 자동 생성 장이고 그 안의 소절(1-4)만
    사람 자리다. "1장이 비어 있습니다" 라고 적으면 요약 전체가 없는 줄 안다.
    """
    _머리, 장들, _개발용 = report_step.split_chapters(report_md)
    자리: list[str] = []
    for n, _제목, 본문 in 장들:
        소절 = None
        for line in 본문.splitlines():
            m = _SUBSECTION_RE.match(line.strip())
            if m:
                소절 = m.group(1)
                continue
            if line.strip().startswith(">") and report_step.PLACEHOLDER_MARK in line:
                자리.append(소절 or f"{n}장")
                소절 = None
    return 자리


def validation_counts(run_context: dict) -> dict[str, int]:
    요약 = (run_context.get("validation") or {}).get("요약") or {}
    등급 = (validate_step.SEV_BLOCK, validate_step.SEV_WARN,
            validate_step.SEV_PASS, validate_step.SEV_UNKNOWN)
    return {k: int(요약.get(k) or 0) for k in 등급}


# 본문에서 먼저 보여야 하는 한계. 값 자체를 못 믿게 만드는 것이라 목록 맨 앞에
# 두고 표시를 붙인다 — 메일은 리포트 전문을 담지 않으므로, 본문만 읽는 사람이
# 이것을 놓치면 "매출 5% 감소" 를 사실로 읽는다.
LIMIT_HIGHLIGHT = "입력 데이터 품질"


def limit_titles(report_md: str) -> list[str]:
    """리포트 7장의 **소절 제목만** 뽑는다.

    한계 본문을 메일에 옮기면 길어지고, 옮기는 순간 리포트와 메일 두 벌이 된다.
    제목만 적어 "무엇을 못 봤는지" 를 알리고 상세는 첨부에서 읽게 한다.
    """
    _머리, 장들, _개발용 = report_step.split_chapters(report_md)
    본문 = next((b for n, _t, b in 장들 if n == 7), "")
    제목 = [m.group(1).strip() for m in
          (_LIMIT_SUB_RE.match(ln.strip()) for ln in 본문.splitlines()) if m]
    # 입력 데이터 품질이 있으면 맨 앞으로. 순서가 곧 읽는 순서다.
    앞 = [t for t in 제목 if LIMIT_HIGHLIGHT in t]
    return 앞 + [t for t in 제목 if t not in 앞]


def limit_ref(report_md: str) -> str | None:
    """입력 데이터 품질 소절의 번호. "한계 7-5 참고" 처럼 가리키기 위한 것이다.

    번호를 코드에 적지 않고 문서에서 읽는다 — 소절이 하나 늘면 번호가 밀리는데,
    그때 없는 절을 가리키면 받는 사람이 찾다가 만다.
    """
    _머리, 장들, _개발용 = report_step.split_chapters(report_md)
    본문 = next((b for n, _t, b in 장들 if n == 7), "")
    for ln in 본문.splitlines():
        m = re.match(r"^###\s+(7-\d+)\.\s*(.+)$", ln.strip())
        if m and LIMIT_HIGHLIGHT in m.group(2):
            return m.group(1)
    return None


def key_metrics(run_context: dict) -> list[dict]:
    """본문 표에 넣을 지표. **변동이 큰 것부터** 고른다.

    순서는 report._change_ranking() 이 정한다 — 임계값 초과 먼저, 그다음 변동률
    큰 순. 메일이 따로 정렬하면 리포트의 "변동이 큰 지표" 와 순서가 달라진다.

    비교할 수 있는 지표가 모자라면 계산된 지표로 채운다. 표가 두 줄이면 요약이
    아니라 조각이다.
    """
    specs = (run_context.get("metrics_catalog") or {}).get("metrics") or {}
    순위 = report_step._change_ranking(run_context)

    고른것: list[dict] = []
    for d in 순위[:KEY_METRIC_MAX]:
        row = d["row"]
        mid = row["metric_id"]
        spec = d["spec"]
        고른것.append({
            "metric_id": mid,
            "지표명": spec.get("지표명", mid),
            "당월": phrasing.fmt_value(row["당월"], row.get("유형"),
                                     spec.get("지표명", mid), spec=spec or None,
                                     specs=specs),
            "전월": phrasing.fmt_value(row["전월"], row.get("유형"),
                                     spec.get("지표명", mid), spec=spec or None,
                                     specs=specs),
            "변화율": f"{d['rate']:+.1f}%",
            "초과": d["초과"],
        })

    if len(고른것) >= KEY_METRIC_MIN:
        return 고른것

    쓴것 = {m["metric_id"] for m in 고른것}
    cur = report_step._target_rows(run_context)
    for _i, r in cur.iterrows():
        if len(고른것) >= KEY_METRIC_MIN:
            break
        mid = r["metric_id"]
        if mid in 쓴것:
            continue
        spec = specs.get(mid, {}) or {}
        고른것.append({
            "metric_id": mid,
            "지표명": spec.get("지표명", mid),
            "당월": phrasing.fmt_value(r["value"], r.get("유형"),
                                     spec.get("지표명", mid), spec=spec or None,
                                     specs=specs),
            "전월": "-",   # 비교 대상이 없어 고른 지표다. 없는 값을 말로 채우지 않는다
            "변화율": "-",
            "초과": False,
        })
    return 고른것


def big_changes(run_context: dict, ref: str | None = None) -> list[str]:
    """임계값을 넘은 지표를 문장으로. phrasing 이 만든 문장을 그대로 쓴다.

    입력 데이터 품질 한계가 있으면 문장 끝에 "(한계 7-N 참고)" 를 붙인다.
    변동 목록만 읽고 넘어가는 사람이 가장 많고, 그 사람이 놓치면 안 되는 것이
    "이 변동이 데이터 문제일 수 있다" 이기 때문이다.
    """
    specs = (run_context.get("metrics_catalog") or {}).get("metrics") or {}
    꼬리 = f" (한계 {ref} 참고)" if ref else ""
    return [
        phrasing.describe_change(d["row"], d["th"], spec=d["spec"], specs=specs) + 꼬리
        for d in report_step._change_ranking(run_context) if d["초과"]
    ]


def collect_attachments(run_dir: Any) -> tuple[list[dict], list[str]]:
    """(첨부 목록, 없는 파일 목록).

    **실제로 붙이지 않는다.** 파일명·경로·크기만 적는다 (8주차에 이 목록을 들고
    붙인다). 없는 파일을 목록에 넣지 않는 이유는 받는 사람이 "첨부됐다" 고
    읽기 때문이다 — 없으면 없다고 본문에 적는다.
    """
    if not run_dir:
        return [], list(ATTACHMENT_FILES)
    base = Path(run_dir)
    붙임, 없음 = [], []
    for name in ATTACHMENT_FILES:
        p = base / name
        if p.exists():
            붙임.append({"filename": name, "path": str(p),
                         "size": p.stat().st_size})
        else:
            없음.append(name)
    return 붙임, 없음


# ── 제목 ────────────────────────────────────────────────────────────────


def build_subject(run_context: dict, report_md: str) -> str:
    """제목. 꼬리표는 **받은 편지함에서 판단에 쓰이는 표시**다.

    (확인 필요) — 검증에 경고가 있다. 숫자를 그대로 인용하기 전에 볼 것이 있다.
    (초안)      — 사람이 쓸 장이 비어 있다. 아직 배포본이 아니다.
    둘 다 붙을 수 있다. 하나로 뭉뚱그리면 무엇이 문제인지 열어 봐야 안다.
    """
    cnt = validation_counts(run_context)
    제목 = f"{config.EMAIL_SUBJECT_PREFIX} CS 지표 리포트 {_period(run_context)}"
    if cnt[validate_step.SEV_WARN] or cnt[validate_step.SEV_BLOCK]:
        제목 += " (확인 필요)"
    if unwritten_slots(report_md):
        제목 += " (초안)"
    return 제목


# ── 본문 ────────────────────────────────────────────────────────────────
#
# 이메일 HTML 은 웹 HTML 이 아니다. 클라이언트마다 렌더러가 다르고, 상당수가
# <head> 와 <style> 을 통째로 지운다. 그래서 아래 규칙을 지킨다.
#
#   - 스타일은 전부 인라인 style= 로 넣는다. <style> 태그를 쓰지 않는다.
#   - 레이아웃은 <table> 로 짠다. flexbox·grid 는 Outlook 계열에서 무시된다.
#   - 이미지를 넣지 않는다. 대부분의 클라이언트가 원격 이미지를 기본 차단한다.
#   - 웹폰트를 쓰지 않는다. 시스템 폰트 목록으로 적는다.
#   - 본문 폭은 600px. 이메일에서 굳어진 폭이고, 좁은 창에서도 가로 스크롤이 없다.
#   - 투명도(8자리 hex, rgba)를 쓰지 않는다. 오래된 클라이언트가 색을 통째로
#     버린다 — 옅은 색이 필요하면 흰색과 섞어 6자리 hex 로 만든다(_tint).

# 시스템 폰트만. 한글이 먼저 오도록 적는다.
FONT_STACK = "'Malgun Gothic','맑은 고딕',sans-serif"

# 이메일 표준 폭.
BODY_WIDTH = 600

# 머리띠 배경. **상태 4색을 쓰지 않는다** — emerald 나 amber 로 칠하면 머리띠가
# 판정으로 읽힌다. 판정이 아닌 색은 판정 팔레트 밖에서 고른다.
HEADER_BG = "#1e293b"
BORDER = "#e2e8f0"
PAGE_BG = "#f1f5f9"


def _esc(v: Any) -> str:
    return html.escape(str(v))


def _tint(hex_color: str, ratio: float = 0.12) -> str:
    """색을 흰색과 섞어 옅은 6자리 hex 로. 투명도 표기를 피하기 위한 것이다."""
    h = hex_color.lstrip("#")
    r, g, b = (int(h[k:k + 2], 16) for k in (0, 2, 4))
    mix = lambda c: round(c * ratio + 255 * (1 - ratio))
    return f"#{mix(r):02x}{mix(g):02x}{mix(b):02x}"


def _badge(text: str, color: str) -> str:
    """상태 배지. span 이 아니라 표로 만든다 — Outlook 은 인라인 요소의 padding 을
    무시해서 span 배지는 글자만 남는다."""
    return (
        '<table cellpadding="0" cellspacing="0" border="0" role="presentation" '
        'style="display:inline-block;margin:0 6px 6px 0;"><tr>'
        f'<td style="padding:4px 11px;background:{_tint(color)};'
        f'border:1px solid {color};color:{color};font-size:12px;font-weight:bold;'
        f'font-family:{FONT_STACK};white-space:nowrap;">{_esc(text)}</td>'
        "</tr></table>"
    )


def _section(title: str, inner: str) -> str:
    """소제목 + 내용 한 덩어리."""
    return (
        f'<tr><td style="padding:18px 24px 0;font-family:{FONT_STACK};'
        f'font-size:15px;font-weight:bold;color:#0f172a;">{_esc(title)}</td></tr>'
        f'<tr><td style="padding:8px 24px 0;font-family:{FONT_STACK};'
        f'font-size:13px;color:#0f172a;line-height:1.6;">{inner}</td></tr>'
    )


def _para(text: str, color: str = "#0f172a", size: int = 13) -> str:
    return (f'<div style="font-family:{FONT_STACK};font-size:{size}px;'
            f'color:{color};line-height:1.6;">{_esc(text)}</div>')


def _bullets(items: list[str]) -> str:
    """목록. <ul> 대신 표로 그린다 — 클라이언트마다 들여쓰기가 제각각이다."""
    행 = "".join(
        f'<tr><td valign="top" style="padding:2px 6px 2px 0;font-family:{FONT_STACK};'
        f'font-size:13px;color:{common.COLOR_NONE};">·</td>'
        f'<td style="padding:2px 0;font-family:{FONT_STACK};font-size:13px;'
        f'color:#0f172a;line-height:1.6;">{_esc(t)}</td></tr>'
        for t in items
    )
    return ('<table cellpadding="0" cellspacing="0" border="0" role="presentation" '
            f'style="width:100%;">{행}</table>')


def _html_table(head: list[str], rows: list[list[str]],
                색: list[str | None] | None = None) -> str:
    """테두리가 있는 표. 셀마다 테두리를 직접 준다 — border-collapse 만 믿으면
    Outlook 에서 테두리가 사라진다."""
    th = "".join(
        f'<th align="left" style="padding:7px 10px;background:#f8fafc;'
        f'border:1px solid {BORDER};font-family:{FONT_STACK};font-size:12px;'
        f'color:#334155;">{_esc(h)}</th>' for h in head
    )
    tr = []
    for i, row in enumerate(rows):
        칠 = (색[i] if 색 and i < len(색) else None) or "#0f172a"
        cells = []
        for j, c in enumerate(row):
            끝열 = (j == len(row) - 1) and 색 is not None
            style = (f"padding:7px 10px;border:1px solid {BORDER};"
                     f"font-family:{FONT_STACK};font-size:13px;"
                     + (f"color:{칠};font-weight:bold;" if 끝열 else "color:#0f172a;"))
            cells.append(f'<td style="{style}">{_esc(c)}</td>')
        tr.append("<tr>" + "".join(cells) + "</tr>")
    return (
        '<table cellpadding="0" cellspacing="0" border="0" role="presentation" '
        'style="width:100%;border-collapse:collapse;">'
        f"<thead><tr>{th}</tr></thead><tbody>{''.join(tr)}</tbody></table>"
    )


def verdict_color(판정: str) -> str:
    """검증 판정의 색. 화면·리포트·PDF 와 같은 대응을 쓴다 (CLAUDE.md 7절)."""
    return common.status_color(판정)


def build_body(run_context: dict, report_md: str) -> tuple[str, str]:
    """(HTML 본문, 텍스트 본문). 두 본문은 **같은 내용**이어야 한다.

    HTML 을 못 읽는 클라이언트에서 다른 요약을 읽게 되면, 같은 메일을 받은 두
    사람이 다른 이야기를 하게 된다. 그래서 재료를 한 번만 모으고 두 벌로 그린다.
    """
    period = _period(run_context)
    생성 = run_context.get("생성일시") or "-"
    cat = (run_context.get("metrics_catalog") or {}).get("_meta") or {}
    cnt = validation_counts(run_context)
    판정 = str((run_context.get("validation") or {}).get("판정") or "-")
    지표 = key_metrics(run_context)
    참고 = limit_ref(report_md)
    변동 = big_changes(run_context, 참고)
    한계 = limit_titles(report_md)
    붙임, 없는첨부 = collect_attachments(run_context.get("run_dir"))
    미작성 = unwritten_slots(report_md)

    검증문 = (f"차단 {cnt[validate_step.SEV_BLOCK]}건 · "
             f"경고 {cnt[validate_step.SEV_WARN]}건 · "
             f"통과 {cnt[validate_step.SEV_PASS]}건 · "
             f"확인불가 {cnt[validate_step.SEV_UNKNOWN]}건")

    # ── HTML ────────────────────────────────────────────────────────
    구역: list[str] = []

    # 머리띠
    구역.append(
        f'<tr><td style="background:{HEADER_BG};padding:22px 24px;">'
        f'<div style="font-family:{FONT_STACK};font-size:19px;font-weight:bold;'
        f'color:#ffffff;line-height:1.4;">CS 지표 리포트</div>'
        f'<div style="font-family:{FONT_STACK};font-size:13px;color:#cbd5e1;'
        f'padding-top:4px;">대상 기간 {_esc(period)} · 생성일시 {_esc(생성)}</div>'
        "</td></tr>"
    )

    # 검증 배지 — 판정과 초안 여부를 색으로 먼저 알린다
    배지 = [_badge(f"검증 {판정}", verdict_color(판정))]
    if cnt[validate_step.SEV_BLOCK]:
        배지.append(_badge(f"차단 {cnt[validate_step.SEV_BLOCK]}건", common.COLOR_BLOCK))
    if cnt[validate_step.SEV_WARN]:
        배지.append(_badge(f"경고 {cnt[validate_step.SEV_WARN]}건", common.COLOR_WARN))
    if 미작성:
        배지.append(_badge(f"초안 · 미작성 {len(미작성)}자리", common.COLOR_WARN))
    구역.append(
        f'<tr><td style="padding:18px 24px 0;">{"".join(배지)}</td></tr>'
    )
    if 미작성:
        구역.append(
            f'<tr><td style="padding:6px 24px 0;">'
            f'<table cellpadding="0" cellspacing="0" border="0" role="presentation" '
            f'style="width:100%;background:{_tint(common.COLOR_WARN)};'
            f'border-left:4px solid {common.COLOR_WARN};"><tr>'
            f'<td style="padding:10px 12px;font-family:{FONT_STACK};font-size:13px;'
            f'color:#0f172a;line-height:1.6;">'
            f'<b>초안입니다.</b> {_esc(", ".join(미작성))}이 아직 비어 있습니다. '
            f'사람이 작성해야 하는 자리이며, 앱은 채우지 않습니다.'
            f"</td></tr></table></td></tr>"
        )

    구역.append(_section("핵심 지표", _html_table(
        ["지표", "당월", "전월", "변화율"],
        [[m["지표명"], m["당월"], m["전월"], m["변화율"]] for m in 지표],
        색=[common.COLOR_WARN if m["초과"] else common.COLOR_NONE for m in 지표],
    )))

    구역.append(_section(
        "전월 대비 변동이 큰 지표",
        _bullets(변동) if 변동 else _para("임계값을 넘은 지표가 없습니다."),
    ))

    구역.append(_section(
        "검증 결과",
        _para(f"3단계 기계적 검증 판정 {판정} — {검증문}."),
    ))

    # 입력 데이터 품질 한계가 있으면 안내 문구를 바꾸고 amber 로 세운다.
    # "참고하세요" 로는 값 자체를 못 믿는다는 뜻이 전달되지 않는다.
    급함 = any(LIMIT_HIGHLIGHT in t for t in 한계)
    안내 = ("입력 데이터 품질에 한계가 있습니다. 위 수치를 추이로 읽기 전에 "
          "리포트 7장을 먼저 확인하세요. 상세는 첨부에 있습니다."
          if 급함 else
          "아래 항목이 리포트 7장에 적혀 있습니다. 상세는 첨부에서 확인하세요.")
    구역.append(_section(
        "한계",
        (_para(안내, common.COLOR_WARN if 급함 else common.COLOR_NONE, 12)
         + _bullets(한계))
        if 한계 else _para("리포트에 한계 항목이 없습니다."),
    ))

    첨부칸 = (_html_table(["파일", "크기"],
                       [[a["filename"], f"{a['size']:,} bytes"] for a in 붙임])
            if 붙임 else _para("첨부할 파일이 없습니다."))
    if 없는첨부:
        첨부칸 += _para(f"아직 만들어지지 않은 파일: {', '.join(없는첨부)}",
                     common.COLOR_NONE, 12)
    구역.append(_section("첨부", 첨부칸))

    구역.append(
        f'<tr><td style="padding:22px 24px 24px;">'
        f'<table cellpadding="0" cellspacing="0" border="0" role="presentation" '
        f'style="width:100%;border-top:1px solid {BORDER};"><tr><td '
        f'style="padding-top:12px;font-family:{FONT_STACK};font-size:11px;'
        f'color:{common.COLOR_NONE};line-height:1.6;">'
        f'{_esc(report_step.TOOL_NAME)} 로 자동 생성 · 카탈로그 '
        f'{_esc(cat.get("생성일시", "-"))} (지표 {_esc(cat.get("항목수", "-"))}종)<br>'
        f'해석과 개선 방향은 첨부 리포트 5·6장에 있습니다. '
        f'이 메일은 값과 변동만 전합니다.'
        f"</td></tr></table></td></tr>"
    )

    body_html = (
        f'<table cellpadding="0" cellspacing="0" border="0" role="presentation" '
        f'style="width:100%;background:{PAGE_BG};margin:0;padding:0;"><tr>'
        f'<td align="center" style="padding:20px 10px;">'
        f'<table cellpadding="0" cellspacing="0" border="0" role="presentation" '
        f'width="{BODY_WIDTH}" style="width:{BODY_WIDTH}px;max-width:100%;'
        f'background:#ffffff;border:1px solid {BORDER};">'
        f'{"".join(구역)}'
        "</table></td></tr></table>"
    )

    # ── 텍스트 ──────────────────────────────────────────────────────
    # 표를 쓰지 않고 목록으로만 적는다. 고정폭 표를 흉내 내면 창 너비에 따라
    # 줄이 접혀 오히려 읽기 어려워진다.
    t: list[str] = [
        f"CS 지표 리포트 — {period}",
        f"대상 기간 {period} · 생성일시 {생성}",
        f"검증 {판정} — {검증문}",
        "",
    ]
    if 미작성:
        t += [f"[초안] {', '.join(미작성)}이 아직 비어 있습니다. "
              "사람이 작성해야 하는 자리이며, 앱은 채우지 않습니다.", ""]
    t += ["■ 핵심 지표"]
    t += [f"  - {m['지표명']}: {m['당월']} (전월 {m['전월']}, {m['변화율']})"
          + ("  ← 임계값 초과" if m["초과"] else "") for m in 지표]
    t += ["", "■ 전월 대비 변동이 큰 지표"]
    t += [f"  - {s}" for s in 변동] or ["  임계값을 넘은 지표가 없습니다."]
    t += ["", "■ 한계"]
    if any(LIMIT_HIGHLIGHT in x for x in 한계):
        t += ["  입력 데이터 품질에 한계가 있습니다. 위 수치를 추이로 읽기 전에 "
              "리포트 7장을 먼저 확인하세요."]
    t += [f"  - {x}" for x in 한계] or ["  리포트에 한계 항목이 없습니다."]
    t += ["", "■ 첨부"]
    t += [f"  - {a['filename']} ({a['size']:,} bytes)" for a in 붙임] \
        or ["  첨부할 파일이 없습니다."]
    if 없는첨부:
        t += [f"  아직 만들어지지 않은 파일: {', '.join(없는첨부)}"]
    t += ["",
          f"{report_step.TOOL_NAME} 로 자동 생성 · 카탈로그 "
          f"{cat.get('생성일시', '-')} (지표 {cat.get('항목수', '-')}종)",
          "해석과 개선 방향은 첨부 리포트 5·6장에 있습니다. 이 메일은 값과 변동만 전합니다."]

    return body_html, "\n".join(t)


# ── 조립 ────────────────────────────────────────────────────────────────


def build_email(run_context: dict, report_md: str) -> dict:
    """이메일 초안을 만든다. **보내지 않는다.**

    run_context 는 리포트를 만들 때 쓴 것과 같은 것을 받는다. 여기에
    `run_dir` 이 있으면 그 폴더에서 첨부 후보를 찾는다.

    수신자는 config 의 예시값을 쓴다. 실제 주소를 코드에 쓰지 않는다 —
    이 저장소는 학습용으로 공유되고, 주소는 한 번 적히면 지워도 이력에 남는다.
    """
    body_html, body_text = build_body(run_context, report_md)
    붙임, _없음 = collect_attachments(run_context.get("run_dir"))
    return {
        "subject": build_subject(run_context, report_md),
        "to": list(config.EMAIL_TO),
        "from": config.EMAIL_FROM,
        "body_html": body_html,
        "body_text": body_text,
        "attachments": 붙임,
    }
