"""준비된 한글 폰트가 PDF 에서 실제로 그려지는지 확인한다 (수동 실행).

    python scripts/font_test.py

`fonts/_font_test.pdf` 한 장을 만든다. 파일 이름 앞의 `_` 는 산출물이 아니라
점검용이라는 표시다.

왜 "만들어졌다" 로 끝내지 않는가
─────────────────────────────────────────────────────────────────────
fpdf2 는 글자에 해당하는 글리프가 폰트에 없어도 **오류 없이** PDF 를 만든다.
빠진 자리는 네모(□)나 빈칸으로 나오고, 그 사실은 파일을 열어 봐야 안다.
그래서 이 스크립트는 두 가지를 함께 한다.

  1. **글리프 대조** — 쓰려는 글자마다 폰트 cmap 에 매핑이 있는지, 그 글리프가
     빈 껍데기가 아닌지 확인한다. 눈으로 보기 전에 기계로 거르는 단계다.
  2. **PDF 생성** — 실제로 한 장을 그린다. 사람이 열어 확인할 수 있게 남긴다.

DESIGN.md: PDF 에 차트 이미지를 넣지 않는다(kaleido 불안정). 이 점검도
텍스트·표만 쓴다.
"""

from __future__ import annotations

import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
FONTS_DIR = APP_DIR / "fonts"
OUT_PDF = FONTS_DIR / "_font_test.pdf"

REGULAR = FONTS_DIR / "NotoSansKR-Regular.ttf"
BOLD = FONTS_DIR / "NotoSansKR-Bold.ttf"

# 점검 문장. 요구된 "한글 테스트" 에 더해, 이 앱이 실제로 PDF 에 찍을 글자를
# 함께 넣는다 — 지표명·단위·기호가 빠지면 리포트에서 네모가 된다.
SAMPLES = [
    ("한글 테스트", "요청된 확인 문자열"),
    ("월간 지표 리포트 — 2025-01", "리포트 제목"),
    ("청구 매출은 29,274,472원이다.", "금액·조사"),
    ("저사용 고객 비율 163.3% · 표본 561건", "비율·가운뎃점"),
    ("평균 데이터 사용량 35.7 GB (전월 대비 +4.84%)", "혼합 표기"),
    ("유효구간 밖 · 구간확장 · 표본부족 · 계산오류", "상태 문자열 4종"),
    ("① ② ③ ± ≥ ≤ → ← ₩ ㆍ 「 」", "기호"),
    ("ABCDEFGHIJKLM abcdefghijklm 0123456789", "라틴·숫자"),
]


def check_glyphs() -> tuple[int, list[str]]:
    """쓰려는 글자가 폰트에 실제로 있는지 대조한다. (검사한 글자 수, 없는 글자)"""
    from fontTools.ttLib import TTFont

    쓸글자 = sorted({ch for text, _설명 in SAMPLES for ch in text if ch.strip()})
    없음: list[str] = []
    with TTFont(str(REGULAR), lazy=True) as f:
        cmap = f.getBestCmap()
        glyf = f["glyf"]
        for ch in 쓸글자:
            name = cmap.get(ord(ch))
            if name is None:
                없음.append(f"{ch} (U+{ord(ch):04X}) — cmap 에 없음")
                continue
            # 공백처럼 원래 비어 있는 글리프는 제외한다.
            if glyf[name].numberOfContours == 0 and not ch.isspace():
                없음.append(f"{ch} (U+{ord(ch):04X}) — 글리프가 비어 있음")
    return len(쓸글자), 없음


def build_pdf() -> None:
    from fpdf import FPDF

    pdf = FPDF(format="A4")
    # uni=True 인자는 fpdf2 에서 없어졌다. TTF 를 주면 유니코드로 동작한다.
    pdf.add_font("NotoSansKR", "", str(REGULAR))
    pdf.add_font("NotoSansKR", "B", str(BOLD))
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.add_page()

    pdf.set_font("NotoSansKR", "B", 18)
    pdf.cell(0, 12, "한글 폰트 점검", new_x="LMARGIN", new_y="NEXT")

    pdf.set_font("NotoSansKR", "", 9)
    pdf.set_text_color(100, 116, 139)  # slate — 판정이 아니라 부가 정보
    pdf.cell(0, 6, f"Regular {REGULAR.name} · Bold {BOLD.name}",
             new_x="LMARGIN", new_y="NEXT")
    pdf.set_text_color(0, 0, 0)
    pdf.ln(4)

    for text, 설명 in SAMPLES:
        pdf.set_font("NotoSansKR", "", 8)
        pdf.set_text_color(100, 116, 139)
        pdf.cell(0, 5, 설명, new_x="LMARGIN", new_y="NEXT")
        pdf.set_text_color(0, 0, 0)
        pdf.set_font("NotoSansKR", "", 13)
        pdf.cell(0, 8, text, new_x="LMARGIN", new_y="NEXT")
        pdf.ln(2)

    pdf.ln(3)
    pdf.set_font("NotoSansKR", "B", 13)
    pdf.cell(0, 8, "굵게(Bold) — 한글 테스트 · 청구 매출 29,274,472원",
             new_x="LMARGIN", new_y="NEXT")

    pdf.ln(4)
    pdf.set_font("NotoSansKR", "", 9)
    pdf.multi_cell(
        0, 5,
        "위 줄들이 네모(□)나 빈칸으로 보이면 폰트가 제대로 등록되지 않은 것입니다. "
        "그때는 python scripts/get_fonts.py --check 로 파일부터 확인하세요.",
    )
    pdf.output(str(OUT_PDF))


def main() -> int:
    없는파일 = [p for p in (REGULAR, BOLD) if not p.exists()]
    if 없는파일:
        print("[중단] 폰트 파일이 없습니다: "
              + ", ".join(p.name for p in 없는파일))
        print("       python scripts/get_fonts.py 를 먼저 실행하세요.")
        return 1

    글자수, 없음 = check_glyphs()
    print(f"글리프 대조 — 점검 문장에 쓰인 {글자수}자 확인")
    if 없음:
        print(f"  [문제] {len(없음)}자가 폰트에 없습니다. PDF 에서 네모로 나옵니다.")
        for line in 없음:
            print(f"    - {line}")
    else:
        print("  모두 폰트 안에 있습니다.")

    build_pdf()
    size = OUT_PDF.stat().st_size
    print(f"\nPDF 생성 — {OUT_PDF}")
    print(f"  {size:,} bytes")
    print("\n파일을 열어 한글이 네모(□)로 보이지 않는지 눈으로도 확인하세요.")
    return 1 if 없음 else 0


if __name__ == "__main__":
    sys.exit(main())
