"""실행 기록 — `outputs/run_*/run_log.json` 의 주인.

한 번의 실행(파일 하나를 넣어 확정까지)이 무엇을 하고 무엇을 확인했는지 남긴다.
CLAUDE.md 5-5 가 요구하는 재현성 기록이며, 나중에 "이 숫자가 어디서 나왔나" 를
되짚는 유일한 자리다.

왜 모듈을 따로 두는가
─────────────────────────────────────────────────────────────────────
기록을 남기는 자리가 여덟 군데(각 단계·게이트)라, 각자 dict 를 조립하면 키가
제각각이 된다. 실제로 그렇게 되어 있었다 — `확정시각`·`확인_완료_시각`·
`발송확정_시각` 이 한 파일에 평평하게 섞여 있어 어느 단계의 기록인지 읽어야
알 수 있었다. 그래서 **스키마를 이 모듈이 혼자 갖는다.**

구조
─────────────────────────────────────────────────────────────────────
    {
      "스키마버전": 2,
      "실행":   {"시작", "마지막갱신", "폴더"},
      "환경":   {"python", "패키지": {...}},
      "단계":   {"1. 투입": {...}, "게이트1. 지표 확정": {...}, ...},
      "소요시간초": {"2. 계산": 12.4, ...}
    }

`단계` 의 키는 화면에 보이는 단계 이름과 같게 둔다. 기록을 읽는 사람이 8단계
흐름과 대조할 수 있어야 하기 때문이다.

시각은 기록의 성질이라 now() 를 쓴다 — 계산에는 쓰지 않는다 (CLAUDE.md 9절).
"""

from __future__ import annotations

import json
import platform
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 2
LOG_NAME = "run_log.json"

# 단계 이름. 순서가 곧 화면 표시 순서다.
S_CATALOG = "0. 카탈로그"
S_INTAKE = "1. 투입"
S_JUDGE = "2. 판정"
S_CALC = "2. 계산"
S_GATE1 = "게이트1. 지표 확정"
S_VALIDATE = "3. 검증"
S_GATE2 = "게이트2. 내용 확인"
S_REPORT = "6. 리포트"
S_EMAIL = "7. 이메일"
S_GATE3 = "게이트3. 발송 확정"

STEP_ORDER = (S_CATALOG, S_INTAKE, S_JUDGE, S_CALC, S_GATE1, S_VALIDATE,
              S_GATE2, S_REPORT, S_EMAIL, S_GATE3)

# 버전을 기록할 패키지. 여기 없는 것은 결과를 바꾸지 않는다고 본 것이다.
PACKAGES = ("streamlit", "pandas", "google-cloud-bigquery", "pyarrow",
            "plotly", "fpdf2", "pyyaml")


def path_for(run_dir: Any) -> Path:
    return Path(run_dir) / LOG_NAME


def environment() -> dict:
    """실행 환경. 같은 파일을 넣었는데 값이 다르면 여기부터 본다."""
    versions: dict[str, str] = {}
    try:
        from importlib import metadata
    except ImportError:  # pragma: no cover
        return {"python": sys.version.split()[0], "패키지": versions}
    for name in PACKAGES:
        try:
            versions[name] = metadata.version(name)
        except Exception:
            versions[name] = "(설치 안 됨)"
    return {
        "python": sys.version.split()[0],
        "os": f"{platform.system()} {platform.release()}",
        "패키지": versions,
    }


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def load(run_dir: Any) -> dict:
    """기록을 읽는다. 없거나 깨졌으면 빈 골격을 돌려준다 — 읽기가 실패해서
    화면이 죽으면 안 된다."""
    p = path_for(run_dir)
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def start(run_dir: Any) -> dict:
    """실행 기록을 새로 만든다. 이미 있으면 그대로 둔다."""
    log = load(run_dir)
    if not log:
        log = {
            "스키마버전": SCHEMA_VERSION,
            "실행": {"시작": _now(), "마지막갱신": _now(), "폴더": str(run_dir)},
            "환경": environment(),
            "단계": {},
            "소요시간초": {},
        }
        _write(run_dir, log)
    return log


def record(run_dir: Any, 단계: str, payload: dict) -> dict:
    """한 단계의 기록을 남긴다.

    같은 단계를 다시 기록하면 **덮어쓴다.** 리포트를 두 번 만들면 나중 것이
    실제 산출물이므로, 이전 시도를 남겨 두면 어느 것이 그 폴더의 결과인지
    흐려진다. 되돌린 기록은 그 단계 안에 `취소시각` 처럼 따로 적는다.

    소요시간은 직전 기록과의 차이로 잰다 — 단계마다 타이머를 심지 않아도
    "어디서 오래 걸렸나" 는 알 수 있다.
    """
    if not run_dir:
        return {}
    log = load(run_dir) or start(run_dir)
    log.setdefault("스키마버전", SCHEMA_VERSION)
    log.setdefault("단계", {})
    log.setdefault("소요시간초", {})
    log.setdefault("실행", {"시작": _now(), "폴더": str(run_dir)})
    log.setdefault("환경", environment())

    now = _now()
    직전 = log["실행"].get("마지막갱신") or log["실행"].get("시작")
    payload = dict(payload)
    payload.setdefault("시각", now)

    log["단계"][단계] = payload
    log["실행"]["마지막갱신"] = now
    try:
        걸린 = (datetime.fromisoformat(now)
              - datetime.fromisoformat(직전)).total_seconds()
        log["소요시간초"][단계] = round(max(걸린, 0.0), 1)
    except (TypeError, ValueError):
        pass
    _write(run_dir, log)
    return log


def amend(run_dir: Any, 단계: str, payload: dict) -> dict:
    """이미 남긴 단계 기록에 항목을 더한다 (취소·되돌리기처럼 사후에 붙는 것).

    소요시간을 다시 재지 않는다. 되돌린 시각은 그 단계를 다시 수행한 시간이
    아니기 때문이다.
    """
    if not run_dir:
        return {}
    log = load(run_dir)
    if not log:
        return {}
    log.setdefault("단계", {}).setdefault(단계, {}).update(payload)
    log.setdefault("실행", {})["마지막갱신"] = _now()
    _write(run_dir, log)
    return log


def _write(run_dir: Any, log: dict) -> None:
    p = path_for(run_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(log, ensure_ascii=False, indent=2) + "\n",
                 encoding="utf-8")


# ── 화면용 ──────────────────────────────────────────────────────────────


def _fmt(value: Any) -> str:
    """표 한 칸에 들어갈 문자열. 긴 목록은 개수를 앞세운다."""
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "예" if value else "아니오"
    if isinstance(value, (int, float)):
        return f"{value:,}" if isinstance(value, int) else f"{value:,.1f}"
    if isinstance(value, list):
        if not value:
            return "(없음)"
        if all(not isinstance(x, (dict, list)) for x in value):
            보임 = ", ".join(str(x) for x in value[:6])
            return f"{보임} 외 {len(value) - 6}개" if len(value) > 6 else 보임
        return f"{len(value)}건"
    if isinstance(value, dict):
        return ", ".join(f"{k} {_fmt(v)}" for k, v in list(value.items())[:6]) or "(없음)"
    return str(value)


def rows_for_step(log: dict, 단계: str) -> list[list[str]]:
    """한 단계의 (항목, 값) 행. 화면이 표로 그대로 그린다."""
    본문 = (log.get("단계") or {}).get(단계) or {}
    행 = [[k, _fmt(v)] for k, v in 본문.items()]
    걸린 = (log.get("소요시간초") or {}).get(단계)
    if 걸린 is not None:
        행.append(["소요시간", f"{걸린:,.1f}초"])
    return 행


def steps_present(log: dict) -> list[str]:
    """기록이 있는 단계를 정의된 순서로. 모르는 키는 뒤에 붙인다."""
    있는것 = list((log.get("단계") or {}).keys())
    순서대로 = [s for s in STEP_ORDER if s in 있는것]
    return 순서대로 + [s for s in 있는것 if s not in STEP_ORDER]


def summary_rows(log: dict) -> list[list[str]]:
    """맨 위에 놓을 요약 — 실행·환경·총 소요시간."""
    실행 = log.get("실행") or {}
    환경 = log.get("환경") or {}
    총 = sum((log.get("소요시간초") or {}).values())
    return [
        ["실행 폴더", _fmt(실행.get("폴더"))],
        ["시작", _fmt(실행.get("시작"))],
        ["마지막 갱신", _fmt(실행.get("마지막갱신"))],
        ["총 소요시간", f"{총:,.1f}초"],
        ["Python", _fmt(환경.get("python"))],
        ["OS", _fmt(환경.get("os"))],
        ["패키지", _fmt(환경.get("패키지"))],
        ["스키마 버전", _fmt(log.get("스키마버전"))],
    ]
