<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./assets/readme/hero-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="./assets/readme/hero-light.svg">
    <img src="./assets/readme/hero-light.svg" width="100%" alt="cubrid-jira: CUBRID JIRA 이슈를 마크다운으로 읽고, --yes를 붙이기 전까지 모든 쓰기를 드라이런으로 미리 확인하는 CLI">
  </picture>
</p>

<p align="center"><a href="./README.md">English</a> · <strong>한국어</strong></p>

`cubrid-jira`는 CUBRID의 JIRA 서버(`jira.cubrid.org`, 필요 시 `jira.cubrid.com`)를 다루는 명령줄 클라이언트입니다. 이슈를 사람, 스크립트, AI 에이전트가 읽기 좋은 마크다운으로 출력하며, `--yes`를 붙이기 전까지 모든 쓰기 요청을 실제로 보내지 않고 미리 출력합니다.

## 동작 방식

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./assets/readme/how-it-works-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="./assets/readme/how-it-works-light.svg">
    <img src="./assets/readme/how-it-works-light.svg" width="100%" alt="CLI 진입, 서버 프로파일 및 인증 해석, pandoc 변환과 마크업 검사, 드라이런 게이트, 실패 즉시 종료 HTTP 처리로 이어지는 워크플로우 다이어그램">
  </picture>
</p>

명령이 실행되면 대상 서버 프로파일(`org` 또는 `com`)을 선택하고, 필요할 때 환경 변수나 `~/.netrc`에서 자격증명을 읽습니다. 쓰기 작업은 `pandoc`으로 마크다운을 Jira 위키 마크업(`.org`) 또는 JEditor HTML(`.com`)로 변환합니다. `.org`에서는 인라인 마크업 검사가 깨진 `{{ }}`나 `{~}` 구간을 차단하고, `--yes`가 없으면 `JiraClient`가 마스킹된 요청 계획만 출력하고 멈춥니다. 리다이렉트가 발생하거나 첫 HTTP 401 응답이 돌아오면 재시도하지 않고 종료 코드 2로 멈춰 계정이 CAPTCHA로 잠기지 않게 막습니다.

## 빠른 시작

Python 3.14 이상, `jira` 형식을 지원하는 [pandoc](https://pandoc.org/) 2.19 이상, [uv](https://github.com/astral-sh/uv)가 필요합니다. `pipx install`로도 설치할 수 있습니다.

```sh
uv tool install git+https://github.com/vimkim/cubrid-jira.git
cubrid-jira search CBRD-27984 --no-recurse
```

`jira.cubrid.org`의 공개 프로젝트는 로그인 없이 읽을 수 있습니다. 저장소 체크아웃 안에서는 `just --choose`로 프로젝트 레시피를 고를 수 있습니다.

```console
$ cubrid-jira search CBRD-27984 --no-recurse
# [CBRD-27984] Zero-length BIT/VARBIT bind value is stored as NULL

<https://jira.cubrid.org/browse/CBRD-27984>

## Metadata

| Field | Value |
|---|---|
| Status | Open |
| Priority | Minor |
| Type | Correct Error |
...
```

마크다운 본문은 stdout으로, 진행 상황은 stderr로 분리되어 출력되므로 파이프로 넘기거나 파일로 저장하기 쉽습니다. JQL 결과를 JSON으로 조회하는 예시는 다음과 같습니다.

```console
$ cubrid-jira jql 'project = CBRD AND component = "Broker/CAS" ORDER BY created DESC' \
    --max 3 --output json | jq -r '.issues[] | .key + "  " + .fields.summary'
CBRD-27984  Zero-length BIT/VARBIT bind value is stored as NULL
CBRD-27863  CAS login fetches the INFORMATION_SCHEMA user from the server every time
CBRD-27786  prepare 의미 오류의 실행 시점 지연(unprepared fallback)을 바인딩 값이 있어야 컴파일되는 문장으로 한정
```

쓰기 작업은 드라이런 미리보기라도 자격증명이 필요합니다.

```sh
export CUBRID_JIRA_USER=your-jira-username
export CUBRID_JIRA_PASSWORD=your-jira-password
echo 'Reproduced on `develop` with **CCI 11.4**.' > note.md
```

```console
$ cubrid-jira comment CBRD-27984 --body-file note.md
# DRY RUN — no request sent. Add --yes to perform the live write.
POST https://jira.cubrid.org/rest/api/2/issue/CBRD-27984/comment
  Authorization: Basic <base64(your-jira-username:***)>
  Content-Type: application/json
  Accept: application/json
Body:
{
  "body": "Reproduced on {{develop}} with *CCI 11.4*.\n"
}
```

실제로 변경할 이슈에 보낼 때만 `--yes`를 추가하세요.

```sh
cubrid-jira comment CBRD-XXXXX --body-file note.md --yes
```

## 주요 기능

| 하고 싶은 작업 | 실행 명령 |
|---|---|
| 이슈를 마크다운으로 읽기 | `cubrid-jira search CBRD-27984` 또는 `cubrid-jira-com search RND-2534` |
| JQL 조건에 맞는 이슈 목록 조회 | `cubrid-jira jql "project = CBRD AND status = Open"` |
| 첨부파일 목록 조회, 다운로드, 업로드 | `cubrid-jira attachment CBRD-27984 --list` 또는 `cubrid-jira-com attachment-upload RND-XXXXX --file diagram.png` |
| 상태별 내 오픈 티켓 확인(`.org`) | `cubrid-jira-kanban` |
| 생성, 댓글, 연결, 담당자 지정, 수정, 상태 전환 | `cubrid-jira create`, `comment`, `link`, `assign`, `update`, `transition` |
| 두 이슈 사이 링크 삭제 | `cubrid-jira unlink CBRD-XXXXX --to CBRD-YYYYY --type Relates` |
| 하위 작업의 상위 이슈 변경 | `cubrid-jira reparent CBRD-XXXXX --to CBRD-YYYYY` |
| 영문자·숫자와 붙은 `{{code}}` 마크업 점검 | `cubrid-jira lint CBRD-27984` 또는 `cubrid-jira lint report.md` |

모든 명령과 플래그는 [명령 레퍼런스](docs/commands.md)에 정리되어 있습니다. pandoc 버전, 자격증명, 두 번째 서버, 캐시 경로는 [설치 및 설정 가이드](docs/setup.md)를 참고하세요.

## 안전 기본값

- **기본 드라이런:** `--yes`가 없으면 모든 쓰기 명령은 HTTP 메서드, URL, 마스킹된 헤더, 본문만 출력합니다. `--output json`을 붙이면 계획을 단일 JSON 객체로 확인할 수 있습니다.
- **HTTP 401 무재시도:** JIRA Server는 로그인 실패가 반복되면 계정에 CAPTCHA를 걸어 잠급니다. `cubrid-jira`는 첫 HTTP 401에서 바로 종료 코드 2로 끝나며 재시도하지 않습니다.
- **스트림 분리와 명확한 종료 코드:** 결과는 stdout으로, 진행 메시지와 오류는 stderr로 출력합니다. 종료 코드 2, 3, 4, 5, 6은 각각 HTTP 401(또는 사용법 오류), 403, 404, 400, CAS `updated` 충돌을 뜻합니다.
- **부분 실패 복구 안내:** `create`로 이슈를 만들었지만 링크 요청이 실패하면 stderr에 새 이슈 키와 마무리용 `link` 명령을 출력합니다.
- **하위 작업 상위 변경 우회:** `jira.cubrid.org`는 REST로 하위 작업의 상위 이슈를 바꿔도 성공을 반환한 채 실제로 바꾸지 않습니다. `reparent`는 대신 웹 UI의 Convert 마법사를 실행합니다.
- **인라인 마크업 보호:** `pandoc`으로 본문을 Jira 위키 마크업으로 변환한 뒤, 영문자·숫자와 맞닿은 `{{ }}`(및 한글과 맞닿은 굵게/기울임) 간격을 보정합니다. 여전히 맞닿아 있거나 `{~}` 아래첨자 흔적이 남은 본문은 업로드를 거부하며, `{code}`가 들어 있는 코드 블록을 지키고 열이 밀릴 수 있는 단순 마크다운 표도 거부합니다.

종료 코드와 JSON 형식은 [출력 및 종료 코드](docs/output-and-exit-codes.md)에 있습니다.

## 두 JIRA 서버

기본 서버는 `CBRD`를 호스팅하는 `jira.cubrid.org`(HTTPS, `cubrid-jira` 또는 `cubrid-jira-org`)입니다. `RND` 이슈는 `jira.cubrid.com`(HTTP, JEditor HTML)에 있으며, `cubrid-jira-com`이나 `--server`로 선택합니다.

```sh
cubrid-jira-com search RND-2534 --no-recurse
cubrid-jira search RND-2534 --server http://jira.cubrid.com
```

`RND` 이슈는 계정 없이 볼 수 없으므로 `CUBRID_JIRA_COM_USER`, `CUBRID_JIRA_COM_PASSWORD`를 설정하거나 `~/.netrc`에 `jira.cubrid.com` 항목을 추가하세요(`.com`에서는 전역 `CUBRID_JIRA_*` 변수를 기본으로 무시합니다). `jira.cubrid.com`은 평문 HTTP만 쓰므로 자격증명이 암호화되지 않은 채 전송됩니다. `cubrid-jira-com`은 캐시된 `createmeta` 기반 `create` 검증, HTML 부분 치환(`update --replace-file` + `--expected-updated`), `attachment-upload`도 지원합니다. 자세한 내용은 [서버 선택](docs/setup.md#pick-the-server)을 참고하세요.

## AI 에이전트 연동

[my-cubrid-skills](https://github.com/vimkim/my-cubrid-skills)의 [`cubrid-jira` 스킬](https://github.com/vimkim/my-cubrid-skills/tree/main/cubrid-jira)을 설치하면 에이전트가 이슈를 키로 읽고 검토된 마크다운을 드라이런 후 게시하도록 안내할 수 있습니다. 게시 단계에서 `cubrid-common`의 링크 검사기를 호출하므로 두 스킬을 함께 설치하세요.

```sh
npx skills add vimkim/my-cubrid-skills --skill cubrid-jira cubrid-common
```

직접 작성한 에이전트 지침에서 CLI를 쓰려면 [에이전트 가이드](docs/agent-guide.md)를 참조하세요. `--yes` 게이트, 401 규칙, 스트림 분리, 종료 코드 처리 규칙이 담겨 있습니다.

## 문서

| 문서 | 용도 |
|---|---|
| [설치 및 설정 가이드](docs/setup.md) | pandoc 설치, 자격증명 설정, 서버 선택, 캐시 경로 확인, 설정 오류 해결 |
| [명령 레퍼런스](docs/commands.md) | 모든 하위 명령, 플래그, 캐시 동작 조회 |
| [출력 및 종료 코드](docs/output-and-exit-codes.md) | JSON 출력 파싱과 스크립트 종료 코드 처리 |
| [레시피](docs/recipes.md) | 버그 등록, 댓글 수정, 이슈 해결, 하위 작업 이동 단계별 예시 |
| [에이전트 가이드](docs/agent-guide.md) | AI 에이전트에서 안전하게 실행하는 규칙 |
| [개발 가이드](docs/development.md) | 테스트 실행, `just` 레시피, 배경 메모 확인 |

## 개발 및 라이선스

```sh
git clone https://github.com/vimkim/cubrid-jira.git
cd cubrid-jira
uv sync --dev
uv run pytest
```

모듈 구조와 수정 규칙은 [`CLAUDE.md`](CLAUDE.md)에, `just` 레시피와 설계 메모는 [개발 가이드](docs/development.md)에 정리되어 있습니다. 버그와 기능 요청은 [GitHub Issues](https://github.com/vimkim/cubrid-jira/issues)에 등록해 주세요.

이 저장소에는 아직 `LICENSE` 파일이 포함되어 있지 않습니다.
