"""사람이 쓰는 장(2·5·6)의 원고를 읽어 리포트에 끼워 넣는다.

왜 원고를 앱 밖 파일에 두는가
─────────────────────────────────────────────────────────────────────
리포트를 다시 만들 때마다 `report.md` 를 통째로 덮어쓴다. 사람이 쓴 문장이
그 안에 있으면 재생성 한 번에 사라진다. 원고를 **입력 파일**로 밖에 두면
덮어쓸 것이 애초에 없다 — 유실이 정책이 아니라 구조로 불가능해진다.

이 앱은 지표 정의도 같은 방식으로 다룬다. 판단(정의·원고)은 앱 밖에 있고,
앱은 읽어서 실행만 한다 (CLAUDE.md 3·4절). 원고도 그 층에 놓는다.

왜 run 폴더가 아니라 한 파일인가
─────────────────────────────────────────────────────────────────────
`outputs/run_*/` 안에 두면 재실행마다 새 폴더가 생겨 원고를 다시 써야 한다.
문제가 그대로 남는다. 그래서 `manual/sections.md` 한 곳에 두고, 프론트매터의
`대상기간` 으로 **어느 달 원고인지** 밝힌다. 기간이 어긋나면 지우지 않고
경고한다 — 지난달 문장을 이번 달 리포트에 조용히 싣는 것이 가장 나쁘다.

재현성 (CLAUDE.md 5-5)
─────────────────────────────────────────────────────────────────────
입력이 (데이터 파일, 카탈로그, 원고) 셋으로 늘어날 뿐 충돌하지 않는다.
같은 셋을 넣으면 같은 리포트가 나온다.

다만 **오래됨 경고는 오늘 날짜를 본다.** 그래서 경고는 화면·로그에만 쓰고
리포트 본문에 넣지 않는다. 넣으면 같은 입력이 날마다 다른 문서를 만든다.
검사 시점을 고정하고 싶으면 load_manual(..., today=...) 로 넘긴다.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from pathlib import Path
from typing import Any

import config
from pipeline import report as report_step

# 원고가 이보다 오래되면 알린다. 월간 리포트이므로 두 달이 넘었다는 것은
# 지난달 원고를 그대로 쓰고 있다는 뜻이다.
STALE_DAYS = 60

# 원고에서 장을 여는 줄. "## 2. 배경·목적" 과 "### 1-4. 핵심 시사점" 을 모두 받는다.
# 소절까지 받는 이유: 1-4 핵심 시사점은 **자동 생성 장(1장) 안에 있는 사람 자리**라
# 장 번호만으로는 가리킬 수 없다. 지금 템플릿에는 없지만 문법은 열어 둔다.
# 장 구분은 두 가지 형태만 인정한다.
#   "## 6. 개선 제안"     → 장
#   "### 1-4. 핵심 시사점" → 자리(소절)
# **"### 1. 원본 데이터 재추출"은 장이 아니다.** 사람이 6장 안에서 제안을
# 번호로 나열하면 그 형태가 나오는데, 이걸 장 구분으로 읽으면 6장 본문이
# 거기서 잘려 "비어 있음"이 된다 — 실제로 그렇게 잘렸다(2026-08-22).
_CHAPTER_RE = re.compile(r"^##[ ]+(\d+)\.\s*(.*)$")
_SLOT_RE = re.compile(r"^###[ ]+(\d+-\d+)\.\s*(.*)$")


def _section_match(line: str):
    """장·자리 헤딩이면 (번호, 제목), 아니면 None."""
    return _CHAPTER_RE.match(line) or _SLOT_RE.match(line)

_FRONT_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n?", re.DOTALL)
_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)

# 템플릿에 넣는 힌트. 무엇을 쓰는 자리인지 파일 안에 남겨 둔다 — 빈 제목만 있으면
# 다음 달에 이 자리가 왜 있는지 알 수 없다.
HINTS: dict[str, tuple[str, str]] = {
    # 1-4 는 장이 아니라 **자동 생성 장(1장) 안의 소절**이다. 여기 없으면 리포트에
    # 채울 방법이 없는 자리가 남는다(merge 결과의 '남음' 에 잡힌다).
    "1-4": ("핵심 시사점",
            "1-1~1-3 의 사실 중 이번 달에 무엇이 중요한지, 어디를 먼저 볼지 적습니다.\n"
            "     앱은 값과 변동만 계산하며 중요도를 판정하지 않습니다.\n"
            "     두세 줄로 짧게 적습니다 — 요약의 요약입니다."),
    "2": ("배경·목적",
          "이 리포트를 왜 만드는가, 누가 읽는가, 어떤 결정에 쓰이는가를 적습니다.\n"
          "     질문 정의는 위키 01_questions/ 에 있습니다. 여기서 새로 만들지 않습니다."),
    "5": ("원인 분석",
          "아래 「참고 — 위키에서 찾은 관련 분석」을 근거로 원인을 판정합니다.\n"
          "     앱은 값과 변동만 계산하며 인과를 판정하지 않습니다.\n"
          "     인용된 인사이트가 이번 달 변동을 설명하는지 직접 판단해 적습니다."),
    "6": ("개선 제안",
          "우선순위와 그 근거를 적습니다. 실행 가능성·비용을 함께 적습니다.\n"
          "     임팩트·난이도 평가는 업무 지식이 필요해 자동화하지 않았습니다."),
}


# ── 파일 ────────────────────────────────────────────────────────────────


def manual_path() -> Path:
    return config.MANUAL_PATH


def template(period: str | None = None, today: date | None = None) -> str:
    """빈 원고 파일 내용. 힌트는 HTML 주석으로 넣는다.

    주석으로 넣는 이유: 지우지 않고 그대로 둬도 리포트에 글자로 나오지 않는다
    (마크다운은 감추고, report_pdf 의 블록 파서도 `<!--` 줄을 건너뛴다).
    힌트를 본문 글자로 넣으면 지우는 것을 잊었을 때 그대로 배포된다.
    """
    오늘 = (today or date.today()).isoformat()
    줄 = [
        "---",
        f"작성일: {오늘}",
        f"대상기간: {period or 'YYYY-MM'}",
        "작성자: (이름)",
        "---",
        "",
        "<!-- 사람이 쓰는 장의 원고입니다. 이 파일은 입력이고, 리포트는 산출물입니다.",
        "     리포트를 다시 만들어도 이 파일은 덮어써지지 않습니다.",
        "     내용을 비워 두면 리포트에 '작성 필요' 자리표시자가 그대로 남습니다. -->",
        "",
    ]
    for 번호, (제목, 힌트) in HINTS.items():
        # 소절(1-4)은 리포트에서도 ### 이다. 원고에서도 같은 깊이로 적어 두면
        # 어느 자리에 들어가는 글인지 파일만 봐도 알 수 있다.
        깊이 = "###" if "-" in 번호 else "##"
        줄 += [
            f"{깊이} {번호}. {제목}",
            "",
            f"<!-- {힌트} -->",
            "",
        ]
    return "\n".join(줄)


def ensure_template(period: str | None = None,
                    today: date | None = None) -> tuple[Path, bool]:
    """원고 파일이 없으면 템플릿을 만든다. (경로, 이번에 만들었는가).

    **있는 파일은 절대 건드리지 않는다.** 사람이 쓴 글을 템플릿으로 덮는 것은
    이 모듈이 막으려는 바로 그 사고다.
    """
    path = manual_path()
    if path.exists():
        return path, False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(template(period, today), encoding="utf-8")
    return path, True


# ── 파싱 ────────────────────────────────────────────────────────────────


def _parse_frontmatter(text: str) -> tuple[dict, str]:
    """프론트매터와 본문을 나눈다. 없으면 빈 dict — 막지 않는다.

    catalog/export_catalog.py 의 같은 이름 함수는 프론트매터가 없으면 예외를
    낸다. 거기서는 정의서가 규격을 지켜야 하지만, 원고는 사람이 급히 쓰는
    파일이라 메타가 없다고 내용을 버릴 이유가 없다. 관용도가 다르므로 따로 둔다.
    """
    m = _FRONT_RE.match(text)
    if not m:
        return {}, text
    meta: dict[str, Any] = {}
    for line in m.group(1).splitlines():
        if ":" not in line or line.strip().startswith("#"):
            continue
        k, _, v = line.partition(":")
        meta[k.strip()] = v.strip()
    return meta, text[m.end():]


def _is_empty(content: str) -> bool:
    """힌트 주석만 남아 있으면 비어 있는 것으로 본다."""
    return not _COMMENT_RE.sub("", content).strip()


def _strip_comments(content: str) -> str:
    """원고에서 주석을 뗀다. **리포트에 실리는 것은 본문뿐이다.**

    힌트와 메모는 쓰는 사람을 위한 것이지 읽는 사람을 위한 것이 아니다.
    마크다운 뷰어는 주석을 감추지만 PDF 블록 파서는 여러 줄 주석의 둘째 줄부터를
    본문으로 읽는다 — 남겨 두면 리포트에는 안 보이는데 PDF 에만 나온다.
    """
    out = _COMMENT_RE.sub("", content)
    return re.sub(r"\n{3,}", "\n\n", out).strip()


def _as_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip())
    except (TypeError, ValueError):
        return None


def parse_manual(text: str) -> tuple[dict, dict[str, str]]:
    """원고 텍스트 → (메타, {장번호: 내용}). 비어 있는 장도 담는다."""
    meta, body = _parse_frontmatter(text)
    장: dict[str, str] = {}
    현재: str | None = None
    buf: list[str] = []
    for line in body.splitlines():
        m = _section_match(line.strip())
        if m:
            if 현재 is not None:
                장[현재] = "\n".join(buf).strip()
            현재, buf = m.group(1), []
            continue
        if 현재 is not None:
            buf.append(line)
    if 현재 is not None:
        장[현재] = "\n".join(buf).strip()
    return meta, 장


def save_manual(text: str, period: str | None = None, *,
                today: date | None = None) -> dict:
    """편집한 원고를 저장한다. 프론트매터의 작성일·대상기간을 **지금 값으로 갱신**한다.

    왜 갱신하는가 — 내용을 고치면서 머리말의 날짜까지 같이 고치는 일은 거의
    없다. 그대로 두면 방금 쓴 글에 "82일 전" 경고가 붙고, 경고가 틀리기 시작하면
    아무도 경고를 보지 않는다. 고친 시점이 곧 작성일이다.

    작성자와 그 밖의 항목은 사람이 적은 그대로 둔다.
    """
    meta, body = _parse_frontmatter(text)
    meta["작성일"] = (today or date.today()).isoformat()
    if period:
        meta["대상기간"] = str(period)
    meta.setdefault("작성자", "(이름)")

    앞 = ["작성일", "대상기간", "작성자"]
    줄 = ["---"]
    줄 += [f"{k}: {meta[k]}" for k in 앞 if k in meta]
    줄 += [f"{k}: {v}" for k, v in meta.items() if k not in 앞]
    줄 += ["---", ""]

    path = manual_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(줄) + body.lstrip("\n"), encoding="utf-8")
    return {"경로": path, "메타": meta}


def read_manual_text() -> str:
    """원고 파일 원문. 편집기에 그대로 띄우기 위한 것이다."""
    path = manual_path()
    return path.read_text(encoding="utf-8") if path.exists() else ""


# ── 함수 1. 읽기 ────────────────────────────────────────────────────────


def load_manual(period: str | None = None, *, today: date | None = None) -> dict:
    """원고를 읽어 장번호 → 내용으로 돌려준다.

    돌려주는 dict
        장       {"2": "...", "5": "..."} — **내용이 있는 장만**
        빈장     제목은 있으나 비어 있는 장 번호 목록
        메타     프론트매터 (작성일·대상기간·작성자)
        경고     화면에 띄울 경고 문자열 목록
        경로     원고 파일 경로
        생성됨   이번 호출에서 템플릿을 만들었는가

    경고는 **화면용이다.** 리포트 본문에 넣지 않는다 — 오래됨 판정이 오늘
    날짜를 보므로, 넣으면 같은 입력이 날마다 다른 문서를 만든다.
    """
    path, 생성됨 = ensure_template(period, today)
    경고: list[str] = []

    if 생성됨:
        경고.append(
            f"원고 파일이 없어 템플릿을 만들었습니다 — {path}. "
            "2·5·6장을 채우면 다음 리포트 생성부터 반영됩니다."
        )
        return {"장": {}, "빈장": list(HINTS), "메타": {}, "경고": 경고,
                "경로": path, "생성됨": True}

    meta, 전체 = parse_manual(path.read_text(encoding="utf-8"))
    장 = {k: v for k, v in 전체.items() if not _is_empty(v)}
    빈장 = [k for k, v in 전체.items() if _is_empty(v)]

    # 기간 대조 — 지난달 원고를 이번 달 리포트에 조용히 싣지 않는다.
    쓰인기간 = str(meta.get("대상기간") or "").strip()
    if period and 쓰인기간 and 쓰인기간 != str(period):
        경고.append(
            f"이전 기간({쓰인기간}) 내용입니다. 이번 리포트는 {period} 입니다 — "
            f"{path.name} 의 대상기간과 내용을 확인하세요."
        )
    elif period and not 쓰인기간:
        경고.append(
            f"{path.name} 에 대상기간이 없어 어느 달 원고인지 확인할 수 없습니다."
        )

    # 오래됨 — 값이 아니라 원고의 신선도에 대한 경고다.
    작성일 = _as_date(meta.get("작성일"))
    기준 = today or date.today()
    if 작성일 is None and meta:
        경고.append(f"{path.name} 의 작성일을 읽지 못했습니다 (형식 YYYY-MM-DD).")
    elif 작성일 is not None:
        지난날 = (기준 - 작성일).days
        if 지난날 >= STALE_DAYS:
            경고.append(
                f"원고가 {지난날}일 전({작성일}) 것입니다. "
                f"{STALE_DAYS}일이 지났으니 이번 달 내용이 맞는지 확인하세요."
            )

    if not 장:
        경고.append(f"{path.name} 에 채워진 장이 없습니다. 자리표시자가 그대로 남습니다.")

    return {"장": 장, "빈장": 빈장, "메타": meta, "경고": 경고,
            "경로": path, "생성됨": False}


# ── 함수 2. 끼워 넣기 ───────────────────────────────────────────────────


def merge_into_report(report_md: str, manual: dict) -> dict:
    """리포트의 자리표시자를 원고로 바꾼다.

    돌려주는 dict
        마크다운  치환이 끝난 리포트
        치환됨    원고로 채운 장 번호 목록
        남음      자리표시자가 그대로 남은 장 번호 목록

    **왜 str 이 아니라 dict 인가** — 무엇이 채워지고 무엇이 남았는지를 화면과
    8단계 게이트가 알아야 한다. 문자열만 돌려주고 부르는 쪽이 다시 세면 판정이
    두 곳에 생기고, 두 곳은 반드시 어긋난다.

    **장 전체가 아니라 자리표시자 블록만 바꾼다.** 5장은 사람 본문과 앱이 만드는
    「참고 — 위키에서 찾은 관련 분석」 소절이 한 장에 섞여 있다. 장을 통째로
    바꾸면 그 인용이 사라지고, 통째로 두면 원고가 들어갈 자리가 없다.

    manual 은 load_manual() 의 결과이거나 {장번호: 내용} 자체를 받는다.
    """
    장 = manual.get("장") if isinstance(manual.get("장"), dict) else manual
    장 = {str(k): v for k, v in (장 or {}).items()
          if v and _strip_comments(str(v))}

    치환됨: list[str] = []
    남음: list[str] = []
    out: list[str] = []

    현재장: str | None = None
    현재소절: str | None = None
    lines = report_md.splitlines()
    i, n = 0, len(lines)

    while i < n:
        line = lines[i]
        s = line.strip()

        m = _section_match(s)
        if m:
            번호 = m.group(1)
            if s.startswith("### "):
                현재소절 = 번호
            else:
                현재장, 현재소절 = 번호, None
            out.append(line)
            i += 1
            continue

        # 자리표시자 블록 — "> 이 장은 사람이 작성합니다." 로 시작하는 인용 덩어리
        if s.startswith(">") and report_step.PLACEHOLDER_MARK in s:
            블록끝 = i
            while 블록끝 < n and lines[블록끝].strip().startswith(">"):
                블록끝 += 1
            자리 = 현재소절 or 현재장
            내용 = _strip_comments(str(장.get(자리) or "")) if 자리 else ""
            if 내용:
                out.append(내용)
                치환됨.append(자리)
            else:
                out.extend(lines[i:블록끝])
                if 자리:
                    남음.append(자리)
            i = 블록끝
            continue

        out.append(line)
        i += 1

    return {"마크다운": "\n".join(out), "치환됨": 치환됨, "남음": 남음}
