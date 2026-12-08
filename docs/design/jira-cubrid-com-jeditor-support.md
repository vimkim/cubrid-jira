# `cubrid-jira` `jira.cubrid.com` (JEditor HTML) 지원 설계

- **상태**: 설계 확정 (구현·통합 승인 대기)
- **대상 저장소**: `vimkim/cubrid-jira`
- **근거 이슈**: `failure-tracker #65`, `failure-tracker #71`
- **사전 검증 기준일**: 2026-12-08 (실제 `jira.cubrid.com` / `jira.cubrid.org` 읽기 전용 GET 응답 기준)

---

## 0. 배경 및 확인된 사실 (근거)

현재 `cubrid-jira`는 기본 서버(`https://jira.cubrid.org`, `CBRD` 등 Jira Wiki Markup)를 전제로 설계·최적화되어 있다. `RND` 등 사내 프로젝트가 호스팅된 `http://jira.cubrid.com`을 실사용하면서 다음 사실이 확인되었다.

### 0.1 두 Jira 서버 비교 (2026-12-08 GET 실측)

| 항목 | `jira.cubrid.org` (`org`) | `jira.cubrid.com` (`com`) |
|---|---|---|
| Base URL / 프로토콜 | `https://jira.cubrid.org` (HTTPS) | `http://jira.cubrid.com` (평문 HTTP 전용) |
| Jira Server 버전 | `7.7.1` (build `77002`, KST `+0900`) | `7.6.2` (build `76004`, UTC `+0000`) |
| 익명 읽기 | 가능 (`CBRD`, `APIS`, `TOOLS` 등 공개 프로젝트) | 불가 (`RND` 등 로그인 필수, `~/.netrc` 또는 계정 필요) |
| 주요 프로젝트 | `CBRD`, `CUBRIDQA`, `APIS`, `TOOLS`, `CUBVEC` 등 | `RND`, `OFFICE`, `SUPPORT`, `CUBRID`, `CTC`, `DIDC` 등 |
| 본문 렌더러 | 표준 Jira Wiki Renderer | **JEditor 플러그인** (`je_html` / `je_wiki` 공존) |
| `attachment/meta` 제한 | `enabled: true`, `uploadLimit: 41943040` (40 MiB) | `enabled: true`, `uploadLimit: 1048576000` (1000 MiB) |
| 링크 유형 (`/issueLinkType`) | `Blocks`, `Cloners`, `Duplicate`, `Relates` 등 | `Blocks`, `Cloners`, `Duplicate`, `Relates`, `Git Code Review`, `Problem/Incident` |
| `create` 화면 `priority` | 화면에 없음 (`POST` 후 후속 `PUT` 필요) | 화면에 있음 (`required: false`, `hasDefaultValue: true`) |

### 0.2 실측 장애 및 동작 근거

1. **`--server` 스킴 누락 시 traceback (`failure-tracker #65`)**
   - `cubrid-jira search RND-2534 --server jira.cubrid.com` 실행 시 `server.py:normalize_server()`가 슬래시만 제거하고 `cache.py:_server_namespace()`가 `urlsplit(...).hostname is None`에서 `ValueError`를 발생시켜 비정상 종료(traceback)한다.
2. **JEditor HTML / Wiki 공존 및 `search` 변환 깨짐 (`failure-tracker #65`)**
   - `RND-2534`, `RND-2930`의 `fields.description`은 raw HTML로 저장되어 있고 `renderedFields.description`은 `<div class='je_rdata_container je_html'><div class='je_preview'>...`로 감싸진다. 댓글(`comment.comments[*]`) 역시 `je_html`이다.
   - 반면 Jira Wiki Markup으로 작성된 `RND-2931`은 `renderedFields.description`이 `<div class='je_rdata_container je_wiki'><div class='je_rdata'>...`로 렌더링되어 정상 표시된다. 즉 **같은 서버·같은 프로젝트 안에서도 이슈/댓글 단위로 `je_html`과 `je_wiki`가 공존**한다.
   - 현재 `markdown.py:format_issue_markdown()`은 무조건 `pandoc -f jira`를 호출하므로, raw HTML이 `\<h2>`처럼 이스케이프된 Markdown으로 캐시된다. 또한 `pandoc -f html -t gfm`을 단순 호출해도 JEditor의 `<pre class="jeCodeBlock"><code class="language-bash">` 구조 때문에 펜스 언어가 `jeCodeBlock`으로 뭉개지거나, 변환 누락 시 코드 블록 안의 `# 2.` 셸 주석이 번호 매기기 목록으로 파손된다.
3. **`create` dry-run과 live `createmeta` 불일치 (`failure-tracker #71`)**
   - `jira.cubrid.com`의 `createmeta`(및 `/issuetype`)는 `Accept-Language: en-US` 헤더를 보내도 한국어 로케일 표시명(`id="5", name="부작업", subtask=True`, `id="10202", name="작업"`)을 반환한다. 그러나 `POST /rest/api/2/issue`는 `{"issuetype": {"name": "부작업"}}`을 `HTTP 400`으로 거절하고 영문 표준명 `Sub-task` 또는 **`{"issuetype": {"id": "5"}}`**만 수락한다.
   - `RND`의 `createmeta`는 `components`, `labels`, `customfield_10012`(`CUBRID`, textfield), `parent`(부작업), `assignee`(`hasDefaultValue: true`)를 모두 `required: true`로 보고한다. 반면 `CBRD`의 `customfield_210565`(`QA Scenario`)는 `required: true, hasDefaultValue: true, defaultValue: null`이지만 생략 시 `HTTP 400`을 반환한다. 따라서 `hasDefaultValue == True`이더라도 `defaultValue is None`인 일반/커스텀 필드는 dry-run에서 필수 검증을 건너뛸 수 없다.
4. **안전한 HTML 부분 수정(Surgical Edit) 실증 (`RND-2534`)**
   - `GET ?fields=description,updated`로 raw HTML 백업 → 정확한 문자열 치환(각 `old`가 본문 내 정확히 1회만 등장하는지 검증) → 쓰기 직전 `updated` 값 일치 재확인 → `PUT {"fields": {"description": html}}` → 다시 `GET`해 저장 결과가 의도한 HTML과 바이트/문자열 단위로 일치하는지 검증하는 절차가 `RND-2534`에서 HTTP 204로 안전하게 동작했다.
5. **인라인 다이어그램 첨부 필요성 (`RND-2930`)**
   - JEditor HTML 본문은 `<img src="http://jira.cubrid.com/secure/attachment/<id>/<filename>" ... />` 형태로 첨부 이미지를 인라인 삽입한다. 현재 CLI에는 다운로드(`attachment`)만 있고 업로드 기능이 없다.

---

## 1. 명명과 패키징 (Naming & Packaging)

### 1.1 분리 방식 비교

| 평가 항목 | 안 A: 별도 패키지 2개 (`cubrid-jira-org`, `cubrid-jira-com`) | **안 B (추천): 단일 패키지 + 공유 core + 서버 프로필 + 진입점 3개** | 안 C: 단일 진입점(`cubrid-jira`) + `--profile`/`--server` 플래그만 유지 |
|---|---|---|---|
| **구현 구조** | 저장소 2개(또는 제3의 `cubrid-jira-core` 포함 3개) | `cubrid-jira` 패키지 1개, `profiles.py`로 서버 차이 분리, `pyproject.toml`에 `cubrid-jira` / `cubrid-jira-org` / `cubrid-jira-com` 등록 | 기존 단일 바이너리에 `--profile` 옵션만 추가 |
| **코드 중복 / 유지보수** | HTTP 클라이언트, 401 CAPTCHA 가드, `~/.netrc`, exit code, dry-run/JSON 계약, `fields`/`cache`/`walk`가 중복되거나 3개 패키지 동기화 비용 발생 | **공유 core 1곳**에서 401/redirect/dry-run/JSON 계약 일원화. 서버별 차이는 `ServerProfile` 데이터와 렌더러(`markdown.py` / `jeditor.py`)로 격리 | 코드 중복 없음 |
| **오발송·실수 방지** | 높음 (바이너리 이름으로 서버 고정) | **높음** (`cubrid-jira-com`은 `.com` 기본/고정, `cubrid-jira-org`는 `.org` 기본/고정) | 낮음 (`--server` 누락 시 `.org`로 잘못 전송 → 404/401 CAPTCHA 위험) |
| **기존 하위 호환** | 기존 `cubrid-jira`를 폐기하거나 별칭으로 유지해야 해 혼선 발생 | **100% 무손상 호환**: `cubrid-jira`는 기존 그대로 `.org` 기본 + `--server` 지원 유지 | 100% 호환 |
| **설치 / 배포 / 테스트** | `uv tool install` 2~3회, CI/테스트 매트릭스 분산 | `uv tool install` **1회**로 3개 명령 동시 설치, 단일 `pytest` 스위트 및 `test_layering.py` 적용 | 설치 1회 |

### 1.2 추천안: 안 B (단일 패키지 내 공유 core + 서버 프로필 + 3개 진입점)

`pyproject.toml` `[project.scripts]`를 다음과 같이 구성한다.

```toml
[project.scripts]
cubrid-jira = "cubrid_jira.cli:main"          # 기존 호환 진입점 (기본 org, --server/--profile로 전환 허용)
cubrid-jira-org = "cubrid_jira.cli:main_org"  # jira.cubrid.org 전용 진입점 (org 프로필 기본/고정)
cubrid-jira-com = "cubrid_jira.cli:main_com"  # jira.cubrid.com 전용 진입점 (com 프로필 기본/고정)
cubrid-jira-kanban = "cubrid_jira.kanban:main"
cubrid-jira-fetch = "cubrid_jira.legacy:fetch_main"
cubrid-jira-search = "cubrid_jira.legacy:search_main"
```

- **왜 안 B인가**:
  1. 두 서버 모두 Jira Server 7.x REST API v2(`/rest/api/2/*`), Basic Auth + `~/.netrc`, 401 즉시 중단(CAPTCHA 잠금 방지), redirect 차단, dry-run-by-default, `--output json`, 종료 코드 규약(`0/1/2/3/4/5`)을 공유한다. 이를 별도 패키지로 쪼개면 안전 계약이 복제되어 드리프트 위험이 커진다.
  2. 반대로 단일 명령(`cubrid-jira`)만 두면 사용자가 RND 작업 중 `--server http://jira.cubrid.com`을 한 번 빼먹을 때마다 `jira.cubrid.org`에 404 또는 잘못된 자격 증명으로 401(CAPTCHA 카운트 누적)을 보낸다.
  3. `cubrid-jira-com` / `cubrid-jira-org`를 **프로필이 바인딩된 진입점**으로 분리하면, 사용자·스킬·에이전트 입장에서는 두 도구가 완전히 독립된 CLI처럼 안전하게 쓰이면서도 내부 코어와 테스트는 하나로 유지된다.

### 1.3 기존 명령·스킬 마이그레이션 경로

1. **Phase 1 (무중단 공존)**:
   - `cubrid-jira`의 기본 동작(`DEFAULT_SERVER = "https://jira.cubrid.org"`, `org` 프로필, `--server` 오버라이드 허용)은 **변경하지 않는다**.
   - 따라서 `.org`를 호출하는 기존 스킬·자동화(`pr-final-merge-handoff`, `confirmed-issue-flow`, `cubrid-pr-flow`, `cubrid-tc-health`, `daily-briefing`, `cubrid-oos-context`)는 수정 없이 100% 그대로 동작한다.
2. **Phase 2 (`.com` 도입 및 스킬 확장)**:
   - `cubrid-jira-com`으로 `RND` 읽기/쓰기/HTML 편집/첨부 업로드를 표준화하고, `cubrid-jira` 스킬(`SKILL.md`)에 `.com` / `RND` 레시피와 주의사항을 추가한다.
   - `cubrid-jira`에 `--server jira.cubrid.com`이나 `http://jira.cubrid.com/browse/RND-...` URL을 넘길 때도 자동으로 `com` 프로필이 선택되도록 하여, 기존 명령 습관도 안전하게 수용한다.
3. **Phase 3 (점진적 명시화, 선택)**:
   - 신규 `.org` 스크립트/문서에서는 `cubrid-jira-org`와 `cubrid-jira`를 대칭 별칭으로 안내하되, 기존 호출처에 `cubrid-jira` → `cubrid-jira-org` 강제 치환은 요구하지 않는다.

---

## 2. 서버 프로필 (`profiles.py`, `server.py`, `cache.py`, `auth.py`, `defaults.py`)

신규 순수 모듈 `src/cubrid_jira/profiles.py`(네트워크/`subprocess` import 금지)에 `ServerProfile` dataclass를 도입한다.

### 2.1 `ServerProfile` 정의 및 서버별 기본값

| 속성 | `org` 프로필 (`jira.cubrid.org`) | `com` 프로필 (`jira.cubrid.com`) | `custom` (기타 `--server`) |
|---|---|---|---|
| `name` | `"org"` | `"com"` | `"custom"` |
| `base_url` | `"https://jira.cubrid.org"` | `"http://jira.cubrid.com"` | 정규화된 URL |
| `default_scheme` | `"https"` | **`"http"`** (HTTPS 자동 승격 금지) | 스킴 필수 |
| `allow_anonymous_read` | `True` (공개 프로젝트) | `False` (읽기 전 자격 증명 사전 확인 권장) | `True` (기본, 401 시 fail-fast) |
| `read_body_mode` | `"wiki"` | **`"jeditor_auto"`** (`je_html`/`je_wiki` 필드별 판별) | `"wiki"` (또는 `--body-format`) |
| `default_write_format` | `"jira"` (Wiki Markup) | **`"html"`** (JEditor HTML) | `"jira"` |
| `inline_markup_guard` | `True` (`spacing.py` 활성) | `False` (`html`일 때 비활성; `--from jira`일 때만 활성) | `"jira"`일 때만 `True` |
| `cache_namespace` | `None` (flat, 기존 호환) | `"jira.cubrid.com"` | `<hostname>` |
| `issuetype_aliases` | `{}` | `{"sub-task": "부작업", "task": "작업", "bug": "버그", "story": "이야기", "epic": "큰틀"}` (양방향) | `{}` |
| `project_policies` | `CBRD` 규칙 활성 (`Correct Error` `Affects Version/s`, `Affects Later Versions`, `Planned Version(s)` 금지, `Check in fix` Fix Version, `11.5→guava`) | **없음** (`CBRD` 규칙 비활성 — `.com`으로 누수 차단) | 없음 |
| `priority_on_create_screen` | `CBRD`: `False` (후속 `PUT`), `createmeta`로 동적 판단 | `createmeta` 동적 판단 (`RND`: `True`, `POST`에 포함) | `createmeta` 동적 판단 |
| `link_types` | `("Blocks", "Cloners", "Duplicate", "Relates")` | `("Blocks", "Cloners", "Duplicate", "Relates", "Git Code Review", "Problem/Incident")` + `/issueLinkType` 확장 가능 | `/issueLinkType` 동적 조회 또는 기본 집합 |
| `createmeta_required` | `True` (dry-run 검증) | `True` (dry-run 검증) | `True` |
| `kanban_supported` | `True` (`cubrid-jira-kanban` 지원) | **`False`** (`.org` 전용 유지) | `False` |
| `convert_wizard_supported` | `True` (`convert-*`, `reparent`) | **`False`** (Phase 2로 연기, Phase 1은 fail-closed 차단) | `False` |

> **설계 원칙**: 현재 `cli.py`에 전역 상수로 박혀 있는 `CBRD` 전용 규칙(`AFFECTS_VERSION_REQUIRED_PROJECTS`, `PLANNED_VERSION_FIELD_ID`, `FIX_VERSION_REQUIRED_TRANSITIONS` 등)은 `org` 프로필 스코프 안으로 이동한다. 다른 서버(`com`)에 `customfield_210441`이나 `11.5 -> guava` 변환이 잘못 적용되는 일을 원천 차단한다.

### 2.2 `--server` 정규화 및 프로필 해석 (`server.py`)

`select_server()` / `normalize_server()`를 다음 순서로 동작하게 개선한다.

1. **알려진 호스트/별칭 단축 표기 정규화**:
   - `--server org` 또는 `--server jira.cubrid.org` → `"https://jira.cubrid.org"`
   - `--server com` 또는 `--server jira.cubrid.com` → `"http://jira.cubrid.com"` (후행 `/` 제거, **평문 HTTP 유지**)
   - `--profile org|com` 옵션도 제공(선택): `--server`와 충돌 시 에러.
2. **스킴 없는 미지의 호스트 처리 (`#65` 수정)**:
   - `http://` 또는 `https://`가 없고 알려진 단축 호스트도 아닌 값(예: `--server example.com`)은 `cache.py`까지 내려가지 않고 CLI 진입부에서 친절한 에러 메시지를 `stderr`로 출력하고 **exit code 2**로 즉시 종료한다(예: `"Error: --server must include http:// or https:// (got 'example.com'); known shortcuts: jira.cubrid.org, jira.cubrid.com."`).
3. **전용 진입점(`cubrid-jira-org`, `cubrid-jira-com`)의 서버 고정 규칙**:
   - `cubrid-jira-com`에서 `https://jira.cubrid.org/browse/CBRD-123` URL을 주거나 `--server jira.cubrid.org`를 주면 서버 충돌 에러(exit 2)로 중단한다(실수로 반대 서버에 쓰는 사고 차단).
   - `cubrid-jira` 기본 진입점은 기존처럼 `--server` 및 browse URL을 통한 양쪽 서버 전환을 모두 허용하며, 최종 선택된 URL의 hostname으로 프로필(`org`/`com`/`custom`)을 자동 매핑한다.
4. **이슈 키 접두사 안전 경고 (확정)**:
   - `cubrid-jira-com`에서 `CBRD-*` 키를 다루거나 `cubrid-jira-org`에서 `RND-*` 키를 다룰 때, 해당 키 접두사가 반대 서버의 대표 프로젝트라면 `stderr`에 경고를 출력한 뒤 진행을 계속한다(잘못된 서버 지정 `--server`/URL은 exit 2로 즉시 거부).
5. **Phase 1 비지원 명령의 fail-closed 처리 (확정)**:
   - `cubrid-jira-kanban`은 `jira.cubrid.org` 전용으로 유지한다(`RND`/`.com` 미지원).
   - `convert-to-issue` / `convert-to-subtask` / `reparent`를 `com` 프로필 대상으로 호출하면 미검증 위저드 폼을 스크래핑하지 않도록 Phase 1에서는 즉시 에러(`"Error: convert/reparent is not yet supported on jira.cubrid.com."`, exit 1)로 중단한다(Phase 2에서 지원).

### 2.3 캐시 네임스페이스 (`cache.py`)

기존 `cache.py`의 호스트 기반 네임스페이스를 유지하면서 `createmeta` 캐시와 surgical edit 백업 경로를 추가한다.

```text
~/.local/share/cubrid-jira/
├── issues/
│   ├── CBRD-27984.md                    # org 기본 (flat, 하위 호환 유지)
│   ├── field-map.json                   # org customfield 맵
│   ├── createmeta-CBRD.json             # org createmeta 캐시 (신규)
│   ├── backups/                         # org surgical edit raw 백업 (신규)
│   └── jira.cubrid.com/                 # com 네임스페이스
│       ├── RND-2534.md
│       ├── field-map.json
│       ├── createmeta-RND.json          # com createmeta 캐시 (신규)
│       └── backups/
│           └── RND-2534-20261208T095816Z-description.raw
└── attachments/
    ├── CBRD-27984/...
    └── jira.cubrid.com/
        └── RND-2930/...
```

- `$CUBRID_JIRA_DIR`이 설정된 경우에도 동일하게 `<dir>/<namespace>/...` 구조가 적용되어 테스트 격리가 유지된다.

### 2.4 인증 및 401 CAPTCHA 가드 (`auth.py`)

- `jira.cubrid.org`와 `jira.cubrid.com`은 계정이 다를 수 있고, `CUBRID_JIRA_USER`/`CUBRID_JIRA_PASSWORD`가 셸에 export되어 있으면 현재는 모든 서버에 동일 자격 증명이 전송되어 `.com`에서 401 CAPTCHA 잠금을 유발할 수 있다.
- 개선안 (확정):
  1. 프로필별 전용 환경 변수 추가: `CUBRID_JIRA_COM_USER` / `CUBRID_JIRA_COM_PASSWORD`, `CUBRID_JIRA_ORG_USER` / `CUBRID_JIRA_ORG_PASSWORD`.
  2. `~/.netrc`의 `machine jira.cubrid.com` / `machine jira.cubrid.org` 호스트별 조회 유지.
  3. **`.com`에서의 범용 환경 변수 무시 (교차 서버 401 CAPTCHA 방지)**: `com` 프로필에서는 `CUBRID_JIRA_COM_USER`/`CUBRID_JIRA_COM_PASSWORD` → `~/.netrc` (`machine jira.cubrid.com`) 순으로만 조회하고, `.org`용으로 export해 둔 범용 `CUBRID_JIRA_USER`/`CUBRID_JIRA_PASSWORD`는 기본적으로 무시한다(`CUBRID_JIRA_ALLOW_GLOBAL_ENV=1`을 명시한 경우에만 허용). 반면 `org` 프로필은 기존 하위 호환을 위해 `CUBRID_JIRA_ORG_*` → `CUBRID_JIRA_*` → `~/.netrc` 순서를 유지한다.
  4. `com` 프로필은 `allow_anonymous_read=False`이므로 `search`/`jql`/`attachment` 등 읽기 명령에서도 자격 증명이 없으면 익명 요청을 보내지 않고 즉시 안내 후 종료(exit 1)한다. (익명 GET → 401/빈 결과 혼선 방지)

### 2.5 사용자 프로젝트 기본값 설정 (`defaults.py`, `defaults.toml`, 확정)

`RND`처럼 프로젝트별로 고정 요구 필드(`customfield_10012=None`, `components=["UNCLASSIFIED"]` 등)가 반복되는 경우를 위해 선택적 사용자 설정 파일을 지원한다.

- **모듈**: `src/cubrid_jira/defaults.py` (Python 3.14 표준 라이브러리 `tomllib` 사용, pure 모듈 — `urllib`/`subprocess` 금지).
- **경로 우선순위**: `$CUBRID_JIRA_DEFAULTS` → `~/.config/cubrid-jira/defaults.toml`. 파일이 없으면 빈 기본값으로 동작하며, TOML 문법 오류나 스키마 오류는 `stderr` 안내와 함께 exit 1로 종료한다.
- **설정 스키마**:
  ```toml
  [profiles.com.projects.RND.create]
  components = ["UNCLASSIFIED"]
  labels = []
  fields = { customfield_10012 = "None" }
  ```
- **적용 및 안전 규칙**:
  1. **CLI 우선**: 명시적으로 전달한 CLI 플래그가 항상 `defaults.toml`을 필드 단위로 덮어쓴다(예: `--component CAS`를 주면 `defaults.toml`의 `components` 대신 `["CAS"]` 사용; `--field`도 키 단위로 덮어씀).
  2. **1회성 비활성화**: `--no-defaults` 플래그를 주면 해당 실행에서는 `defaults.toml`을 읽지 않는다.
  3. **정책 가드 우선**: `defaults.toml`로 정책 금지 필드(예: `org`/`CBRD`의 `Planned Version(s)` / `customfield_210441`)를 우회할 수 없다. 병합 직후 기존 정책 검증을 그대로 통과해야 한다.
  4. **Dry-run 투명성**: 기본값이 1개라도 적용되면 `stderr`에 `Note: applied default from defaults.toml: ...`을 출력하고, `--output json` 결과에 `"defaults_applied": [...]`를 포함한다.
  5. **`createmeta` 검증 순서**: CLI 인자와 `defaults.toml`을 병합한 최종 payload를 기준으로 `createmeta` 필수 필드 검사를 수행하므로, 기본값으로도 채워지지 않은 필수 필드는 dry-run에서 여전히 실패(exit 1)한다.

---

## 3. 본문 형식 & Surgical Edit (`jeditor.py`, `patch.py`, `markdown.py`, `cli.py`)

### 3.1 HTML 읽기 (`search` & 캐시 렌더링)

`fetch_issue()`는 이미 `?expand=renderedFields`를 요청하고 있으므로 추가 HTTP 왕복 없이 본문과 댓글 각각의 렌더러 형식을 정확히 판별할 수 있다.

1. **필드/댓글 단위 형식 판별 (`detect_body_format`)**:
   - 대상: `fields.description`과 `renderedFields.description` (및 각 `comment.comments[i].body`와 `renderedFields.comment.comments[i].body`).
   - 판별 우선순위:
     1. `renderedFields` 값에 `je_rdata_container` + `je_html` 클래스가 있으면 → **`html`** (`RND-2534`, `RND-2930`)
     2. `renderedFields` 값에 `je_rdata_container` + `je_wiki` 클래스가 있으면 → **`jira`** (`RND-2931`)
     3. `renderedFields`가 없거나 JEditor 래퍼가 없을 때: `profile.read_body_mode == "jeditor_auto"`이면 블록 HTML 태그 휴리스틱(`<p>`, `<h1..6>`, `<ul>`, `<ol>`, `<table>`, `<pre`, `<blockquote>`, `<div`)으로 `html` vs `jira` 판별, `wiki` 프로필이면 `jira`.
   - **핵심 효과**: `RND-2930`(HTML)과 `RND-2931`(Wiki)이 같은 프로젝트에 공존해도 각각 올바른 변환기를 타며, 하나의 이슈 안에서 본문은 HTML이고 댓글은 Wiki인 경우까지 깨지지 않는다.

2. **HTML → 읽기용 Markdown 변환 (`jeditor.py:html_to_markdown`)**:
   - 실제 `RND-2930` HTML로 `pandoc -f html -t gfm --wrap=none`을 테스트한 결과, 두 가지 전처리가 필요함을 확인했다.
     - **코드 블록 언어 복원**: JEditor는 `<pre class="jeCodeBlock"><code class="language-bash">...</code></pre>`를 출력한다. 그대로 pandoc에 넣으면 `<pre class="jeCodeBlock">`의 클래스가 우선되어 펜스가 ```` ``` jeCodeBlock ````로 변환된다. 전처리 단계에서 `<pre class="jeCodeBlock"><code class="language-LANG">` → `<pre class="LANG"><code>`로, 언어 없는 `<pre class="jeCodeBlock"><code>` → `<pre><code>`로 정규화한 뒤 pandoc을 실행한다. 이러면 코드 블록 내부의 `# 1.`, `# 2.` 셸 주석이 목록으로 변환되지 않고 ```` ```bash ```` 펜스 안에 원형 보존된다.
     - **이미지 래퍼 정리**: `<span class="image-wrap">...<img .../>...</span>`는 pandoc이 raw `<span>`을 남기므로 래퍼 `<span>`을 벗겨 `![alt](url)`로 깔끔히 출력한다.
   - `pandoc -f html -t gfm --wrap=none` 실패/미설치 시: `markdown.py`의 `jira_to_markdown`과 동일하게 1회 경고 후 원문(또는 경량 HTML 텍스트 폴백)을 반환해 읽기 명령 전체가 죽지 않게 한다.

3. **Raw 본문 덤프 옵션 (`search --raw-description`)**:
   - HTML 본문을 직접 확인하거나 surgical edit용 `old`/`new` 스니펫을 추출할 수 있도록 `cubrid-jira-com search KEY --raw-description` (단축 `--raw-body`) 옵션을 제공한다.
   - 변환 없이 `fields.description` 원문을 `stdout`에 그대로 출력하고, `stderr`에 `updated` 타임스탬프와 `sha256`을 표시한다(`--output json`과 함께 쓰면 `{"key", "updated", "description", "sha256", "format"}` 출력).

### 3.2 Markdown → JEditor HTML 변환 및 Raw HTML 전송

쓰기 명령(`create`, `update`, `comment`, `comment-update`)의 입력 형식 플래그를 다음과 같이 확장한다.

- `--from {markdown,html,jira}` (기본값: `markdown`)
  - `--from html`: 입력 파일의 raw HTML을 변환 없이 그대로 전송한다(`spacing.py` 검사 비활성). 사용자가 직접 작성하거나 에디터/스크립트에서 생성한 JEditor HTML을 손실 없이 올릴 때 사용한다.
  - `--from jira`: 기존처럼 Jira Wiki Markup으로 취급하고 `spacing.py` 인라인 마크업 가드를 통과시킨다(`jira.cubrid.com`에서도 `RND-2931`처럼 `je_wiki`를 쓰고 싶을 때 사용 가능).
  - `--from markdown`: 대상 프로필의 `default_write_format`(또는 명시적 `--body-format {auto,jira,html}`)에 따라 분기한다.
    - 타깃이 `jira` (`org` 기본): 기존 `markdown_to_jira_body()` + `spacing.py` 가드.
    - 타깃이 `html` (`com` 기본): 신규 `jeditor.py:markdown_to_jeditor_html()` 실행 (`spacing.py`는 건너뜀).

**`markdown_to_jeditor_html()` 파이프라인**:
1. `sanitize_markdown(md_text)`로 헤딩/목록/펜스 주변 빈 줄 정규화.
2. `pandoc -f gfm-smart -t html5 --no-highlight --wrap=none` 실행 (`-smart`로 `--`가 en-dash로 바뀌는 CLI 플래그 손상 방지).
3. JEditor 후처리:
   - `<pre class="LANG"><code>` → `<pre class="jeCodeBlock"><code class="language-LANG">`
   - `<pre><code>` → `<pre class="jeCodeBlock"><code>`
   - pandoc이 생성하는 `<h2 id="...">`의 불필요한 `id` 속성 및 `<tr class="header">`/`odd`/`even` 클래스 제거(깔끔한 JEditor HTML 유지).
   - 테이블(`<table><thead>...<tbody>...`), 인용문(`<blockquote>`), 인라인 코드(`<code>`), 링크(`<a href="...">`) 보존.
4. `lint` 서브커맨드 동작:
   - 파일 대상에서 `--from html`이거나 `--body-format html`이면 `{{ }}` Wiki 검사를 건너뛰고 `ok: true` + `"skipped: html target"`을 안내한다.
   - 이슈 대상(`lint RND-2534`)에서 필드/댓글이 `je_html`로 판별되면 `{{ }}` Wiki 검사를 건너뛰고 `je_wiki` 필드만 검사한다(오탐 방지).

### 3.3 Surgical Edit(부분 치환), `updated` 기반 충돌 감지, 쓰기 후 검증

`RND-2534`에서 검증한 안전 편집 흐름을 `update` 서브커맨드의 일급 기능으로 승격한다. (`--description-file`과 상호 배타)

#### CLI 인터페이스
```sh
# 1) JSON 패치 파일 기반 부분 수정 (멀티라인 HTML, 따옴표, < > 안전)
cubrid-jira-com update RND-2534 --replace-file patch.json
cubrid-jira-com update RND-2534 --replace-file patch.json --yes

# 2) 단일 치환 인라인 단축 플래그 (짧은 문자열용)
cubrid-jira-com update RND-2534 --replace-old "old" --replace-new "new" --yes

# 3) 외부에서 미리 읽은 시점 고정(CAS) — --description-file 전체 교체에서도 사용 가능
cubrid-jira-com update RND-2534 --description-file body.html --from html \
  --expected-updated "2026-12-08T09:58:16.000+0000" --yes
```

`patch.json` 스키마 (순차 적용):
```json
[
  {"old": "<td>old_value</td>", "new": "<td>new_value</td>"},
  {"old": "<h3>Section</h3>\n<p>A</p>", "new": "<h3>Section</h3>\n<p>B</p>"}
]
```
- **입력 인자 규칙**: `--replace-file`과 `--replace-old`/`--replace-new`는 상호 배타이며, `--description-file`과도 상호 배타다. `--replace-old`/`--replace-new`는 반드시 쌍으로 제공해야 한다.
- **부가 옵션**:
  - `--expected-updated TIMESTAMP`: 시작 시점의 `fields.updated` 기대값 강제 일치 검사.
  - `--backup-dir DIR`: raw 백업 저장 디렉터리 override (기본 `<cache>/backups/`).
  - `--no-verify`: 쓰기 후 `GET` 바이트 재검증을 명시적으로 생략할 때만 사용(기본값은 검증 **항상 활성**).
  - `--strict-verify`: 사후 검증 시 `\r\n` ↔ `\n` 개행 정규화 차이까지 실패(exit 1)로 취급한다.

#### 6단계 실행 파이프라인 (`patch.py` + `cli.py`)

```mermaid
sequenceDiagram
    autonumber
    participant CLI as cubrid-jira update (--replace-file)
    participant Patch as patch.py (pure)
    participant Jira as Jira REST v2

    CLI->>Jira: GET /issue/{KEY}?fields=description,updated
    Jira-->>CLI: raw description + base_updated
    CLI->>CLI: --expected-updated 대조 (불일치 시 중단)
    CLI->>Patch: 각 {old, new} count == 1 검증 및 순차 적용
    alt count == 0 또는 > 1
        Patch-->>CLI: PatchError -> exit 1 (PUT 미전송)
    end
    alt dry-run (--yes 없음)
        CLI-->>CLI: unified diff + base_updated + sha256 + PUT 계획 출력 (종료 0)
    else live (--yes)
        CLI->>CLI: raw HTML 백업 파일 저장 (<cache>/backups/...)
        CLI->>Jira: GET /issue/{KEY}?fields=updated (직전 CAS 재확인)
        alt live_updated != base_updated
            CLI-->>CLI: 충돌 감지 -> PUT 중단 (백업 경로 안내)
        else 일치
            CLI->>Jira: PUT /issue/{KEY} {"fields":{"description": new_html}}
            Jira-->>CLI: HTTP 204
            CLI->>Jira: GET /issue/{KEY}?fields=description,updated (사후 검증)
            CLI->>CLI: actual == new_html 바이트/문자열 비교 및 캐시 무효화
        end
    end
```

1. **초기 스냅샷 조회 (dry-run 포함)**: `GET /rest/api/2/issue/{key}?fields=description,updated`. `--expected-updated`가 주어졌고 서버 값과 다르면 즉시 **전용 충돌 종료 코드 `exit 6`**으로 중단한다(`--output json`에 `"conflict": true, "expected_updated": ..., "actual_updated": ...` 포함).
2. **엄격 치환 (`patch.py` 순수 모듈)**:
   - 빈 `old` 문자열 거부.
   - 각 치환 항목마다 현재 본문에서 `text.count(old)`를 검사한다. `0`이면 `"old snippet not found"`, `2` 이상이면 `"ambiguous match (N occurrences)"` 에러로 실패한다.
   - 치환 후 본문이 원본과 바이트 단위로 같으면 no-op으로 간주해 `PUT`을 보내지 않고 정상 종료한다(`"no changes"`).
3. **Dry-run 미리보기**:
   - `text` 모드: `base_updated`, `sha256_before`/`sha256_after`, `difflib.unified_diff` 요약, 그리고 `PUT` 요청 본문을 출력한다.
   - `--output json`: `{"dry_run": true, "base_updated": "...", "sha256_before": "...", "sha256_after": "...", "diff": "...", "requests": [...]}` 형태로 출력한다.
4. **백업 + 쓰기 직전 CAS 재확인 (`--yes`)**:
   - `PUT` 전에 원본 `description`을 `<backup_dir>/<KEY>-<UTC_TS>-description.raw`에 원자적으로 기록한다.
   - 직전 `GET /rest/api/2/issue/{key}?fields=updated`를 다시 호출해 `live_updated == base_updated`인지 확인한다(외부에서 지정한 `--expected-updated`가 있다면 그 값과 비교). 불일치 시 `PUT`을 보내지 않고 **`exit 6`**(JSON: `"conflict": true, "expected_updated": ..., "actual_updated": ...`)으로 중단하며 백업 파일 경로를 안내한다.
   - **제약 명시**: Jira REST v2는 HTTP `If-Match`/ETag 원자적 CAS 헤더를 지원하지 않으므로, 직전 재조회는 TOCTOU 창을 밀리초 단위로 줄이는 최선의 낙관적 동시성 완화 장치다. (구현 시 `docs/output-and-exit-codes.md`와 `CLAUDE.md`의 종료 코드 계약에 `6 conflict`를 반영한다.)
5. **업데이트 전송**: `PUT /rest/api/2/issue/{key}`로 `{"fields": {"description": new_html}}` (및 함께 지정된 다른 업데이트 필드) 전송.
6. **쓰기 후 검증 (`--no-verify`가 아닌 한 필수)**:
   - `GET /rest/api/2/issue/{key}?fields=description,updated`를 다시 호출한다.
   - `actual_desc == new_desc` → `verified: "exact"`, 캐시 무효화 후 `exit 0`.
   - 본문 내용이 완전히 같고 `\r\n` ↔ `\n` 개행 정규화 차이만 있는 경우 → 기본 동작은 `verified: "crlf_normalized"`로 성공 처리(`exit 0`, `stderr`에 개행 정규화 안내 출력). `--strict-verify`가 지정된 경우에만 `exit 1`로 실패 처리한다.
   - 그 외 내용 불일치 → `verified: "mismatch"`, `exit 1`, diff와 로컬 raw 백업 경로를 `stderr` 및 JSON에 보고한다(부분 완료를 성공으로 위장하지 않음).

---

## 4. `createmeta` 기반 Dry-run 검증 (`meta.py`, `cli.py`)

`failure-tracker #71`에서 확인된 두 가지 live 400 실패(로케일 이슈 유형명 `부작업` vs `Sub-task`, 프로젝트 필수 필드 `customfield_10012`·`labels` 누락)를 dry-run 단계에서 100% 사전 차단한다.

### 4.1 메타데이터 조회 및 캐시 전략

- **엔드포인트**: `GET /rest/api/2/issue/createmeta?projectKeys=<PROJ>&expand=projects.issuetypes.fields`
  - `jira.cubrid.com` (7.6.2)과 `jira.cubrid.org` (7.7.1) 모두 이 엔드포인트가 정상 동작함을 실측으로 확인했다. (향후 Jira 9+ 대응 시 404 폴백으로 `/createmeta/{project}/issuetypes` 분리 엔드포인트를 예비 경로로 둘 수 있다.)
- **캐시**: `<cache_dir>/createmeta-<PROJECT>.json`에 `fetched_at`과 함께 저장한다(기본 TTL 24시간).
  - `--refresh-meta` 플래그로 강제 재조회 허용.
  - `--no-createmeta` 플래그로 오프라인/비상 우회 허용(단, 검증 생략 경고 출력).
  - `create` dry-run은 이미 인증된 `JiraClient`를 만들며 GET은 dry-run에서도 실행하므로, 추가 `--yes` 없이도 메타데이터 검증이 동작한다.

### 4.2 이슈 유형 이름 해석 (`meta.py`)

`--type <INPUT>`을 다음 우선순위로 `createmeta`의 `issuetypes` 항목과 매핑한다.

1. **숫자 ID 정확 일치**: 예) `--type 5` → `id == "5"` (`부작업`/`Sub-task`).
2. **`createmeta`의 `name` 대소문자 무시 일치**: 예) `부작업`, `사내인프라`, `Correct Error`, `Sub-Template`.
3. **프로필 내장 로케일 별칭 일치** (양방향):
   - 예: `--type Sub-task` → `com` 프로필 별칭 `부작업`으로 매핑해 `id="5"` 해석.
   - 예: `--type 부작업` → `id="5"` 해석.
4. **불일치 시 dry-run 즉시 실패 (exit 1)**:
   - 해당 프로젝트에서 실제 허용되는 유형 목록(`id`, `name`, `subtask`)과 유사 후보(`difflib.get_close_matches`)를 출력한다.

**중요한 payload 변경**: `POST /rest/api/2/issue` 본문에는 `{"issuetype": {"name": ...}}` 대신 **`{"issuetype": {"id": resolved_id}}`**를 전송한다.
- 이유: `jira.cubrid.com` 실측 결과, `createmeta`는 `name="부작업"`을 돌려주지만 `POST`는 `"부작업"`을 거절한다. `id`로 전송하면 서버 UI 언어·계정 로케일과 무관하게 100% 수락된다. (dry-run 텍스트/JSON 출력에는 사람이 읽기 쉽도록 해석된 이름도 함께 표기한다.)
- 또한 `resolved["subtask"] == True` 여부를 기준으로 `--parent` 필수 여부를 판정한다. 따라서 `부작업`뿐 아니라 `Sub-Template`(`id="10521", subtask=True`) 같은 커스텀 부작업 유형도 `--parent` 누락을 dry-run에서 정확히 잡는다.

### 4.3 필수 필드, 허용값 및 화면(Screen) 검증

1. **필수 필드 검증 (`required == True`)**:
   - 시스템이 항상 채우거나 서버가 자동 지정하는 필드(`project`, `summary`, `issuetype`, `reporter`)는 검사 대상에서 제외한다.
   - `assignee`처럼 `required == True`이면서 `hasDefaultValue == True`인 필드는 프로젝트 설정에 따라 기본 담당자/현재 사용자로 자동 채워질 수 있으므로 `stderr` 경고로 안내한다.
   - **그 외 `required == True`이고 `defaultValue is None`인 모든 필드**(`CBRD`의 `customfield_210565` `QA Scenario`와 `RND`의 `components`, `labels`, `customfield_10012` `CUBRID`, `parent`)는 **`hasDefaultValue` 값과 무관하게** (CLI 인자 + `defaults.toml` 병합 후에도) payload에 값이 없으면 dry-run에서 실패(exit 1)시킨다.
   - **일괄 오류 보고**: 첫 필드에서 멈추지 않고 누락된 모든 필수 필드를 모아 한 번에 출력한다. 각 항목마다 필드 ID, 표시명, 스키마 타입, 대응 CLI 플래그(`--component`, `--label`, `--parent`, `--field <id>=...`), `defaults.toml` 설정 가능 여부, 그리고 `allowedValues`가 있으면 샘플(상위 10개)을 함께 안내한다.
2. **허용값 사전 검증**:
   - `createmeta` 필드에 `allowedValues`가 있는 경우(`components`, `priority`, select형 `customfield_*`, `versions`), 사용자 입력이 허용 목록에 없으면 dry-run에서 오타/후보를 제시하며 차단한다.
3. **화면(Screen) 기반 `priority` 분기**:
   - 현재 `cli.py`는 `CBRD`에서 `priority`가 create 화면에 없다는 이유로 무조건 `POST`에서 빼고 후속 `PUT`으로 보낸다.
   - `createmeta`의 해당 `issuetype.fields`에 `"priority"`가 존재하면(`RND` 등) `POST /rest/api/2/issue`에 직접 포함해 1회 요청으로 끝내고, 존재하지 않으면(`CBRD`) 기존 후속 `PUT` 경로를 유지한다.
4. **기존 `CBRD` 정책과의 결합**:
   - `org` 프로필의 `CBRD` 전용 규칙(`Correct Error`의 `Affects Version/s` 필수, `Planned Version(s)` 금지, `Affects Later Versions` 확장 검증)은 `createmeta` 검증 이후(또는 병행) 프로필 정책 레이어로 계속 적용한다.

---

## 5. 첨부 업로드와 다운로드 (`http.py`, `cli.py`)

### 5.1 다운로드 (`attachment`) 유지 및 보완

- 기존 `cubrid-jira attachment KEY [--list] [--out DIR] [--max-bytes N]`의 인터페이스·동작·출력 스키마는 **그대로 유지**한다.
- `.com` 네임스페이스 지원은 이미 `cache.py:resolve_attachment_dir()`에 구현되어 있으므로(`~/.local/share/cubrid-jira/attachments/jira.cubrid.com/<KEY>/`), `com` 프로필에서도 자동으로 분리 저장된다.
- 선택적 소규모 개선: 여러 이미지 중 특정 파일만 받을 수 있도록 `--filter GLOB` 추가를 검토할 수 있다(기존 기본값은 전체 다운로드).

### 5.2 업로드 (`attachment-upload`) 추가

기존 평면 서브커맨드 명명 규칙(`comment`, `comment-list`, `comment-update`, `comment-delete`)에 맞춰 **`attachment-upload`**를 추가한다. (기존 `attachment KEY`와 위치 인자 충돌 없이 깔끔하게 분리)

```sh
cubrid-jira-com attachment-upload RND-2930 --file diagram.png --file diagram.svg
cubrid-jira-com attachment-upload RND-2930 --file diagram.png --yes --output json
```

1. **HTTP 엔드포인트 및 전송 규격 (`http.py`)**:
   - `POST /rest/api/2/issue/{key}/attachments`
   - 필수 헤더: `X-Atlassian-Token: no-check` (Jira REST 첨부 업로드 CSRF 가드 통과 필수 헤더), `Authorization: Basic ...`, `Content-Type: multipart/form-data; boundary=...` (표준 라이브러리 `uuid`/`email` 또는 직접 multipart 빌더 사용 — 외부 의존성 0개 유지).
   - 폼 필드명: `name="file"; filename="<basename>"` (반복 `--file` 시 다중 파트 또는 순차 POST; Jira Server 7.x는 다중 `file` 파트를 단일 `POST`로 수락하며, 개별 오류 추적이 필요할 경우 1파일 1요청도 가능 — 단일 POST로 시작하되 응답 배열 매핑).
   - 안전 규칙 준수: 401 즉시 중단(exit 2, 재시도 금지), 리다이렉트 차단(`_fail_redirect`), 5xx 1회 재시도(단, 파일 스트림을 재구성할 수 있을 때만).
2. **Dry-run 검증 (`--yes` 없을 때 기본)**:
   - 로컬 파일 존재 여부, 일반 파일 여부, 읽기 권한, 파일 크기 확인.
   - `GET /rest/api/2/attachment/meta`로 서버의 `enabled` 및 `uploadLimit` 조회(`.com` 1000 MiB, `.org` 40 MiB). 초과 시 dry-run에서 차단.
   - `GET /rest/api/2/issue/{key}?fields=attachment`로 기존 첨부 파일명 목록 확인. 동일 파일명이 이미 있으면 덮어쓰지 않고 새 attachment ID가 추가됨을 `stderr` 경고로 알린다.
   - dry-run 출력에는 바이너리 본문을 덤프하지 않고 `{"method": "POST", "url": ..., "files": [{"path", "filename", "size", "mimeType", "sha256"}]}` 메타데이터만 출력한다.
3. **Live 응답 및 인라인 HTML 연계**:
   - `--output json`: `{"issue": "RND-2930", "uploaded": [{"id": "27467", "filename": "repo-architecture.png", "size": 188675, "mimeType": "image/png", "content": "http://jira.cubrid.com/secure/attachment/27467/repo-architecture.png", "img_html": "<img src=\"http://jira.cubrid.com/secure/attachment/27467/repo-architecture.png\" alt=\"repo-architecture.png\" style=\"max-width:100%; height:auto;\" />"}]}`.
   - 이미지(`image/*`)일 경우 text/JSON 출력에 JEditor용 `<img>` 스니펫을 함께 제공해, Phase 1의 명시적 2단계(`attachment-upload` → `update --from html` 또는 `--replace-file`) 워크플로에 바로 붙여넣을 수 있게 한다. (`--upload-local-images` 1단계 자동 치환은 Phase 2+ 백로그로 연기)
   - 업로드 성공 후 `invalidate(key, cache_dir)` 실행.

---

## 6. 모듈 구조, 테스트 계획(비쓰기), 영향받는 스킬·도구

### 6.1 모듈 레이아웃 및 레이어링 불변식 (`src/cubrid_jira/`)

```text
profiles.py   (신규, pure)   ServerProfile 정의 (org/com/custom), 별칭, 정책 플래그
defaults.py   (신규, pure)   defaults.toml(tomllib) 로드, CLI 우선 병합, 적용 내역 추적
meta.py       (신규, pure)   createmeta 파싱, 온디스크 TTL 캐시, 유형/필수필드/허용값 검증
patch.py      (신규, pure)   strict 문자열 치환, unified diff 생성, sha256/CRLF 비교
jeditor.py    (신규, no urllib) je_html/je_wiki 판별, HTML<->GFM(pandoc) 전/후처리
server.py     (확장, pure)   단축 호스트 정규화, 스킴 누락 validation, entry-point 충돌 검사
cache.py      (확장)         createmeta-*.json 및 backups/ 경로 해석 추가
auth.py       (확장)         프로필별 환경 변수 + ~/.netrc 조회 + 익명 읽기 허용 제어
http.py       (확장)         multipart attachment_upload + createmeta/attachment_meta GET
markdown.py   (연동)         format_issue_markdown이 profile/renderedFields 기반으로 jeditor 위임
cli.py        (확장)         main_org / main_com 진입점, surgical edit/CAS/검증, attachment-upload
```

`tests/test_layering.py`에 다음 규칙을 추가한다.
- `profiles.py`, `defaults.py`, `meta.py`, `patch.py`: `urllib` 및 `subprocess` import 금지.
- `jeditor.py`: `urllib` import 금지 (`subprocess`만 pandoc 호출용으로 허용 — `markdown.py`와 동일).
- `http.py`, `session.py`: `subprocess` import 금지 유지.

### 6.2 비쓰기(Non-mutating) 테스트 계획

실제 Jira 서버에 `POST`/`PUT`/`DELETE`를 보내는 테스트는 작성하지 않는다.

1. **오프라인 단위·모킹 통합 테스트 (`uv run pytest`, 기본 실행)**
   - `tests/test_profiles.py`: `org`/`com`/`custom` 프로필 선택, `cubrid-jira-org`/`cubrid-jira-com` 서버 고정 및 충돌 거부, `CBRD-*` on `-com` 경고, 스킴 없는 `--server jira.cubrid.com` 정규화, 미지의 bare host `--server example.com` exit 2 에러, `com` 프로필에서 `convert-*`/`reparent` fail-closed 확인.
   - `tests/test_defaults.py`: `$CUBRID_JIRA_DEFAULTS` / `~/.config/cubrid-jira/defaults.toml` 파싱, CLI 플래그 우선 덮어쓰기, `--no-defaults`, `Planned Version(s)` 정책 가드 우회 불가, dry-run `defaults_applied` 출력 및 잘못된 TOML exit 1 처리 검증.
   - `tests/test_jeditor.py`: `RND-2534`/`RND-2930`/`RND-2931` 실제 구조 기반 익명화 픽스처로 (a) `je_html` vs `je_wiki` 혼합 판별, (b) `<pre class="jeCodeBlock"><code class="language-bash">`의 `# 2.` 주석 보존 및 언어 복원, (c) `<span class="image-wrap">` 언래핑, (d) `markdown_to_jeditor_html()` 왕복 구조 검증, (e) `--from html` 패스스루 및 `lint` 스킵 검증.
   - `tests/test_patch.py`: `patch.json` 1회 매치 강제, 0회 매치/2회 이상 매치 실패, 순차 적용, 빈 `old` 거부, no-op 감지, diff 생성, CRLF 정규화 판별.
   - `tests/test_update_cas.py`: 모킹 HTTP로 6단계 파이프라인 검증 — dry-run diff 출력, `--expected-updated` 및 pre-write `updated` 재확인 불일치 시 `PUT` 미호출 + **exit 6** + `"conflict": true` JSON 확인, 백업 파일 생성 확인, CRLF 정규화 허용(`verified: "crlf_normalized"`) vs `--strict-verify` 실패, 내용 불일치 시 exit 1 + diff/백업 경로 출력 확인.
   - `tests/test_createmeta.py`: `RND`/`CBRD` `createmeta` 픽스처로 `부작업`/`Sub-task` → `id="5"` 해석, `customfield_10012`·`labels`·`components` 누락 시 dry-run exit 1, `CBRD` `QA Scenario`(`hasDefaultValue=True, defaultValue=None`) 누락 차단, `RND` `priority` inline `POST` vs `CBRD` 후속 `PUT` 분기, TTL 캐시/갱신 검증.
   - `tests/test_attachment_upload.py`: multipart/form-data 바디 생성, `X-Atlassian-Token: no-check` 헤더, `uploadLimit` 초과 dry-run 차단, 401 미재시도, redirect 차단, JSON 출력 스키마 검증.
   - `tests/test_layering.py` 및 `tests/test_docs_examples.py`: 신규 모듈 import 경계와 문서 내 `cubrid-jira-com`/`cubrid-jira-org` 명령 파싱 검증.
2. **읽기 전용 Live 스모크 테스트 (`@pytest.mark.live`, `.com` 자격 증명 없으면 skip)**
   - `GET RND-2534`, `RND-2930`, `RND-2931`: `je_html`/`je_wiki` 분기 및 `# 1.`/`# 2.` 코드 블록 보존 확인.
   - `GET createmeta?projectKeys=RND`: `id=5` 서브태스크 및 필수 필드 스키마 확인.
   - `GET attachment/meta`: `enabled=true`, `uploadLimit` 확인.
   - **금지**: `@pytest.mark.live`에서도 이슈/댓글/첨부 생성·수정·삭제 요청은 일절 금지한다.

### 6.3 영향받는 스킬 및 외부 호출처 목록

코드베이스 및 `~/.agents/skills/` 전수 검색 결과 기준:

| 분류 | 대상 | 영향 및 수정 범위 |
|---|---|---|
| **수정 필요 (`cubrid-jira` 내부 문서)** | `CLAUDE.md`, `README.md`, `docs/{setup,commands,output-and-exit-codes,recipes,agent-guide,development}.md`, `skills/cubrid-jira/SKILL.md` | `cubrid-jira-com`/`cubrid-jira-org` 진입점, 서버 프로필, `defaults.toml`, `html`/surgical edit/`--expected-updated`/종료 코드 `6`, `createmeta` dry-run, `attachment-upload`, `test_docs_examples.py` 프로그램 목록 확장 |
| **수정 필요 (`my-cubrid-skills`)** | `~/.agents/skills/cubrid-jira/SKILL.md` (및 소스 `my-cubrid-skills/cubrid-jira/SKILL.md`) | `cubrid-jira-com` preflight/읽기/쓰기/surgical edit/`attachment-upload` 절차 및 `RND` 생성 규칙 추가 |
| **경미한 안내 보완 (`my-cubrid-skills`)** | `cubrid-jira-issue-write/SKILL.md` | 본 스킬의 템플릿/OOS 서브태스크 규칙이 `jira.cubrid.org`(`CBRD`) 범위임을 명시하고 `jira.cubrid.com`(`RND`) 작업 시 `cubrid-jira-com` 사용 안내 연결 |
| **무수정 호환 (확인만)** | `cubrid-pr-merge`, `cubrid-issue-intake`, `cubrid-jira-kanban-sync`, `cubrid-jira-dup`, `cubrid-tc-health`, `cubrid-tc-health-triage`, `cubrid-tc-health-triage-comment-update`, `cubrid-ci-analyze`, `cubrid-code-review`, `cubrid-pr-create`, `cubrid-performance`, `cubrid-oos-context`, `cubrid-common`, `create-testcases` | 안 B에서 `cubrid-jira` 기본값이 `.org`로 불변 유지되므로 수정 불필요 |
| **무수정 호환 (외부 CLI/스크립트)** | `pr-final-merge-handoff`, `confirmed-issue-flow`, `daily-briefing`, `cubrid-tc-health`, `cubrid-oos-context` (`render-jira-sync.py`), `cubrid-pr-flow` | 모두 `cubrid-jira`로 `.org` 호출. 단, `cubrid-pr-flow`의 `create` dry-run 테스트는 `createmeta` GET 모킹 필요 여부를 구현 단계에서 확인 |

---

## 7. 확정된 설계 결정 (2026-12-08)

사용자 검토를 거쳐 아래 7개 결정 사항이 Phase 1 설계에 확정 반영되었다.

| # | 항목 | 확정 결정 | 핵심 동작 / 계약 |
|---|---|---|---|
| 1 | 전용 진입점 엄격도 | **서버 불일치 거부 + 프로젝트 키 경고** | `cubrid-jira-com`/`-org`에 반대 `--server`·browse URL 전달 시 exit 2 거부. 반대 대표 프로젝트 키(`CBRD-*` on `-com` 등)는 `stderr` 경고 후 진행. |
| 2 | `.com` 자격 증명 우선순위 | **전용 env → `~/.netrc` (범용 env 기본 무시)** | `com` 프로필은 `CUBRID_JIRA_COM_*` → `~/.netrc` 순. `CUBRID_JIRA_USER`/`PASSWORD`는 `.com`에서 기본 무시(`CUBRID_JIRA_ALLOW_GLOBAL_ENV=1`로만 허용)해 401 CAPTCHA 잠금 방지. |
| 3 | 낙관적 동시성(`updated`) 충돌 종료 코드 | **전용 종료 코드 `6` 신설** | `--expected-updated` 또는 직전 `updated` 재확인 불일치 시 `PUT` 미전송, exit `6` 반환 + `--output json`에 `"conflict": true, "expected_updated", "actual_updated"` 포함. |
| 4 | 사후 검증 개행(`\r\n`↔`\n`) 정규화 | **기본 허용(`crlf_normalized`) + `--strict-verify`** | 문자 동일·개행만 다른 경우 `verified: "crlf_normalized"`로 exit 0(`stderr` 안내). `--strict-verify` 지정 시 실패(exit 1). |
| 5 | 로컬 이미지 인라인 삽입 | **Phase 1: 명시적 2단계** | `attachment-upload`가 `content` URL + `img_html` 반환 → HTML 본문에 삽입 후 `create`/`update`. (`--upload-local-images`는 Phase 2+ 백로그) |
| 6 | 프로젝트별 필수 필드 기본값 | **`defaults.toml` 지원 (`~/.config/cubrid-jira/defaults.toml`)** | `defaults.py`(`tomllib`)로 프로젝트별 기본값 로드. CLI 항상 우선, `--no-defaults` 지원, 정책 가드(`Planned Version(s)` 등) 우회 불가, dry-run 시 `defaults_applied` 투명 공개. |
| 7 | `kanban` 및 `convert-*`/`reparent` `.com` 범위 | **`kanban` `.org` 전용 유지 + `convert`/`reparent` Phase 2 연기** | `cubrid-jira-kanban`은 `.org` 전용. `convert-to-issue`/`convert-to-subtask`/`reparent`는 Phase 1에서 `com` 프로필 대상 호출 시 fail-closed 에러(exit 1)로 차단하고 Phase 2에서 구현. |

### Phase 2 백로그 (Phase 1 범위 외)
- `jira.cubrid.com` Convert wizard 분석 및 `convert-to-issue` / `convert-to-subtask` / `reparent` 지원
- `create`/`update --upload-local-images` 원스텝 로컬 이미지 자동 업로드·치환 옵션
