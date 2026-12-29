<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./assets/readme/hero-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="./assets/readme/hero-light.svg">
    <img src="./assets/readme/hero-light.svg" width="100%" alt="cubrid-jira: read CUBRID JIRA issues as Markdown and preview every write before adding --yes">
  </picture>
</p>

<p align="center"><strong>English</strong> · <a href="./README.ko.md">한국어</a></p>

`cubrid-jira` is a command-line client for CUBRID's JIRA Server at `jira.cubrid.org`, and for `jira.cubrid.com` when selected. It prints issues as Markdown for humans, scripts, or AI agents, and previews every write as a dry run until you add `--yes`.

## How it works

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./assets/readme/how-it-works-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="./assets/readme/how-it-works-light.svg">
    <img src="./assets/readme/how-it-works-light.svg" width="100%" alt="Workflow diagram showing CLI entry, profile and auth resolution, pandoc conversion with markup guards, dry-run gate, and fail-closed HTTP handling">
  </picture>
</p>

Each invocation resolves the target server profile (`org` or `com`) and reads credentials from environment variables or `~/.netrc` when required. For writes, `pandoc` converts Markdown to Jira wiki markup (`.org`) or JEditor HTML (`.com`), the inline markup guard rejects broken `{{ }}` or `{~}` spans on `.org`, and `JiraClient` prints a masked request plan without sending a mutation unless you pass `--yes`. Live requests fail closed on redirects and exit with code 2 on the first HTTP 401 without retrying so the server does not lock the account behind a CAPTCHA.

## Quickstart

Install Python 3.14 or later, [pandoc](https://pandoc.org/) 2.19 or later (with the `jira` format), and [uv](https://github.com/astral-sh/uv). `pipx install` works too.

```sh
uv tool install git+https://github.com/vimkim/cubrid-jira.git
cubrid-jira search CBRD-27984 --no-recurse
```

Reads need no account for public projects on `jira.cubrid.org`. In a local checkout, run `just --choose` to pick from the project recipes.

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

Markdown goes to stdout and progress goes to stderr, so you can pipe or save the output. To query issues as JSON:

```console
$ cubrid-jira jql 'project = CBRD AND component = "Broker/CAS" ORDER BY created DESC' \
    --max 3 --output json | jq -r '.issues[] | .key + "  " + .fields.summary'
CBRD-27984  Zero-length BIT/VARBIT bind value is stored as NULL
CBRD-27863  CAS login fetches the INFORMATION_SCHEMA user from the server every time
CBRD-27786  prepare 의미 오류의 실행 시점 지연(unprepared fallback)을 바인딩 값이 있어야 컴파일되는 문장으로 한정
```

Writes require credentials, even for a dry-run preview:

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

Add `--yes` when you want to send the request to an issue you intend to modify:

```sh
cubrid-jira comment CBRD-XXXXX --body-file note.md --yes
```

## What it does

| You want to | Run |
|---|---|
| Read an issue as Markdown | `cubrid-jira search CBRD-27984` or `cubrid-jira-com search RND-2534` |
| List issues that match a JQL query | `cubrid-jira jql "project = CBRD AND status = Open"` |
| List, download, or upload attachments | `cubrid-jira attachment CBRD-27984 --list` or `cubrid-jira-com attachment-upload RND-XXXXX --file diagram.png` |
| See your open tickets by status (`.org`) | `cubrid-jira-kanban` |
| Create, comment, link, assign, update, or transition | `cubrid-jira create`, `comment`, `link`, `assign`, `update`, `transition` |
| Delete a link between two issues | `cubrid-jira unlink CBRD-XXXXX --to CBRD-YYYYY --type Relates` |
| Move a sub-task to another parent | `cubrid-jira reparent CBRD-XXXXX --to CBRD-YYYYY` |
| Find `{{code}}` markup that touches a letter or digit | `cubrid-jira lint CBRD-27984` or `cubrid-jira lint report.md` |

Each command and flag is documented in the [command reference](docs/commands.md). [Set up cubrid-jira](docs/setup.md) covers pandoc versions, credentials, the second server, and cache locations.

## Safety defaults

- **Dry run by default:** Without `--yes`, every write prints its HTTP method, URL, masked headers, and body. Add `--output json` to inspect the plan as a single JSON object.
- **No retry on HTTP 401:** JIRA Server locks accounts behind a CAPTCHA after repeated failed logins. `cubrid-jira` exits with code 2 on the first HTTP 401 and never retries.
- **Clean stream separation and exit codes:** stdout carries only the result while progress and errors go to stderr. Exit codes 2, 3, 4, 5, and 6 map to HTTP 401 (or usage error), 403, 404, 400, and CAS `updated` conflicts.
- **Actionable partial failures:** If `create` makes an issue but a follow-up link fails, stderr prints the new key and the exact `link` command to finish the job.
- **Web wizard fallback for sub-task reparenting:** On `jira.cubrid.org`, setting a sub-task's parent through REST returns success without changing it. `reparent` drives the web UI's Convert wizard instead.
- **Inline markup protection:** `pandoc` converts each body to Jira wiki markup. The CLI adjusts spacing where a letter or digit touches `{{ }}` (or Hangul touches bold/emphasis), refuses bodies whose `{{ }}` markers still touch one or contain `{~}` subscript artifacts, preserves literal `{code}` blocks, and rejects simple Markdown tables whose columns could shift.

Exit codes and JSON shapes are listed in [Output and exit codes](docs/output-and-exit-codes.md).

## Two JIRA servers

`jira.cubrid.org` (HTTPS) is the default (`cubrid-jira` or `cubrid-jira-org`) and hosts `CBRD`. `RND` issues live on `jira.cubrid.com` (HTTP, JEditor HTML), selected with `cubrid-jira-com` or `--server`:

```sh
cubrid-jira-com search RND-2534 --no-recurse
cubrid-jira search RND-2534 --server http://jira.cubrid.com
```

`RND` issues require an account on `jira.cubrid.com`, so set `CUBRID_JIRA_COM_USER` and `CUBRID_JIRA_COM_PASSWORD` (or add a `jira.cubrid.com` entry to `~/.netrc`; global `CUBRID_JIRA_*` variables are ignored for `.com` by default). Note that `jira.cubrid.com` serves plain HTTP, so credentials travel unencrypted. `cubrid-jira-com` also validates `create` against cached `createmeta`, supports surgical HTML replacements (`update --replace-file` with `--expected-updated`), and supports `attachment-upload`. See [Pick the server](docs/setup.md#pick-the-server).

## AI agent integration

Install the [`cubrid-jira` agent skill](https://github.com/vimkim/my-cubrid-skills/tree/main/cubrid-jira) from [my-cubrid-skills](https://github.com/vimkim/my-cubrid-skills). It teaches an agent to read an issue by key and publish a reviewed Markdown file with a dry run first. The publish step runs a link checker from `cubrid-common`, so install both:

```sh
npx skills add vimkim/my-cubrid-skills --skill cubrid-jira cubrid-common
```

To drive the CLI from custom agent instructions, point the agent at the [agent guide](docs/agent-guide.md). It specifies the `--yes` gate, the 401 rule, stream separation, and exit code handling.

## Documentation

| Page | Read it to |
|---|---|
| [Set up cubrid-jira](docs/setup.md) | Install pandoc, add credentials, pick a server, find cached files, and fix setup errors. |
| [Command reference](docs/commands.md) | Look up every subcommand, flag, and cache effect. |
| [Output and exit codes](docs/output-and-exit-codes.md) | Parse JSON output and handle exit codes in scripts. |
| [Recipes](docs/recipes.md) | Create a bug, edit a comment, resolve an issue, move a sub-task, and more, step by step. |
| [Agent guide](docs/agent-guide.md) | Run `cubrid-jira` from an AI agent safely. |
| [Development](docs/development.md) | Run the tests, use the `just` recipes, and find the background notes. |

## Development and license

```sh
git clone https://github.com/vimkim/cubrid-jira.git
cd cubrid-jira
uv sync --dev
uv run pytest
```

[`CLAUDE.md`](CLAUDE.md) describes the module layout and change rules. [Development](docs/development.md) lists the `just` recipes and design notes. File bugs and feature requests in [GitHub Issues](https://github.com/vimkim/cubrid-jira/issues).

No `LICENSE` file is included in this repository.
