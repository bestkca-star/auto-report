"""Claude 코드 검증 전용 — 실제 수업에서는 쓰지 않는다.

BigQuery 를 전혀 부르지 않고 앱을 그대로 띄운다. 코드를 한 줄 고칠 때마다
화면이 도는지 몇 초 안에 확인하기 위한 도구다.

    python dev_tools/fast_test_server.py --port 8502

수업·시연·실제 확인은 **언제나** 진짜 서버로 한다.

    streamlit run app.py

────────────────────────────────────────────────────────────────────────
무엇을 가짜로 만드는가
────────────────────────────────────────────────────────────────────────
`pipeline.calculate.get_client()` 이 돌려주는 BigQuery 클라이언트 하나뿐이다.
앱 코드는 한 줄도 고치지 않고, `app.py` 를 그대로 실행한다.

이 프로젝트가 클라이언트에서 실제로 쓰는 것은 아래 여섯 가지가 전부다
(코드를 훑어 확인함). 가짜 클라이언트는 **이것만** 구현하고 그 이상은 만들지
않는다 — 없는 메서드를 부르면 AttributeError 로 바로 드러나야, 앱이 새로운
BigQuery 기능을 쓰기 시작했다는 걸 알 수 있기 때문이다.

    client.project                      dataset_ref / discover_table_datasets
    client.list_datasets(project)       discover_table_datasets  -> .dataset_id
    client.list_tables("proj.ds")       discover_table_datasets  -> .table_id
    client.query(sql, job_config=None)  run_query / date_coverage -> .result()
    client.load_table_from_dataframe()  load_staging             -> .result()
    client.get_table(ref).num_rows      load_staging

────────────────────────────────────────────────────────────────────────
값은 어떻게 만드는가
────────────────────────────────────────────────────────────────────────
**SQL 과 바인딩된 파라미터를 함께 해시**해서 만든다. 같은 쿼리 요청은 언제나
같은 값을 돌려주므로, 코드를 고쳐 가며 여러 번 새로고침해도 화면 숫자가
흔들리지 않는다.

SQL 만 해시하지 않는 이유: 이 앱의 SQL 은 달이 바뀌어도 문자열이 같고
파라미터(@month)만 다르다. SQL 만 해시하면 12개월이 전부 같은 값이 되어
추이 차트가 평평한 직선으로 나온다 — 차트를 검증할 수 없게 된다.

값의 크기는 **집계 함수 이름**으로만 정한다(COUNT 는 수백, SUM 은 수천만,
AVG 는 수십). 지표 이름을 보지 않으므로 지표가 늘어도 손댈 곳이 없다.

────────────────────────────────────────────────────────────────────────
판정 로직은 건드리지 않는다
────────────────────────────────────────────────────────────────────────
유효구간·최소표본·부분갱신·컬럼 누락 판정은 카탈로그와 업로드 파일로 갈리는
부분이라 **실제 코드 그대로** 돈다. 이 파일은 쿼리 결과만 대신 만든다.

────────────────────────────────────────────────────────────────────────
진짜와 다른 점 (알고 쓸 것)
────────────────────────────────────────────────────────────────────────
- 테이블이 어느 데이터셋에 있는지는 알 수 없으므로 **전부 config.BQ_DATASET
  에 있다고 답한다.** 실제로는 usage_history 가 data_usage_history 에 있는 식으로
  흩어져 있다. 화면의 "읽은 테이블 위치"가 실제와 다르게 보인다.
- 숫자는 해시에서 나온 값이라 **아무 의미가 없다.** 값의 타당성을 보는 용도로
  쓰지 않는다.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CHILD_ENV = "AUTO_REPORT_FAST_TEST"

BANNER = "Claude 코드 검증 전용 서버 — BigQuery 를 부르지 않습니다. 화면의 숫자는 가짜입니다."


# ── 가짜 값 만들기 ──────────────────────────────────────────────────────


def _seed(*parts: object) -> int:
    """문자열들을 합쳐 해시. 같은 입력이면 항상 같은 정수."""
    blob = "||".join(str(p) for p in parts)
    return int.from_bytes(hashlib.sha256(blob.encode("utf-8")).digest()[:8], "big")


def _unit(seed: int) -> float:
    """0.0 ~ 1.0 사이 값."""
    return (seed % 1_000_003) / 1_000_003


def _split_select_items(select_clause: str) -> list[str]:
    """괄호 안의 쉼표는 무시하고 SELECT 항목을 나눈다."""
    items, depth, buf = [], 0, []
    for ch in select_clause:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == "," and depth == 0:
            items.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    if buf:
        items.append("".join(buf))
    return [i.strip() for i in items if i.strip()]


_SELECT_RE = re.compile(r"\bSELECT\b(.*?)\bFROM\b", re.S | re.I)
_ALIAS_RE = re.compile(r"^(?P<expr>.+?)\s+AS\s+(?P<alias>[A-Za-z_][A-Za-z0-9_]*)\s*$", re.S | re.I)
_DATEISH = ("date", "month", "day")


def _columns_of(sql: str) -> list[tuple[str, str, str]]:
    """SELECT 절을 (별칭, 집계함수, 대상컬럼) 으로 읽는다.

    별칭을 그대로 돌려줘야 한다 — date_coverage() 는 row["churn_date"] 처럼
    별칭으로 값을 꺼내고, run_query() 는 row["value"]·row["sample_size"] 를 쓴다.
    """
    m = _SELECT_RE.search(sql)
    if not m:
        return [("value", "", "")]
    out = []
    for i, item in enumerate(_split_select_items(m.group(1))):
        am = _ALIAS_RE.match(item)
        expr = am.group("expr").strip() if am else item
        alias = am.group("alias") if am else f"f{i}"
        func = expr.split("(")[0].strip().upper() if "(" in expr else ""
        inner = expr[expr.find("(") + 1: expr.rfind(")")] if "(" in expr else expr
        col = inner.split(".")[-1].strip().strip("`").lower()
        out.append((alias, func, col))
    return out


def _fake_value(alias: str, func: str, col: str, seed: int):
    """집계 함수 이름만 보고 값의 크기를 정한다. 지표 이름은 보지 않는다."""
    u = _unit(seed)
    if alias == "sample_size":
        return 300 + int(u * 400)
    if func == "MAX" and any(k in col for k in _DATEISH):
        # 날짜 컬럼의 최댓값 — date_coverage() 가 쓴다.
        month = 1 + int(u * 12)
        day = 1 + int(_unit(seed >> 7) * 27)
        return f"2024-{month:02d}-{day:02d}"
    if func in ("COUNT", "COUNTIF"):
        return 300 + int(u * 400)
    if func == "SUM":
        return round(20_000_000 + u * 10_000_000, 0)
    if func == "AVG":
        return round(10 + u * 30, 2)
    return round(u * 1000, 2)


# ── 가짜 클라이언트 ─────────────────────────────────────────────────────


class _Row(dict):
    """row["별칭"] 접근만 지원하면 된다."""


class _Job:
    def __init__(self, rows): self._rows = rows

    def result(self): return self._rows


class _Named:
    def __init__(self, **kw): self.__dict__.update(kw)


class _Table:
    def __init__(self, num_rows): self.num_rows = num_rows


class FakeBigQueryClient:
    """앱이 실제로 쓰는 6가지만 흉내 낸다. 그 이상은 일부러 만들지 않는다."""

    def __init__(self, project: str, dataset: str, tables: list[str]):
        self.project = project
        self._dataset = dataset
        self._tables = list(tables)
        self._loaded: dict[str, int] = {}
        self.query_count = 0

    # discover_table_datasets ------------------------------------------
    def list_datasets(self, project=None):
        return [_Named(dataset_id=self._dataset)]

    def list_tables(self, dataset_ref):
        names = list(self._tables) + list(self._loaded_table_names())
        return [_Named(table_id=t) for t in sorted(set(names))]

    def _loaded_table_names(self):
        return [k.rsplit(".", 1)[-1] for k in self._loaded]

    # run_query / date_coverage ----------------------------------------
    def query(self, sql, job_config=None):
        self.query_count += 1
        params = []
        for p in getattr(job_config, "query_parameters", None) or []:
            params.append(f"{p.name}={p.value}")
        seed_base = _seed(sql, *sorted(params))
        row = _Row()
        for alias, func, col in _columns_of(sql):
            row[alias] = _fake_value(alias, func, col, _seed(seed_base, alias))
        return _Job([row])

    # load_staging ------------------------------------------------------
    def load_table_from_dataframe(self, dataframe, destination, job_config=None):
        self._loaded[str(destination)] = len(dataframe)
        return _Job([])

    def get_table(self, table_ref):
        return _Table(self._loaded.get(str(table_ref), 0))


# ── 앱 실행 (자식 프로세스에서) ─────────────────────────────────────────


def _run_app_with_fake() -> None:
    """가짜 클라이언트를 끼우고 app.py 를 원본 그대로 실행한다."""
    sys.path.insert(0, str(ROOT))

    import streamlit as st

    import common
    import config
    from pipeline import calculate as calc

    schema = common.load_catalog(config.SCHEMA_CATALOG_PATH) or {}
    tables = sorted((schema.get("tables") or {}).keys())

    fake = FakeBigQueryClient(
        project=config.BQ_PROJECT or "fake-project",
        dataset=config.BQ_DATASET,
        tables=tables,
    )
    calc.get_client = lambda project=None: fake

    # 화면 맨 위에 경고를 띄운다. 실수로 수업에서 이 서버를 열었을 때
    # 숫자가 가짜라는 걸 바로 알아채야 한다.
    _orig_page_config = st.set_page_config

    def _page_config_then_warn(*a, **kw):
        _orig_page_config(*a, **kw)
        st.error(BANNER, icon="🧪")

    st.set_page_config = _page_config_then_warn

    app = ROOT / "app.py"
    code = compile(app.read_text(encoding="utf-8"), str(app), "exec")
    exec(code, {"__name__": "__main__", "__file__": str(app)})


# ── 실행 진입점 ─────────────────────────────────────────────────────────


def _launch(port: int) -> int:
    print("=" * 70, flush=True)
    print(BANNER, flush=True)
    print("실제 수업·시연은 반드시  streamlit run app.py  로 실행하세요.", flush=True)
    print(f"포트 {port} · 앱 코드는 그대로 실행되고, BigQuery 만 가짜입니다.", flush=True)
    print("=" * 70, flush=True)
    env = dict(os.environ, **{CHILD_ENV: "1", "STREAMLIT_BROWSER_GATHER_USAGE_STATS": "false"})
    cmd = [
        sys.executable, "-m", "streamlit", "run", str(Path(__file__).resolve()),
        "--server.port", str(port),
        "--server.address", "127.0.0.1",
        "--server.headless", "true",
        "--server.runOnSave", "true",
    ]
    return subprocess.run(cmd, env=env, cwd=str(ROOT)).returncode


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Claude 코드 검증 전용 빠른 테스트 서버 (BigQuery 미사용)"
    )
    parser.add_argument("--port", type=int, default=8502, help="포트 (기본 8502)")
    args = parser.parse_args()
    return _launch(args.port)


if os.environ.get(CHILD_ENV) == "1":
    # streamlit 이 이 파일을 실행한 경우 — 앱을 띄운다.
    _run_app_with_fake()
elif __name__ == "__main__":
    raise SystemExit(main())
