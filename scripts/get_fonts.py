"""PDF용 한글 폰트 준비 (수동 실행, 한 번만).

    python scripts/get_fonts.py

Google Fonts 의 Noto Sans KR **가변 폰트**를 받아 `fonts/` 에 정적(static)
Regular·Bold TTF 두 개를 만든다. fpdf2 는 가변 폰트의 축(wght)을 해석하지 못해
굵기가 엉뚱하게 나오거나 등록 자체가 실패할 수 있으므로, 반드시 정적으로
인스턴싱한 것을 쓴다 (DESIGN.md).

왜 "받아서 그대로 두기" 가 아닌가
─────────────────────────────────────────────────────────────────────
Google Fonts 가 지금 배포하는 Noto Sans KR 은 `NotoSansKR[wght].ttf` 하나뿐인
**가변 폰트**다. 정적 Regular/Bold 파일은 배포되지 않는다. 그래서 받아서 직접
만든다. Google Fonts 웹 API(css2)의 레거시 경로로 받으면 TTF 가 아닌 형식이
돌아온다 — 확인함(2026-08-21, Content-Type text/html · sfnt 헤더 아님).

폰트는 왜 저장소에 두는가
─────────────────────────────────────────────────────────────────────
PDF 는 배포 환경에서도 만들어져야 한다. 시스템 폰트(맑은 고딕)는 재배포가
불가능하고, 실행할 때마다 인터넷에서 받는 것은 무인 실행에서 실패한다.
Noto Sans KR 은 OFL 라이선스라 함께 두고 배포할 수 있다.

서브셋
─────────────────────────────────────────────────────────────────────
기본으로 서브셋한다(10.4MB → 약 2~3MB). 리포트 문장은 위키에서 오므로 **현대
한글 11,172자 전체**를 남긴다. "실제로 쓰인 글자만" 으로 줄이면 다음 달 새
지표명에 없는 글자가 들어와 네모로 나온다. `--no-subset` 으로 끌 수 있다.

fontTools 는 **이 스크립트에서만** 쓴다. 앱 런타임 의존성이 아니다.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
FONTS_DIR = APP_DIR / "fonts"

# 가변 폰트 원본. ofl = Open Font License 폴더.
SOURCE_URL = (
    "https://raw.githubusercontent.com/google/fonts/main/"
    "ofl/notosanskr/NotoSansKR%5Bwght%5D.ttf"
)
SOURCE_PAGE = "https://fonts.google.com/noto/specimen/Noto+Sans+KR"

# 만들 파일. (파일명, wght 축 값)
TARGETS = (("NotoSansKR-Regular.ttf", 400), ("NotoSansKR-Bold.ttf", 700))

# 서브셋에 남길 유니코드 구간. 넉넉히 잡는다 — 한 글자라도 빠지면 네모로 나오고,
# 그 사실은 PDF 를 열어 봐야 알 수 있다.
UNICODE_RANGES = ",".join([
    "U+0020-007E",    # 기본 라틴 (숫자·영문·기호)
    "U+00A0-00FF",    # 라틴-1 보충 (± × ÷ °)
    "U+2000-206F",    # 일반 구두점 (— … · ‘ ’ “ ”)
    "U+20A9",         # 원화 기호 ₩
    "U+2190-21FF",    # 화살표 (→ ←)
    "U+2200-22FF",    # 수학 기호 (≥ ≤ ≠)
    "U+2460-24FF",    # 원문자 (① ② ③) — 위키 인용문에 실제로 쓰인다. 확인함
    "U+25A0-25FF",    # 도형 (■ ● ▲)
    "U+2600-26FF",    # 기타 기호 (⚠ ★)
    "U+2700-27BF",    # 장식 기호 (✓ ✗)
    "U+3000-303F",    # CJK 구두점 (、 。 「 」)
    "U+3130-318F",    # 호환 자모 (ㄱ ㅏ)
    "U+AC00-D7A3",    # **현대 한글 음절 11,172자 전체**
    "U+FF00-FFEF",    # 전각 형태
])


def _fail(message: str) -> int:
    """실패를 알리고 수동 방법을 안내한다. 조용히 넘어가지 않는다."""
    print(f"\n[실패] {message}")
    print(manual_instructions())
    return 1


def manual_instructions() -> str:
    reg, bold = TARGETS[0][0], TARGETS[1][0]
    return f"""
── 손으로 준비하는 방법 ────────────────────────────────────────────────
1. {SOURCE_PAGE} 에서 "Get font" → "Download all" 을 눌러 zip 을 받습니다.
2. zip 안 `static/` 폴더에 굵기별 파일이 들어 있습니다. 그중 아래 둘만 꺼냅니다.
       NotoSansKR-Regular.ttf
       NotoSansKR-Bold.ttf
   `static/` 이 없고 `NotoSansKR[wght].ttf` 하나만 있다면 그것은 가변 폰트입니다.
   fpdf2 에서 굵기가 어긋날 수 있으니, 그 파일을 받아 두고 아래를 실행합니다.
       pip install fonttools
       python scripts/get_fonts.py --from-file <받은 NotoSansKR[wght].ttf 경로>
3. 꺼낸 두 파일을 이 경로에 **이 이름 그대로** 둡니다.
       {FONTS_DIR / reg}
       {FONTS_DIR / bold}
4. 잘 들어갔는지 확인합니다.
       python scripts/get_fonts.py --check

라이선스: SIL Open Font License 1.1 — 함께 배포할 수 있습니다.
zip 안의 OFL.txt 도 fonts/ 에 같이 두면 출처가 남습니다.
"""


def download(url: str) -> bytes | None:
    import requests

    print(f"내려받는 중 … {url}")
    try:
        r = requests.get(url, timeout=180)
        r.raise_for_status()
    except Exception as e:  # 네트워크·인증서·프록시 무엇이든
        print(f"  내려받지 못했습니다 — {type(e).__name__}: {e}")
        return None
    data = r.content
    if data[:4] not in (b"\x00\x01\x00\x00", b"true", b"OTTO", b"ttcf"):
        print(f"  받은 파일이 폰트가 아닙니다 (앞 4바이트 {data[:4]!r}).")
        return None
    print(f"  {len(data):,} bytes 받았습니다.")
    return data


def is_variable(path: Path) -> bool:
    """가변 폰트인가 — fvar 테이블이 있으면 가변이다."""
    from fontTools.ttLib import TTFont

    with TTFont(str(path), lazy=True) as f:
        return "fvar" in f


def instance_static(source: Path, out: Path, weight: int, subset: bool) -> None:
    """가변 폰트에서 굵기 하나를 뽑아 정적 TTF 로 저장한다."""
    from fontTools import subset as ft_subset
    from fontTools.ttLib import TTFont
    from fontTools.varLib import instancer

    font = TTFont(str(source))
    if "fvar" in font:
        # wght 축을 값 하나로 고정한다. 축이 사라지므로 결과는 정적 폰트다.
        # updateFontNames=True 를 빼면 이름 테이블이 원본 그대로 남아, 400 으로
        # 뽑은 폰트가 "NotoSansKRThin"(가변 폰트의 기본 인스턴스 이름)으로
        # 보고된다 — fpdf2 경고 메시지에서 확인함. PDF 안 폰트 이름이 거짓이 된다.
        font = instancer.instantiateVariableFont(
            font, {"wght": weight}, updateFontNames=True)
    else:
        print(f"  원본에 fvar 가 없습니다 — 이미 정적 폰트로 보고 그대로 씁니다.")

    if subset:
        opts = ft_subset.Options()
        opts.name_IDs = ["*"]          # 이름 테이블을 남긴다 — fpdf2 가 폰트명을 읽는다
        opts.name_legacy = True
        opts.notdef_outline = True     # 없는 글자를 빈칸이 아니라 네모로 보이게 둔다
        opts.layout_features = ["*"]
        subsetter = ft_subset.Subsetter(options=opts)
        subsetter.populate(unicodes=ft_subset.parse_unicodes(UNICODE_RANGES))
        subsetter.subset(font)

    out.parent.mkdir(parents=True, exist_ok=True)
    font.save(str(out))
    font.close()


def report(paths: list[Path]) -> None:
    print("\n── 준비된 폰트 ────────────────────────────")
    for p in paths:
        if not p.exists():
            print(f"  ✗ {p} — 없음")
            continue
        상태 = "가변(문제 있음)" if is_variable(p) else "정적 OK"
        print(f"  {p}")
        print(f"      {p.stat().st_size:,} bytes ({p.stat().st_size / 1_048_576:.1f} MB) · {상태}")


def check_only() -> int:
    paths = [FONTS_DIR / name for name, _w in TARGETS]
    missing = [p for p in paths if not p.exists()]
    report(paths)
    if missing:
        return _fail(f"{len(missing)}개 파일이 없습니다.")
    variable = [p for p in paths if is_variable(p)]
    if variable:
        return _fail(f"가변 폰트가 섞여 있습니다: {', '.join(p.name for p in variable)}")
    print("\n두 파일 모두 정적 TTF 입니다. PDF 생성에 쓸 수 있습니다.")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="PDF용 Noto Sans KR 정적 TTF 준비")
    ap.add_argument("--check", action="store_true", help="받지 않고 상태만 확인한다")
    ap.add_argument("--from-file", type=Path, default=None,
                    help="이미 받아 둔 가변 폰트 파일에서 만든다 (내려받기 생략)")
    ap.add_argument("--no-subset", action="store_true",
                    help="서브셋하지 않고 전체 글자를 남긴다 (파일이 커진다)")
    ap.add_argument("--force", action="store_true", help="이미 있어도 다시 만든다")
    args = ap.parse_args()

    if args.check:
        return check_only()

    paths = [FONTS_DIR / name for name, _w in TARGETS]
    있음 = [p for p in paths if p.exists()]
    if 있음 and not args.force:
        print(f"이미 {len(있음)}개가 있습니다. 다시 만들려면 --force 를 붙이세요.")
        return check_only()

    try:
        import fontTools  # noqa: F401
    except ImportError:
        return _fail("fontTools 가 없습니다.  pip install fonttools  후 다시 실행하세요.")

    # 1. 원본 확보
    FONTS_DIR.mkdir(parents=True, exist_ok=True)
    if args.from_file:
        if not args.from_file.exists():
            return _fail(f"파일을 찾지 못했습니다: {args.from_file}")
        source = args.from_file
        print(f"원본: {source} ({source.stat().st_size:,} bytes)")
    else:
        data = download(SOURCE_URL)
        if data is None:
            return _fail("가변 폰트를 내려받지 못했습니다.")
        source = FONTS_DIR / "_NotoSansKR-variable.ttf"
        source.write_bytes(data)

    # 2. 굵기별 정적 인스턴싱
    subset = not args.no_subset
    print(f"\n정적 폰트로 만드는 중 (서브셋 {'함' if subset else '안 함'}) …")
    for name, weight in TARGETS:
        out = FONTS_DIR / name
        print(f"  wght={weight} → {name}")
        try:
            instance_static(source, out, weight, subset)
        except Exception as e:
            return _fail(f"{name} 을 만들지 못했습니다 — {type(e).__name__}: {e}")

    # 3. 원본은 남기지 않는다 — 가변 폰트가 fonts/ 에 있으면 실수로 등록될 수 있다.
    if not args.from_file and source.exists():
        source.unlink()
        print(f"  원본 가변 폰트는 지웠습니다 ({source.name}) — 실수로 등록되지 않도록.")

    report(paths)
    print("\n다음: python scripts/font_test.py  로 한글이 나오는지 확인하세요.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
