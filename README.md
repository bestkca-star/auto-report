# auto-report — 월간 리포트 자동화

> **데이터 파일 하나를 넣으면, 지표 계산부터 이메일 초안까지 자동으로 흐르고, 사람은 네 번만 손댄다.**

매월 같은 형식의 리포트를 반복해서 만드는 일을 자동화합니다. 사람이 하는 일은 **파일을 넣고, 결과를 확인하고, 발송을 확정하는 것**뿐입니다. 숫자를 옮겨 적거나 문장을 쓰는 작업은 없습니다.

- 설계 대전제는 [CLAUDE.md](./CLAUDE.md) — 코드를 고치기 전에 먼저 읽습니다.
- 화면·PDF 디자인 원칙은 [DESIGN.md](./DESIGN.md).

---

## 무엇을 하지 않는가

이 앱은 만능 분석 도구가 아닙니다. **안 하는 것을 정해 둔 것**이 설계의 핵심입니다.

| 하지 않는 것 | 왜 |
|---|---|
| 임의 형식 파일 분석 | **알려진 스키마의 새 기간 데이터**만 받습니다. 매번 지표를 새로 설계하는 건 자동화가 아닙니다 |
| 지표 정의 편집 | 정의는 위키에서만 고칩니다. 앱은 읽기만 합니다 |
| 원인 분석·개선 제안 자동 작성 | 판단이 필요한 문장은 사람이 씁니다 (`manual/sections.md`) |
| 실제 이메일 발송 | 6주차 범위는 초안과 확정까지입니다. SMTP는 8주차 |
| 원본 테이블 수정 | 업로드 데이터는 스테이징 테이블로만 올립니다 |

---

## 설치

```bash
pip install -r requirements.txt
gcloud auth application-default login      # BigQuery 접근 (ADC)
```

PDF를 만들려면 한글 폰트가 필요합니다. 한 번만 실행하면 됩니다.

```bash
python scripts/get_fonts.py                # Noto Sans KR 정적 TTF 생성 (약 2.5MB × 2)
python scripts/font_test.py                # 한글이 실제로 렌더되는지 확인
```

> 폰트가 없어도 앱은 정상 동작합니다. **PDF 버튼만 잠기고** 마크다운 리포트는 그대로 나옵니다.

---

## 실행

### 0단계 — 카탈로그 export (위키를 고칠 때마다)

```bash
python catalog/export_catalog.py
```

위키(`my-wiki-02`)의 지표 명세·테이블 스키마·인사이트를 JSON 스냅샷 3종으로 뽑습니다. **앱은 위키를 직접 읽지 않고 이 JSON만 소비합니다** — 위키는 Obsidian 개인 저장소라 배포 환경에 없기 때문입니다.

### 화면으로 (1~8단계 전부)

```bash
streamlit run app.py
```

### 명령줄로 (1~7단계)

```bash
python run_pipeline.py --file ../../usage_history_2025-01.csv --approve-extension
```

| 인자 | 설명 |
|---|---|
| `--file` | 필수. 업로드할 CSV |
| `--month` | 대상 기간(YYYY-MM). 생략하면 파일에서 판정 |
| `--approve-extension` | 유효구간 확장 승인. **없으면 확장 필요 시 중단** |
| `--output-dir` | 실행 폴더 위치 (기본 `outputs/`) |
| `--skip-pdf` | PDF 생성 생략 |

exit code — 정상 `0` / 검증 차단 `1` / 오류·중단 `2`

CLI는 **8단계(발송 확정)를 하지 않습니다.** 확정은 사람이 판정하는 게이트라 플래그 하나로 넘길 수 있으면 게이트가 아닙니다. CLI가 만든 폴더는 화면 사이드바의 **「기존 실행 불러오기」** 로 불러와 확정만 진행합니다.

### 개발용 — BigQuery 없이 화면만

```bash
python dev_tools/fast_test_server.py --port 8502
```

SQL과 파라미터를 해시해 값을 만들므로 새로고침해도 숫자가 흔들리지 않습니다. **수업·시연·실제 확인은 언제나 `streamlit run app.py`** 로 합니다.

### 테스트

```bash
python -m pytest tests/ -v
python tests/test_reproducible.py          # pytest 없이도 돕니다
```

같은 파일이 같은 결과를 내는지, 계산 코드가 현재 시각을 쓰지 않는지 검사합니다.

---

## 8단계 흐름

| # | 단계 | 주체 | 산출물 |
|---|---|---|---|
| 1 | 데이터 파일 투입 | **사용자** | 업로드된 원본 |
| 2 | 스키마 점검 → 지표 계산 | 시스템 | `metrics.csv` |
| — | **게이트① 지표 확인 후 확정** | **사용자** | 승인 기록 |
| 3 | 검증 실행 | 시스템 | `validation.json` |
| 4 | 대시보드 렌더링 | 시스템 | 화면 |
| — | **게이트② 내용·검증 확인** | **사용자** | 확인 기록 |
| 6 | 리포트 생성 | 시스템 | `report.md` · `report.pdf` |
| 7 | 이메일 초안 생성 | 시스템 | `email.html` · `email.txt` · `email_meta.json` |
| — | **게이트③ 발송 확정** | **사용자** | `APPROVED` · `email_final.html` |

각 실행은 `outputs/run_YYYYMMDD_HHMM/` 폴더 하나에 대응하고, `run_log.json`이 **단계별로 무엇을 했고 무엇을 확인했는지** 기록합니다.

### 사람이 쓰는 장

리포트 2·5·6장과 1-4 「핵심 시사점」은 앱이 채우지 않습니다. `manual/sections.md`에 씁니다.

```markdown
---
작성일: 2026-08-22
대상기간: 2025-01
작성자: (이름)
---

### 1-4. 핵심 시사점
## 2. 배경·목적
## 5. 원인 분석
## 6. 개선 제안
```

**이 파일은 입력이지 산출물이 아닙니다.** 리포트를 몇 번을 다시 만들어도 덮어써지지 않습니다. 화면 6단계의 「사람 작성분 편집」에서 고쳐도 되고, 편집기로 직접 열어도 됩니다.

---

## 현재 구현 범위

### 되는 것 (6주차 완료)

- 1~8단계 전부. 화면과 CLI 양쪽
- 지표 계산(BigQuery) · 전월 대비 · 기계적 검증 5종
- 리포트 8장 (마크다운 + PDF) · 인사이트 인용 · 한계 자동 조립
- 이메일 초안 (클라이언트 호환 HTML + 텍스트) · 첨부 목록
- 실행 기록 · 재현성 테스트 · 원고 병합

### 8주차에 추가될 것

| 항목 | 자리 |
|---|---|
| **실제 발송** | `pipeline/send.py` (서명만 있음) · 호출 지점은 `app.py`의 `_confirm_send()` 주석 |
| 앱 비밀번호·SMTP 설정 | `.streamlit/secrets.toml` (이미 `.gitignore`에 있음) |
| 실제 수신자 | 지금은 `config.EMAIL_TO`의 예시값. 저장소 밖에서 읽도록 바꿉니다 |
| CLI 자동 실행 | 스케줄러에 `run_pipeline.py`를 걸고, 사람은 화면에서 확인·확정만 |

`pipeline/send.py`를 부르면 `NotImplementedError`가 납니다. 필요한 것(앱 비밀번호·SMTP 서버 설정·첨부 파일 인코딩·수신자 검증·인증 오류 처리)이 그 파일에 적혀 있습니다.

---

## 본인 프로젝트로 이식할 때 고칠 곳

**대부분 `config.py` 한 파일입니다.** 지표 정의는 코드가 아니라 위키에 있으므로, 지표를 바꾸려고 코드를 고칠 일은 없습니다.

### 반드시 고칠 것 — `config.py`

| 항목 | 지금 값 | 무엇으로 |
|---|---|---|
| `BQ_PROJECT` | `"skilful-gantry-491911-h5"` | 본인 BigQuery 프로젝트 ID |
| `BQ_DATASET` | `"project1_day1"` | 스테이징 테이블을 둘 데이터셋 |
| `WIKI_PATH_OVERRIDE` | `None` (형제 폴더 자동 탐지) | 위키가 다른 곳이면 절대경로 |
| `EMAIL_TO` · `EMAIL_FROM` | `example.com` 예시값 | **실제 주소를 코드에 쓰지 마세요.** 8주차에 저장소 밖에서 읽습니다 |
| `EMAIL_SUBJECT_PREFIX` | `"[월간리포트]"` | 본인 팀 관례 |

### 상황에 따라

| 항목 | 지금 값 | 언제 고치나 |
|---|---|---|
| `STAGING_PREFIX` | `"staging_"` | 데이터셋에 같은 접두사가 이미 있으면 |
| `MOM_THRESHOLD` | `5.0` | 전월 대비 경고 기본 임계값. **지표별 값은 위키 정의서의 `변동임계값`** 이 우선합니다 |
| `MIN_SCHEMA_MATCH` | `0.8` | 스키마 일치 판정 기준 |
| `TREND_MONTHS` | `6` | 추이 차트 개월 수 |

### 위키 쪽에서 준비할 것

| 폴더 | 무엇을 |
|---|---|
| `06_metrics/*.md` | 지표 명세. 프론트매터에 `metric_id`·`유형`·`계산`·`기간`·`유효구간`·`최소표본` |
| `02_data/*.md` | 테이블 스키마. **컬럼 표**가 업로드 파일 판정 기준입니다 |
| `04_insights/*.md` | 인사이트. 리포트 5장이 인용합니다 (없어도 동작) |

> 노트명과 BigQuery 테이블명이 다르면 프론트매터에 `bq_table`을 적습니다. 없으면 앱이 `data_` 접두사를 떼어 **추정**하고, 추정했다는 사실을 화면에 표시합니다.

### 고치지 않아도 되는 것

- **지표 추가·수정** — 위키 노트를 고치고 `python catalog/export_catalog.py`만 다시 돌립니다. 앱 코드는 건드리지 않습니다.
- **문장 표현** — `pipeline/phrasing.py`가 숫자→문장 규칙을 혼자 갖습니다. 리포트와 이메일이 같은 문장을 씁니다.

---

## 폴더 구조

```
auto_report/
  app.py                 Streamlit 진입점 (8단계 + 게이트 3개)
  run_pipeline.py        CLI (1~7단계)
  config.py              프로젝트ID·데이터셋·경로·수신자 예시값   ← 이식할 때 여기
  common.py              색상·서식·공통 유틸

  catalog/               위키 → JSON 스냅샷 3종
  pipeline/              단계별 로직 (계산·검증·리포트·PDF·문장·원고·기록·발송자리)
  manual/sections.md     사람이 쓰는 장 (입력 파일)
  outputs/run_*/         실행 단위 산출물
  scripts/               폰트 준비
  tests/                 재현성 테스트
  dev_tools/             BigQuery 없이 화면 확인
  fonts/                 Noto Sans KR (OFL)
```

---

## 실행 환경

🎓 **스터디 모드 고정** — BigQuery 프로젝트 `skilful-gantry-491911-h5` · 리전 `asia-northeast3` · 산출물은 로컬 `outputs/`. 상세는 [CLAUDE.md](./CLAUDE.md) 0절.

세션을 시작할 때 문서를 믿지 말고 실제 설정을 확인합니다.

```bash
python -c "import sys;sys.path.insert(0,'.');import config;print(config.BQ_PROJECT,'/',config.BQ_DATASET)"
```
