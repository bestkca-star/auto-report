"""6단계 — 리포트 PDF.

**마크다운 리포트를 그대로 옮긴다.** 값을 다시 계산하지도, 문장을 새로 쓰지도
않는다. 입력은 report.build_report() 가 만든 마크다운 한 덩어리이고, 그래서
화면·report.md·report.pdf 세 곳이 같은 내용을 말한다 (CLAUDE.md 7절).

지키는 것
─────────────────────────────────────────────────────────────────────
- **차트 이미지를 넣지 않는다.** kaleido(Plotly 정적 이미지)가 이 환경에서
  불안정하다 — 크롬 프로세스가 여러 개 뜨면서 멈춘다 (DESIGN.md). 텍스트와
  표만 쓴다.
- **상태 색은 화면과 같다.** common.STATUS_COLORS 에서 가져온다. 화면에서
  경고인 항목이 PDF 에서 정상으로 보이면 안 된다 (CLAUDE.md 7절).
- **fpdf2 는 상태 저장형이다.** set_draw_color() 로 한 번 색을 바꾸면 이후
  그려지는 모든 선이 그 색을 물려받는다. 강조색을 쓴 뒤에는 반드시 되돌린다
  — 이 모듈은 _line() 하나로만 선 색을 바꾸고, 색을 쓴 함수가 스스로 되돌린다.
- **폰트가 없으면 만들지 않는다.** 없는 채로 그리면 한글이 전부 네모로 나오는
  PDF 가 조용히 만들어진다. fonts_ready() 로 먼저 확인하고, 부르는 쪽이 화면에
  준비 방법을 띄운다.

fpdf2 의 markdown=True 는 `**굵게**` 만 쓴다. `__기울임__` 은 켜지 않는다 —
지표 id(`usage_decline_rate_3m`)의 밑줄이 짝을 이뤄 엉뚱한 구간이 기울어진다.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import common
import config
from pipeline import report as report_step

# ── 색 ──────────────────────────────────────────────────────────────────
# 화면과 같은 팔레트. 여기서 새로 만들지 않는다.

INK = (17, 24, 39)          # 본문 글자. 선 색의 기본값이기도 하다
MUTED = _MUTED = tuple(int(common.COLOR_NONE[i:i + 2], 16) for i in (1, 3, 5))
LINE = (203, 213, 225)      # 표 테두리 (slate-300)
HEAD_FILL = (241, 245, 249)  # 표 머리 배경 (slate-100)


def _rgb(hex_color: str) -> tuple[int, int, int]:
    h = hex_color.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def status_rgb(text: str) -> tuple[int, int, int]:
    """상태 문자열의 색. 화면과 같은 대응을 쓴다."""
    return _rgb(common.status_color(text))


# ── 치수 ────────────────────────────────────────────────────────────────

MARGIN = 15
SIZE_TITLE = 20
SIZE_H2 = 14
SIZE_H3 = 11
SIZE_H4 = 9.5
SIZE_BODY = 9
SIZE_SMALL = 8
SIZE_TABLE = 7.5

# 상태 색을 입힐 표 열. 열 이름으로 고른다 — 셀 값만 보고 칠하면 지표명에
# 우연히 섞인 낱말까지 색이 든다.
STATUS_COLUMNS = ("상태", "판정", "비교상태")


# ── 폰트 ────────────────────────────────────────────────────────────────

FONT = "NotoSansKR"


def fonts_ready() -> tuple[bool, list[Path]]:
    """(쓸 수 있는가, 없는 파일 목록)."""
    필요 = [config.FONT_REGULAR, config.FONT_BOLD]
    없음 = [p for p in 필요 if not p.exists()]
    return (not 없음), 없음


def font_help() -> str:
    """화면에 띄울 폰트 준비 안내 (마크다운).

    콘솔용 안내는 scripts/get_fonts.py 가 따로 갖는다. 같은 내용을 두 벌 두는
    것이 아니라 **매체가 다르다** — 여기는 앱 화면, 저기는 실행 결과다.
    바뀌면 안 되는 값(경로·파일명)은 양쪽 다 config 에서 읽는다.
    """
    return f"""**PDF 를 만들려면 한글 폰트가 필요합니다.**

터미널에서 아래를 실행하면 받아서 자리에 놓습니다.

```
{config.FONT_SETUP_CMD}
```

손으로 준비하려면 [Google Fonts]({config.FONT_SOURCE_PAGE}) 에서
"Get font → Download all" 로 zip 을 받아, 그 안 `static/` 폴더의 두 파일을
아래 경로에 **이 이름 그대로** 둡니다.

- `{config.FONT_REGULAR}`
- `{config.FONT_BOLD}`

zip 에 `static/` 이 없고 `NotoSansKR[wght].ttf` 하나뿐이면 그것은 가변 폰트입니다.
fpdf2 에서 굵기가 어긋나므로 `{config.FONT_SETUP_CMD} --from-file <받은 파일>` 로
정적 폰트를 만들어 씁니다.

폰트가 없어도 **마크다운 리포트는 그대로 쓸 수 있습니다.** PDF 만 잠깁니다."""


# ── 마크다운 → 블록 ────────────────────────────────────────────────────

_H_RE = re.compile(r"^(#{1,6})\s+(.*)$")
_HR_RE = re.compile(r"^-{3,}$")
_ITALIC_PAREN_RE = re.compile(r"^_\((.*)\)_$")


def _inline(text: str) -> str:
    """한 줄을 fpdf2 가 그릴 수 있는 형태로.

    - 백틱은 뗀다. 화면에서는 코드 표시지만 PDF 에는 그 서식이 없다. 남겨 두면
      `usage_history` 가 백틱까지 그대로 찍힌다.
    - `_(…)_` 는 괄호만 남긴다. fpdf2 의 기울임 표기(`__…__`)로 바꾸지 않는다.
    """
    s = _ITALIC_PAREN_RE.sub(r"(\1)", text.strip())
    return s.replace("`", "")


def _is_block_start(line: str) -> bool:
    s = line.strip()
    return (not s or s.startswith(("|", ">", "- ", "#", "<!--"))
            or bool(_HR_RE.match(s)))


def blocks(md: str):
    """마크다운을 (종류, 값) 블록으로 끊는다.

    리포트가 실제로 쓰는 것만 다룬다 — 제목·문단·목록·인용·표·구분선.
    범용 마크다운 파서를 만들지 않는다. 리포트가 새 서식을 쓰기 시작하면
    그때 여기에 한 줄 늘리는 편이, 안 쓰는 규칙을 미리 쌓아 두는 것보다 낫다.
    """
    lines = md.splitlines()
    i, n = 0, len(lines)
    while i < n:
        raw = lines[i]
        s = raw.strip()
        if not s or s.startswith("<!--"):
            i += 1
            continue
        if _HR_RE.match(s):
            yield ("hr", None)
            i += 1
            continue
        m = _H_RE.match(s)
        if m:
            yield ("h", (len(m.group(1)), _inline(m.group(2))))
            i += 1
            continue
        if s.startswith("|"):
            rows = []
            while i < n and lines[i].strip().startswith("|"):
                rows.append(lines[i].strip())
                i += 1
            yield ("table", rows)
            continue
        if s.startswith(">"):
            quoted = []
            while i < n and lines[i].strip().startswith(">"):
                quoted.append(_inline(lines[i].strip().lstrip(">")))
                i += 1
            yield ("quote", quoted)
            continue
        if s.startswith("- "):
            items = []
            while i < n and lines[i].strip().startswith("- "):
                items.append(_inline(lines[i].strip()[2:]))
                i += 1
            yield ("list", items)
            continue
        para = []
        while i < n and lines[i].strip() and not _is_block_start(lines[i]):
            para.append(lines[i].strip())
            i += 1
        yield ("p", _inline(" ".join(para)))


def parse_table(rows: list[str]) -> tuple[list[str], list[list[str]]]:
    """마크다운 표 → (머리, 본문 행들). 구분선 행은 버린다."""
    cells = [[c.strip() for c in r.strip().strip("|").split("|")] for r in rows]
    표 = [c for c in cells
          if not all(set(x) <= set("-: ") and x for x in c)]
    if not 표:
        return [], []
    머리, 본문 = 표[0], 표[1:]
    본문 = [r + [""] * (len(머리) - len(r)) for r in 본문]
    return [_inline(h) for h in 머리], [[_inline(c) for c in r[:len(머리)]] for r in 본문]


# ── PDF ─────────────────────────────────────────────────────────────────


def _make_pdf():
    """쪽번호를 붙이는 FPDF. fpdf 는 함수 안에서 import 한다 — 폰트 준비
    스크립트나 테스트가 이 모듈을 읽을 때 fpdf2 가 없어도 되게 하기 위해서다."""
    from fpdf import FPDF

    class Report(FPDF):
        def footer(self) -> None:
            # 표지에는 쪽번호를 넣지 않는다.
            if self.page_no() == 1:
                return
            self.set_y(-14)
            self.set_font(FONT, "", SIZE_SMALL)
            self.set_text_color(*MUTED)
            # 표지를 빼고 번호를 매기면 분모({nb} = 전체 쪽수)와 어긋난다
            # ("1 / 6" 인데 본문은 5쪽). 문서 전체 기준으로 세고 표지만 비운다.
            self.cell(0, 8, f"{self.page_no()} / {{nb}}", align="C")
            self.set_text_color(*INK)

    return Report(format="A4")


def _line(pdf, color: tuple[int, int, int] = LINE) -> None:
    """선 색을 바꾼다. **바꾼 쪽이 되돌린다** — fpdf2 는 상태를 물고 간다."""
    pdf.set_draw_color(*color)


def _text(pdf, color: tuple[int, int, int] = INK) -> None:
    pdf.set_text_color(*color)


def _heading(pdf, level: int, text: str) -> None:
    size = {2: SIZE_H2, 3: SIZE_H3}.get(level, SIZE_H4)
    pdf.ln(3 if level > 2 else 5)
    pdf.set_font(FONT, "B", size)
    _text(pdf, INK)
    pdf.multi_cell(0, size * 0.55, text, new_x="LMARGIN", new_y="NEXT", markdown=True)
    if level == 2:
        # 장 제목 아래 밑줄. 강조색을 쓰지 않고 회색으로 긋고 바로 되돌린다.
        y = pdf.get_y() + 1
        _line(pdf, LINE)
        pdf.line(pdf.l_margin, y, pdf.w - pdf.r_margin, y)
        _line(pdf)  # 기본값으로 되돌린다
        pdf.ln(3)
    else:
        pdf.ln(1)


def _paragraph(pdf, text: str, size: float = SIZE_BODY) -> None:
    pdf.set_font(FONT, "", size)
    _text(pdf, INK)
    pdf.multi_cell(0, size * 0.62, text, new_x="LMARGIN", new_y="NEXT", markdown=True)
    pdf.ln(1.5)


def _bullets(pdf, items: list[str]) -> None:
    pdf.set_font(FONT, "", SIZE_BODY)
    _text(pdf, INK)
    for it in items:
        pdf.set_x(pdf.l_margin + 3)
        pdf.multi_cell(pdf.w - pdf.l_margin - pdf.r_margin - 3, SIZE_BODY * 0.62,
                       f"·  {it}", new_x="LMARGIN", new_y="NEXT", markdown=True)
    pdf.ln(1.5)


def _quote(pdf, lines: list[str]) -> None:
    """인용. 왼쪽에 회색 막대를 세워 앱이 쓴 문장과 구분한다.

    화면에서도 인용은 인용부호로 구분된다. 같은 내용이 PDF 에서 본문처럼 보이면
    남의 문장이 앱의 주장으로 읽힌다 (report._generated_only 와 같은 이유).
    """
    본문 = [ln for ln in lines if ln.strip()]
    if not 본문:
        return
    x0 = pdf.l_margin
    y0 = pdf.get_y()
    pdf.set_font(FONT, "", SIZE_SMALL)
    _text(pdf, MUTED)
    for ln in 본문:
        pdf.set_x(x0 + 4)
        pdf.multi_cell(pdf.w - x0 - pdf.r_margin - 4, SIZE_SMALL * 0.62, ln,
                       new_x="LMARGIN", new_y="NEXT", markdown=True)
    y1 = pdf.get_y()
    _line(pdf, MUTED)
    pdf.set_line_width(0.6)
    pdf.line(x0 + 1, y0, x0 + 1, y1)
    pdf.set_line_width(0.2)
    _line(pdf)          # 되돌린다
    _text(pdf, INK)
    pdf.ln(2)


def _display_width(text: str) -> int:
    """글자 폭 어림. **한글·한자는 두 칸으로 센다.**

    len() 으로만 세면 한글 열이 좁게 잡힌다 — "구간확장"(4자)이 "billed_revenue"
    (14자)의 1/3 폭을 받아 두 줄로 접힌다. 실제로 그렇게 나온 것을 보고 고쳤다.
    """
    return sum(2 if ord(ch) > 0x2E80 else 1 for ch in text)


def _col_widths(head: list[str], rows: list[list[str]]) -> list[float]:
    """열 너비를 글자 폭으로 어림한다. 한 열이 표를 다 먹지 않도록 상한을 둔다."""
    폭 = []
    for j, h in enumerate(head):
        후보 = [_display_width(h)] + [_display_width(r[j]) for r in rows]
        폭.append(min(max(max(후보), 8), 60))
    합 = sum(폭) or 1
    return [w / 합 * 100 for w in 폭]


def _table(pdf, rows: list[str]) -> None:
    from fpdf.fonts import FontFace

    head, body = parse_table(rows)
    if not head:
        return
    상태열 = {j for j, h in enumerate(head) if h in STATUS_COLUMNS}

    pdf.set_font(FONT, "", SIZE_TABLE)
    _text(pdf, INK)
    _line(pdf, LINE)          # 표 테두리 색
    머리스타일 = FontFace(emphasis="BOLD", fill_color=HEAD_FILL, color=INK)
    with pdf.table(col_widths=_col_widths(head, body),
                   headings_style=머리스타일,
                   line_height=SIZE_TABLE * 0.62,
                   text_align="LEFT",
                   markdown=True) as table:
        r = table.row()
        for h in head:
            r.cell(h)
        for row in body:
            r = table.row()
            for j, cell in enumerate(row):
                if j in 상태열 and cell.strip():
                    r.cell(cell, style=FontFace(color=status_rgb(cell)))
                else:
                    r.cell(cell)
    _line(pdf)                # 기본 선 색으로 되돌린다
    pdf.ln(3)


def _render_blocks(pdf, md: str) -> None:
    for kind, value in blocks(md):
        if kind == "h":
            level, text = value
            _heading(pdf, level, text)
        elif kind == "p":
            _paragraph(pdf, value)
        elif kind == "list":
            _bullets(pdf, value)
        elif kind == "quote":
            _quote(pdf, value)
        elif kind == "table":
            _table(pdf, value)
        elif kind == "hr":
            y = pdf.get_y() + 1
            _line(pdf, LINE)
            pdf.line(pdf.l_margin, y, pdf.w - pdf.r_margin, y)
            _line(pdf)
            pdf.ln(4)


# ── 표지 ────────────────────────────────────────────────────────────────


def _cover(pdf, 제목: str, meta: dict, 미작성: list[int], 머리말: str) -> None:
    pdf.add_page()
    pdf.ln(40)

    pdf.set_font(FONT, "B", SIZE_TITLE)
    _text(pdf, INK)
    pdf.multi_cell(0, SIZE_TITLE * 0.6, 제목, new_x="LMARGIN", new_y="NEXT")
    pdf.ln(6)

    pdf.set_font(FONT, "", SIZE_BODY)
    for k, v in (meta or {}).items():
        _text(pdf, MUTED)
        pdf.cell(38, 6, str(k))
        _text(pdf, INK)
        pdf.cell(0, 6, str(v), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(8)

    if 미작성:
        _warn_box(
            pdf,
            f"{len(미작성)}개 장이 미작성 상태입니다 — "
            + ", ".join(f"{n}장" for n in 미작성),
            "이 장은 사람이 작성해야 하며, 앱은 채우지 않습니다. "
            "비어 있는 채로 배포하지 마세요.",
        )
        pdf.ln(6)

    안내 = [ln for ln in 머리말.splitlines() if ln.strip().startswith(">")]
    if 안내:
        _quote(pdf, [_inline(ln.lstrip(">")) for ln in 안내])


def _warn_box(pdf, 제목: str, 설명: str) -> None:
    """경고 상자. amber — 화면의 '경고'와 같은 색이다 (CLAUDE.md 7절)."""
    amber = _rgb(common.COLOR_WARN)
    x0, y0 = pdf.l_margin, pdf.get_y()
    폭 = pdf.w - pdf.l_margin - pdf.r_margin

    pdf.set_x(x0 + 5)
    pdf.set_font(FONT, "B", SIZE_BODY)
    _text(pdf, amber)
    pdf.multi_cell(폭 - 6, SIZE_BODY * 0.62, 제목, new_x="LMARGIN", new_y="NEXT")
    pdf.set_x(x0 + 5)
    pdf.set_font(FONT, "", SIZE_SMALL)
    _text(pdf, INK)
    pdf.multi_cell(폭 - 6, SIZE_SMALL * 0.62, 설명, new_x="LMARGIN", new_y="NEXT")
    y1 = pdf.get_y()

    # 왼쪽 막대만 amber 로 긋고 **바로 되돌린다**. 되돌리지 않으면 뒤따르는
    # 표 테두리가 전부 amber 로 나온다 (DESIGN.md 의 실제 사례).
    _line(pdf, amber)
    pdf.set_line_width(1.2)
    pdf.line(x0 + 1, y0, x0 + 1, y1)
    pdf.set_line_width(0.2)
    _line(pdf)
    _text(pdf, INK)


# ── 조립 ────────────────────────────────────────────────────────────────


def build_pdf(md: str, meta: dict | None = None) -> bytes:
    """리포트 마크다운을 PDF 바이트로. 폰트가 없으면 FileNotFoundError.

    meta 는 표지에 찍을 (항목, 값) 이다. 여기서 만들지 않고 받는다 — 화면이
    보여 준 것과 같은 값이어야 하기 때문이다.
    """
    ok, 없음 = fonts_ready()
    if not ok:
        raise FileNotFoundError(
            "PDF 용 한글 폰트가 없습니다: "
            + ", ".join(p.name for p in 없음)
            + f".  {config.FONT_SETUP_CMD} 를 실행하세요."
        )

    머리말, 장들, 개발용 = report_step.split_chapters(md)
    제목 = next((ln.lstrip("#").strip() for ln in 머리말.splitlines()
                if ln.startswith("# ")), "월간 지표 리포트")
    미작성 = [n for n, _제목, _본문 in 장들 if n in report_step.HUMAN_SECTIONS]

    pdf = _make_pdf()
    pdf.set_auto_page_break(auto=True, margin=MARGIN + 5)
    pdf.set_margins(MARGIN, MARGIN, MARGIN)
    pdf.add_font(FONT, "", str(config.FONT_REGULAR))
    pdf.add_font(FONT, "B", str(config.FONT_BOLD))
    pdf.set_line_width(0.2)
    _line(pdf)
    pdf.alias_nb_pages()

    _cover(pdf, 제목, meta or {}, 미작성, 머리말)

    pdf.add_page()
    for n, 장제목, 본문 in 장들:
        _heading(pdf, 2, f"{n}. {장제목}")
        _render_blocks(pdf, 본문)

    if 개발용:
        pdf.add_page()
        _heading(pdf, 2, "개발용 — 문구 자체 검사")
        _paragraph(pdf,
                   "학습용으로 남긴 블록입니다. 운영에서는 "
                   "report.SHOW_SELF_CHECK 를 False 로 두고 로그로만 남깁니다.",
                   SIZE_SMALL)
        _render_blocks(pdf, 개발용)

    out = pdf.output()
    return bytes(out)


def write_pdf(md: str, path: Any, meta: dict | None = None) -> Path:
    """PDF 를 파일로 저장하고 경로를 돌려준다."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(build_pdf(md, meta))
    return p
