"""위키 → 카탈로그 JSON 스냅샷 (파이프라인 0단계, 수동 실행).

    python catalog/export_catalog.py

위키(`06_metrics`, `02_data`, `04_insights`)를 읽어 catalog/*.json 세 개를
만든다. 앱은 위키를 직접 읽지 않고 이 JSON만 소비한다 (CLAUDE.md 3절).

  metrics_catalog.json    지표 명세 — 무엇을 어떻게 재는가
  schema_catalog.json     테이블 스키마 — 업로드 파일을 판정하는 기준
  insights_catalog.json   인사이트 — 무엇을 알아냈는가 (참조용, 계산에 쓰지 않는다)

이 스크립트가 지키는 원칙
─────────────────────────────────────────────────────────────────────
- 지표 정의를 코드에 쓰지 않는다. 여기 있는 건 "옮기는 규칙"뿐이다.
- 노트명↔테이블명 매핑을 하드코딩하지 않는다. bq_table 우선, 없으면
  접두사를 떼고 유도하되 `테이블명_추정: true`로 표시한다.
- 편집 표시(취소선·화살표·"실물명")를 해석하지 않는다. 건너뛰고 경고만
  낸다. 경고가 나오면 파서가 아니라 위키 노트를 고친다.
- 인사이트 본문을 통째로 담지 않는다. 결론에 해당하는 한 절만 가져온다.
  근거·표·추정 서술까지 옮기면 카탈로그가 위키 사본이 되고, 어느 쪽이 원본인지
  흐려진다.
"""

from __future__ import annotations

import json
import re
import sys
from datetime import date, datetime
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config  # noqa: E402


# ── 무엇을 담고 무엇을 버리는가 ──────────────────────────────────────────

# 본문에서 살릴 절. 제목이 조금 달라도 이 문구가 들어 있으면 잡는다.
BODY_SECTION_KEYWORD = "답할 수 없"

# 담지 않는 절 (사람이 위키에서 읽을 내용). 살릴 절만 골라 담으므로 자동으로
# 빠지지만, 의도를 남겨 둔다.
BODY_SECTIONS_EXCLUDED = ("정의 근거", "검토한 대안 정의")

# 컬럼 표가 있는 절. "## 컬럼", "## 컬럼 정의 표" 둘 다 잡는다.
COLUMN_SECTION_PREFIX = "컬럼"
LINK_SECTION_KEYWORD = "연결"

# 인사이트에서 담을 절. 앞에 있는 것을 먼저 찾고, 없으면 다음으로 내려간다.
# "시사점"이 결론이고 "해석"은 그 앞 단계다. 시사점이 없는 노트는 해석까지가
# 그 노트의 결론이므로 그것을 담는다. 둘 다 없으면 담지 않고 경고한다.
INSIGHT_SECTION_PRIORITY = ("시사점", "해석")

# 지표 정의서 본문에서 인사이트를 가리키는 위키 링크. 별칭([[i-001|이름]])과
# 절 링크([[i-001#해석]])도 같은 노트를 가리키므로 id 만 뽑는다.
INSIGHT_LINK_RE = re.compile(r"\[\[\s*(i-[^\]|#]+)")

# 컬럼 표 헤더 이름이 노트마다 다르다 (설명 / 의미).
HEADER_ALIASES = {
    "컬럼명": "컬럼명",
    "컬럼": "컬럼명",
    "타입": "타입",
    "설명": "설명",
    "의미": "설명",
}

# 셀에 섞이면 파싱하지 않는 편집 표시.
DIRTY_MARKERS = ("→", "->", "⇒", "실물명")
STRIKE_RE = re.compile(r"~~.+?~~", re.DOTALL)
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")


# ── 공통 유틸 ───────────────────────────────────────────────────────────


def split_frontmatter(text: str) -> tuple[dict, str]:
    """프론트매터와 본문을 나눈다. 없거나 깨졌으면 ValueError."""
    if not text.startswith("---"):
        raise ValueError("프론트매터 없음 (--- 로 시작하지 않음)")
    parts = text.split("---", 2)
    if len(parts) < 3:
        raise ValueError("프론트매터 닫는 --- 없음")
    meta = yaml.safe_load(parts[1])
    if not isinstance(meta, dict):
        raise ValueError("프론트매터가 딕셔너리가 아님")
    return meta, parts[2]


def iter_sections(body: str):
    """본문을 (레벨, 제목, 내용) 절 단위로 끊어 낸다."""
    lines = body.splitlines()
    level = title = None
    buf: list[str] = []
    for line in lines:
        m = HEADING_RE.match(line)
        if m:
            if title is not None:
                yield level, title, "\n".join(buf).strip()
            level, title, buf = len(m.group(1)), m.group(2).strip(), []
        elif title is not None:
            buf.append(line)
    if title is not None:
        yield level, title, "\n".join(buf).strip()


def find_section(body: str, predicate) -> tuple[str, str] | None:
    """조건에 맞는 첫 절의 (제목, 내용)."""
    for _level, title, content in iter_sections(body):
        if predicate(title):
            return title, content
    return None


def first_h1(body: str) -> str | None:
    """본문 첫 H1. 없으면 None — 파일명으로 물러설지는 부르는 쪽이 정한다."""
    for level, title, _content in iter_sections(body):
        if level == 1:
            return title
    return None


def find_insight_links(body: str) -> tuple[list[str], int]:
    """본문의 인사이트 링크 (고유 id 목록, 등장 횟수).

    같은 인사이트를 여러 문단에서 참조하는 일이 흔해서 id 는 **중복을 없애고**
    순서를 지켜 담는다. 다만 몇 번 나왔는지도 함께 돌려준다 — 등장 횟수를
    버리면 "본문에서 4번 인용한 인사이트"와 "각주에 한 번 붙인 인사이트"가
    카탈로그에서 똑같아 보인다.
    """
    hits = [m.group(1).strip() for m in INSIGHT_LINK_RE.finditer(body)]
    고유: list[str] = []
    for h in hits:
        if h not in 고유:
            고유.append(h)
    return 고유, len(hits)


def clean_cell(cell: str) -> str:
    """백틱과 공백만 정제한다. 그 밖의 표시는 해석하지 않는다."""
    return cell.replace("`", "").strip()


def resolve_table_name(meta: dict, path: Path) -> tuple[str, str, bool]:
    """(노트명, 테이블명, 추정여부).

    bq_table 이 있으면 그대로 쓰고(추정 아님), 없으면 노트명에서 앞쪽
    'data_' 접두사와 '.csv' 확장자를 떼어 유도한다(추정).
    """
    note_name = str(meta.get("data") or path.stem).strip()
    bq_table = meta.get("bq_table")
    if bq_table:
        return note_name, str(bq_table).strip(), False
    derived = note_name
    if derived.endswith(".csv"):
        derived = derived[: -len(".csv")]
    if derived.startswith("data_"):
        derived = derived[len("data_") :]
    return note_name, derived, True


# ── 컬럼 표 파싱 ────────────────────────────────────────────────────────


def parse_column_table(section: str, note: str, warnings: list[str]) -> list[dict]:
    """마크다운 표 → 컬럼 목록.

    편집 표시가 섞인 행은 살리지 않는다.
    - 행 어디든 취소선(~~...~~)이 있으면: 실물에 없는 컬럼일 가능성이 높다 → 건너뛴다.
    - 컬럼명·타입 셀에 화살표나 "실물명"이 있으면: 컬럼명이 두 개 섞인
      상태다 → 파싱하지 않는다. (설명 셀의 화살표는 산문이므로 보지 않는다)
    """
    rows = [ln.strip() for ln in section.splitlines() if ln.strip().startswith("|")]
    if not rows:
        return []

    header = [clean_cell(c) for c in rows[0].strip("|").split("|")]
    keys = [HEADER_ALIASES.get(h, h) for h in header]
    if "컬럼명" not in keys:
        warnings.append(f"{note}: 표 헤더에 '컬럼명'이 없어 파싱하지 않음 — {header}")
        return []

    columns: list[dict] = []
    for raw in rows[1:]:
        cells = raw.strip("|").split("|")
        if set(clean_cell(c).replace("-", "").replace(":", "") for c in cells) == {""}:
            continue  # 구분선 행

        if any(STRIKE_RE.search(c) for c in cells):
            warnings.append(f"{note}: 취소선 행을 건너뜀 — {raw.strip()[:60]}")
            continue

        values = [clean_cell(c) for c in cells]
        record = dict(zip(keys, values))
        machine_cells = [record.get("컬럼명", ""), record.get("타입", "")]
        dirty = [m for m in DIRTY_MARKERS if any(m in c for c in machine_cells)]
        if dirty:
            warnings.append(
                f"{note}: 편집 표시({', '.join(dirty)})가 섞인 행을 파싱하지 않음 "
                f"— {record.get('컬럼명', '')!r}. 위키 노트를 정리할 것"
            )
            continue

        name = record.get("컬럼명", "")
        if not name:
            continue
        col = {
            "컬럼명": name,
            "타입": record.get("타입", ""),
            "설명": record.get("설명", ""),
        }
        # 노트마다 있는 여분 열(값 범위·결측 허용·비고)은 이름 그대로 함께 담는다.
        for k, v in record.items():
            if k not in col and v:
                col[k] = v
        columns.append(col)
    return columns


# ── 06_metrics → metrics_catalog.json ───────────────────────────────────


def export_metrics(wiki: Path, warnings: list[str],
                   insight_ids: set[str] | None = None) -> dict:
    """지표 정의서를 담는다.

    insight_ids 를 주면 본문 링크가 실제 인사이트를 가리키는지 대조한다.
    가리키는 노트가 없으면 경고만 하고 링크는 그대로 담는다 — 링크를 조용히
    지우면 위키에서 노트명이 바뀐 것을 알아챌 방법이 없어진다.
    """
    src = wiki / "06_metrics"
    metrics: dict[str, dict] = {}
    skipped: list[tuple[str, str]] = []
    링크수: dict[str, tuple[int, int]] = {}   # metric_id -> (고유, 등장)
    tags_없음: list[str] = []

    for path in sorted(src.glob("*.md")):
        stem = path.stem
        if stem.startswith("_") or stem.lower() == "readme":
            skipped.append((path.name, "정의서 아님 (_ 시작 또는 README)"))
            continue
        try:
            meta, body = split_frontmatter(path.read_text(encoding="utf-8"))
        except (ValueError, yaml.YAMLError) as e:
            skipped.append((path.name, f"프론트매터 파싱 실패 — {e}"))
            warnings.append(f"{path.name}: 프론트매터 파싱 실패 — {e}")
            continue

        metric_id = str(meta.get("metric_id") or stem).strip()
        if not meta.get("metric_id"):
            warnings.append(f"{path.name}: metric_id 없음 — 파일명 '{stem}'을 씀")

        entry = dict(meta)
        entry["_노트파일"] = path.name

        # 본문이 실제로 인용한 인사이트. 프론트매터에 적힌 목록과 별개로,
        # 정의를 세울 때 어느 분석 결과를 근거로 삼았는지 보여 준다.
        links, 등장 = find_insight_links(body)
        entry["관련인사이트_본문링크"] = links
        entry["관련인사이트_등장횟수"] = 등장
        링크수[metric_id] = (len(links), 등장)
        if insight_ids is not None:
            없는링크 = [i for i in links if i not in insight_ids]
            if 없는링크:
                warnings.append(
                    f"{path.name}: 04_insights 에 없는 인사이트를 가리킴 — "
                    f"{', '.join(없는링크)}. 노트명이 바뀌었는지 확인할 것"
                )

        # tags 는 프론트매터를 통째로 복사하면 따라온다. 없는 노트가 섞여도
        # 소비하는 쪽이 매번 존재 여부를 확인하지 않도록 키 모양만 맞춰 둔다.
        # 값을 지어내지는 않는다 — 없으면 빈 목록이고, 아래 출력에서 보고한다.
        if not entry.get("tags"):
            entry["tags"] = []
            tags_없음.append(metric_id)
        elif not isinstance(entry["tags"], list):
            entry["tags"] = [entry["tags"]]

        found = find_section(body, lambda t: BODY_SECTION_KEYWORD in t)
        if found:
            entry["답할 수 없는 것"] = {"제목": found[0], "내용": found[1]}
        else:
            entry["답할 수 없는 것"] = None
            warnings.append(f"{path.name}: '{BODY_SECTION_KEYWORD}...' 절을 찾지 못함")

        if metric_id in metrics:
            warnings.append(f"{path.name}: metric_id '{metric_id}' 중복 — 먼저 읽은 것을 유지")
            skipped.append((path.name, f"metric_id 중복 ({metric_id})"))
            continue
        metrics[metric_id] = entry

    return {"metrics": metrics, "skipped": skipped,
            "링크수": 링크수, "tags_없음": tags_없음}


# ── 02_data → schema_catalog.json ───────────────────────────────────────


def export_schema(wiki: Path, warnings: list[str]) -> dict:
    src = wiki / "02_data"
    tables: dict[str, dict] = {}
    skipped: list[tuple[str, str]] = []

    for path in sorted(src.glob("*.md")):
        if path.stem.lower() == "readme":
            skipped.append((path.name, "스키마 노트 아님 (README)"))
            continue
        try:
            meta, body = split_frontmatter(path.read_text(encoding="utf-8"))
        except (ValueError, yaml.YAMLError) as e:
            skipped.append((path.name, f"프론트매터 파싱 실패 — {e}"))
            warnings.append(f"{path.name}: 프론트매터 파싱 실패 — {e}")
            continue

        note_name, table_name, guessed = resolve_table_name(meta, path)

        col_section = find_section(body, lambda t: t.startswith(COLUMN_SECTION_PREFIX))
        if col_section is None:
            skipped.append((path.name, f"'{COLUMN_SECTION_PREFIX}...' 절 없음"))
            warnings.append(f"{path.name}: 컬럼 절을 찾지 못해 담지 않음")
            continue
        columns = parse_column_table(col_section[1], path.name, warnings)
        if not columns:
            skipped.append((path.name, "컬럼 표를 읽지 못함"))
            continue

        link = find_section(body, lambda t: LINK_SECTION_KEYWORD in t)

        entry = {
            "노트명": note_name,
            "테이블명": table_name,
            "테이블명_추정": guessed,
            "_노트파일": path.name,
            "category": meta.get("category"),
            "source": meta.get("source"),
            "컬럼": columns,
            "컬럼수": len(columns),
            "연결": {"제목": link[0], "내용": link[1]} if link else None,
        }
        if table_name in tables:
            warnings.append(
                f"{path.name}: 테이블명 '{table_name}'이 "
                f"'{tables[table_name]['_노트파일']}'와 충돌 — 먼저 읽은 것을 유지"
            )
            skipped.append((path.name, f"테이블명 중복 ({table_name})"))
            continue
        tables[table_name] = entry

    return {"tables": tables, "skipped": skipped}


# ── 04_insights → insights_catalog.json ─────────────────────────────────


def export_insights(wiki: Path, warnings: list[str]) -> dict:
    """인사이트 노트를 담는다.

    지표 카탈로그와 성격이 다르다. 지표는 앱이 **계산에 쓰는** 명세이지만,
    인사이트는 사람이 내린 결론이라 앱이 재현할 수 없다. 그래서 담는 것도
    결론 한 절(시사점 또는 해석)과 신뢰도·출처뿐이고, 근거 표는 담지 않는다.

    제목은 첫 H1 을 쓰고 없으면 파일명으로 물러선다. 물러섰다는 사실을
    `제목_추정` 으로 남긴다 — 테이블명을 유도할 때와 같은 규칙이다.
    조용히 추측한 값과 노트에 적힌 값이 카탈로그에서 구분되지 않으면,
    나중에 어느 쪽을 믿어야 할지 알 수 없다.
    """
    src = wiki / "04_insights"
    insights: dict[str, dict] = {}
    skipped: list[tuple[str, str]] = []

    if not src.is_dir():
        warnings.append("04_insights 폴더가 없어 인사이트를 담지 못했습니다")
        return {"insights": insights, "skipped": skipped}

    for path in sorted(src.glob("*.md")):
        stem = path.stem
        if stem.startswith("_") or stem.lower() == "readme":
            skipped.append((path.name, "인사이트 노트 아님 (_ 시작 또는 README)"))
            continue
        try:
            meta, body = split_frontmatter(path.read_text(encoding="utf-8"))
        except (ValueError, yaml.YAMLError) as e:
            skipped.append((path.name, f"프론트매터 파싱 실패 — {e}"))
            warnings.append(f"{path.name}: 프론트매터 파싱 실패 — {e}")
            continue

        insight_id = stem
        entry = dict(meta)
        entry["insight_id"] = insight_id
        entry["_노트파일"] = path.name

        h1 = first_h1(body)
        entry["제목"] = h1 or stem
        entry["제목_추정"] = h1 is None

        절 = None
        for keyword in INSIGHT_SECTION_PRIORITY:
            절 = find_section(body, lambda t, k=keyword: t.strip() == k)
            if 절:
                break
        if 절:
            entry["결론"] = {"제목": 절[0], "내용": 절[1]}
        else:
            entry["결론"] = None
            warnings.append(
                f"{path.name}: "
                f"'{' / '.join(INSIGHT_SECTION_PRIORITY)}' 절을 찾지 못함"
            )

        if not entry.get("tags"):
            entry["tags"] = []
        elif not isinstance(entry["tags"], list):
            entry["tags"] = [entry["tags"]]

        if insight_id in insights:
            warnings.append(f"{path.name}: insight_id '{insight_id}' 중복 — 먼저 읽은 것을 유지")
            skipped.append((path.name, f"insight_id 중복 ({insight_id})"))
            continue
        insights[insight_id] = entry

    return {"insights": insights, "skipped": skipped}


# ── 저장 ────────────────────────────────────────────────────────────────


def _json_default(o):
    """YAML 이 날짜로 읽은 값을 ISO 문자열로 남긴다.

    프론트매터의 `date: 2026-07-10` 은 yaml 이 datetime.date 객체로 바꿔 준다.
    JSON 에는 날짜 타입이 없으므로 문자열로 적되, 노트에 적힌 것과 같은 표기를
    쓴다. 여기서 형식을 바꾸면 카탈로그와 위키를 눈으로 대조할 수 없다.
    """
    if isinstance(o, (date, datetime)):
        return o.isoformat()
    raise TypeError(f"JSON 으로 옮길 수 없는 값입니다: {type(o).__name__} — {o!r}")


def write_catalog(path: Path, wiki: Path, key: str, items: dict) -> None:
    payload = {
        "_meta": {
            "생성일시": datetime.now().isoformat(timespec="seconds"),
            "원천_위키": str(wiki),
            "항목수": len(items),
        },
        key: items,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=_json_default)
        + "\n",
        encoding="utf-8",
    )


# ── 실행 ────────────────────────────────────────────────────────────────


def main() -> int:
    wiki = config.WIKI_PATH
    if wiki is None:
        print("[중단] " + config.WIKI_PATH_WARNING)
        return 1
    print(config.describe_wiki_path())

    missing = [d for d in ("06_metrics", "02_data") if not (wiki / d).is_dir()]
    if missing:
        print(f"[중단] 위키에 {', '.join(missing)} 폴더가 없습니다: {wiki}")
        return 1

    warnings: list[str] = []
    # 인사이트를 먼저 읽는다 — 지표 본문의 링크가 실제 노트를 가리키는지
    # 대조하려면 id 목록이 먼저 있어야 한다.
    i = export_insights(wiki, warnings)
    m = export_metrics(wiki, warnings, insight_ids=set(i["insights"]))
    s = export_schema(wiki, warnings)

    write_catalog(config.METRICS_CATALOG_PATH, wiki, "metrics", m["metrics"])
    write_catalog(config.SCHEMA_CATALOG_PATH, wiki, "tables", s["tables"])
    write_catalog(config.INSIGHTS_CATALOG_PATH, wiki, "insights", i["insights"])

    print("\n── 06_metrics ─────────────────────────────")
    print(f"읽음 {len(m['metrics'])}개 / 건너뜀 {len(m['skipped'])}개")
    for name, why in m["skipped"]:
        print(f"  - {name}: {why}")
    no_body = [k for k, v in m["metrics"].items() if not v.get("답할 수 없는 것")]
    if no_body:
        print(f"  '{BODY_SECTION_KEYWORD}...' 절이 없는 지표 {len(no_body)}개: "
              f"{', '.join(no_body)}")

    print("\n── 02_data ────────────────────────────────")
    print(f"읽음 {len(s['tables'])}개 / 건너뜀 {len(s['skipped'])}개")
    for name, why in s["skipped"]:
        print(f"  - {name}: {why}")
    guessed = [t for t, v in s["tables"].items() if v["테이블명_추정"]]
    if guessed:
        print(f"  테이블명 추정 {len(guessed)}개 (위키에 bq_table을 쓰면 없어짐): "
              f"{', '.join(guessed)}")

    print("\n── 04_insights ────────────────────────────")
    print(f"읽음 {len(i['insights'])}개 / 건너뜀 {len(i['skipped'])}개")
    for name, why in i["skipped"]:
        print(f"  - {name}: {why}")
    대체절 = [k for k, v in i["insights"].items()
            if (v.get("결론") or {}).get("제목") not in (None, INSIGHT_SECTION_PRIORITY[0])]
    if 대체절:
        print(f"  '{INSIGHT_SECTION_PRIORITY[0]}' 절이 없어 다음 절을 담은 노트 "
              f"{len(대체절)}개: {', '.join(대체절)}")
    없음 = [k for k, v in i["insights"].items() if not v.get("결론")]
    if 없음:
        print(f"  결론 절을 찾지 못한 노트 {len(없음)}개: {', '.join(없음)}")
    추정 = [k for k, v in i["insights"].items() if v.get("제목_추정")]
    if 추정:
        print(f"  제목을 파일명에서 유도한 노트 {len(추정)}개 "
              f"(노트에 '# 제목' 을 쓰면 없어짐)")

    print("\n── 지표 ↔ 인사이트 본문 링크 ───────────────")
    링크수 = m["링크수"]
    폭 = max((len(k) for k in 링크수), default=10)
    for mid in sorted(링크수, key=lambda k: (-링크수[k][0], k)):
        고유, 등장 = 링크수[mid]
        꼬리 = ""
        if 고유:
            ids = ", ".join(m["metrics"][mid]["관련인사이트_본문링크"])
            꼬리 = f"  (등장 {등장}회) {ids}"
        print(f"  {mid.ljust(폭)}  {고유}개{꼬리}")
    있음 = sum(1 for v in 링크수.values() if v[0])
    print(f"  링크가 있는 지표 {있음}종 / 없는 지표 {len(링크수) - 있음}종")
    if m["tags_없음"]:
        print(f"  프론트매터에 tags 가 없어 빈 목록으로 담은 지표 "
              f"{len(m['tags_없음'])}종: {', '.join(m['tags_없음'])}")
    else:
        print(f"  tags 는 지표 {len(m['metrics'])}종 모두 프론트매터에서 담았습니다.")

    if warnings:
        print("\n── 정리가 필요한 노트 ──────────────────────")
        print("아래는 파서를 고칠 문제가 아니라 위키 노트를 고칠 문제다.")
        for w in warnings:
            print(f"  ! {w}")

    print("\n── 저장 ───────────────────────────────────")
    print(f"  {config.METRICS_CATALOG_PATH}")
    print(f"  {config.SCHEMA_CATALOG_PATH}")
    print(f"  {config.INSIGHTS_CATALOG_PATH}")
    print(f"\nmetrics {len(m['metrics'])}개 / tables {len(s['tables'])}개 "
          f"/ insights {len(i['insights'])}개")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
