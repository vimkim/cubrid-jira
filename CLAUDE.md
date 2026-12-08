# CLAUDE.md — agent contract for cubrid-jira

```text
canonical binary    cubrid-jira <subcommand> [args…]
                    entry points: cubrid-jira (default org) | cubrid-jira-org (pinned org) | cubrid-jira-com (pinned com)
read                search (one issue by key, cache-first) | jql (list by query, live)
                    | attachment (list/download issue attachments, live; --filter GLOB)
                    | lint (FILE: {{ }} touching a letter or digit after write conversion;
                      KEY: description + comments as stored, live; skipped for HTML bodies)
field-write         create | comment | comment-list | comment-update | comment-delete | link | unlink | transition | assign | update | attachment-upload
structural-write    convert-to-issue | convert-to-subtask | reparent  (.org only in Phase 1; refused on com exit 1)
credentials         org: CUBRID_JIRA_USER + CUBRID_JIRA_PASSWORD → ~/.netrc
                    com: CUBRID_JIRA_COM_USER + CUBRID_JIRA_COM_PASSWORD → ~/.netrc
                         (ignores global CUBRID_JIRA_* unless CUBRID_JIRA_ALLOW_GLOBAL_ENV=1)
                    (no interactive prompt; reads incl. attachment fall back to anonymous access)
cache directory     $CUBRID_JIRA_DIR  ||  ~/.local/share/cubrid-jira/issues/
                    (default server is flat; alternates use <hostname>/)
attachments dir     --out || <state>/attachments/[<alternate-host>/]<KEY>
defaults file       $CUBRID_JIRA_DEFAULTS || ~/.config/cubrid-jira/defaults.toml (skip with --no-defaults)
output (stdout)     markdown or JSON
output (stderr)     status + errors
machine-readable    add `--output json` to write subcommands, `jql`, or `lint`
                    → exactly one JSON object on stdout
exit codes          0 ok | 1 generic | 2 401 or argparse usage error | 3 403 | 4 404 | 5 400 | 6 CAS updated conflict
```

## Structural writes — convert / reparent

`PUT /rest/api/2/issue/{KEY}` with `{"fields":{"parent":{"key":"X"}}}` returns
**204 but silently no-ops** on this server's Field Configuration Scheme. The
three structural-write subcommands drive the Convert wizard instead:

```text
convert-to-issue   <KEY> [--type Task]            Sub-task -> Task (drops parent)
convert-to-subtask <KEY> --to <PARENT>            non-Sub-task -> Sub-task of PARENT
reparent           <KEY> --to <PARENT>            move a Sub-task between parents
```

- Dry-run is the default; `--yes` performs the live wizard sequence.
- `reparent` is atomic-or-loud: any failure after the first wizard POST may
  leave the issue as a Task with no parent, so the command prints a
  `!!! ATOMICITY WARNING` with a `search` check and the exact recovery command,
  then exits 1 (2 when the cause is a 401). Every such path goes through
  `_reparent_warning`; `_fetch_meta` and the wizard raise instead of calling
  `sys.exit` so the warning cannot be skipped. Do **not** silently retry.
- Issuetype IDs (Sub-task / Task) are resolved from the wizard page's
  `<select name="issuetype">` at runtime, not hard-coded.
- Cache invalidation: convert-* invalidates 2 keys (issue + the other parent),
  reparent invalidates 3 (issue + old parent + new parent).

Full background, traps, and curl-only smoke test:
`docs/reparent-subtasks-via-convert-wizard.md`.

## Inline markup guard

JIRA Server renders `{{x}}` literally when the character just outside it is a
letter or digit in any script (`{{x}}의`, `b{{x}}`, `{{x}}7`). Bold and
emphasis fail the same way only next to Hangul; `foo_bar_baz` and `a*b*c` are
identifiers that Jira leaves literal, so the fixer does not touch them.
The Markdown path passes `emphasis=False`: pandoc already writes intended bold
and emphasis as `*x*` at a word boundary or `{*}x{*}` inside a word, so a bare
`*`/`_` pair touching Hangul in its output is literal (`값\*굵게\*값`,
`사용자_이름_코드`) and only `{{ }}` is spaced. Raw `--from jira` keeps the
Hangul bold/emphasis spacing.
Writes run `spacing.normalize_jira_inline_spacing` (auto-fix), then
`spacing.check_inline_markup` (refuse, exit 1). The check uses its own regex
(`CONTACT_RE`), deliberately independent of the fixer's span matching, so a
fixer gap stops the write instead of shipping broken markup. `lint` exposes
the same detector for files and stored issue bodies. When the check fires on
real input, fix the normalizer and add the case to `tests/test_spacing.py`;
do not loosen the check.

The fixer and the detector share two helpers: `spacing.is_word_char` (a letter
or an Nd digit, not `str.isalnum`) and `spacing._prose_spans` (prose outside
`{code}`/`{noformat}`, even when a macro opens or closes mid-line). Tags pair in
order over the whole body, as Jira pairs them: the name matches in any case,
only a bare tag with the opener's exact spelling closes a block, a tag after an odd run of backslashes is text, and a tag with
no later closer opens nothing (Jira renders an empty panel and reads on), so
the text after it stays prose for the fixer and the detector. Code spans
are masked before `*bold*`/`_emphasis_` are matched. `tests/test_render_oracle.py`
checks all of this against Jira's real renderer; text inside `<tt>`/`<pre>` is
compared exactly. Add a case to `HOSTILE` in `tests/markup_cases.py` for any
new way a spacer can touch code text.

## Create priority

CBRD's create screen rejects `priority` (400 "not on the appropriate screen"),
but the edit screen allows it. `create --priority` therefore omits it from the
POST and sends `PUT /rest/api/2/issue/{key}` with only the priority right
after, before link requests (dry-run shows both). If that PUT fails, stderr
names the new key, `--output json` still emits `key` plus `priority_error`,
links are skipped, and the exit code is the PUT's HTTP-mapped code.

## Create links

Link POSTs run in order (relates, then blocks). The first failure stops the
command: no later link, no retry, no cache refresh. stderr names the new key,
the created links, and a `cubrid-jira link <KEY> --type T --to OTHER --yes`
repair command per unsent link (failed one included). `--output json` keeps
`key`/`id`/`self`/`url` and adds `link_error`, `links_created`, `links_unsent`
(lists of `{"type", "to"}`); exit is the failed request's HTTP-mapped code.
Priority and link failures share `_exit_after_partial_create` in `cli.py`;
a priority failure lists all requested links as unsent.

## Profiles, `jira.cubrid.com`, and `createmeta`

- `profiles.py` defines `ORG_PROFILE` (`https://jira.cubrid.org`, `jira` body format, flat cache) and `COM_PROFILE` (`http://jira.cubrid.com`, `jeditor_html` body format, `jira.cubrid.com` cache namespace, `issuetype_aliases`). Pinned binaries (`cubrid-jira-org`, `cubrid-jira-com`) reject a conflicting `--server` or browse URL with exit `2` and warn on `stderr` for an opposing project key.
- `defaults.py` loads `[servers.<profile>]` from `defaults.toml` (`$CUBRID_JIRA_DEFAULTS` or `~/.config/cubrid-jira/defaults.toml`); CLI flags override defaults, policy flags (`--yes`, `--no-createmeta`, `--server`, `--no-verify`, etc.) are blocked from defaults, and `--no-defaults` disables loading.
- `jeditor.py` converts JEditor HTML ↔ Markdown cleanly (preserving `RND-2931`-style `je_wiki` coexistence). `update` supports `--from html` / `--body-format html`, surgical replacements (`--replace-file`, `--replace-old` + `--replace-new`) with CAS `--expected-updated` (exit `6` on mismatch), raw pre-write `--backup-dir`, and post-write verification (`verified: "crlf_normalized"` passes with a note unless `--strict-verify`).
- `meta.py` validates `create` payloads against cached `createmeta` (`--refresh-meta`, `--no-createmeta`), resolves localized issuetype names (e.g. `부작업` → id `5`), checks required fields before dry-run/live `POST`, and sends `priority` inline on `create` when present on the project's create screen.
- `attachment-upload` checks `/rest/api/2/attachment/meta` (`enabled`, `uploadLimit`), uploads multipart files with `X-Atlassian-Token: no-check`, and returns `img_html` for `image/*` files.

## Transition resolutions

`transition` fetches `…/transitions?expand=transitions.fields`. If the chosen
transition carries a `resolution` field, `--resolution NAME` is **mandatory**
(case-insensitive match on `allowedValues`, sent by id as
`fields.resolution`), because JIRA otherwise applies the screen default
(`Fixed`) silently and the resolution cannot be edited in place afterwards
(`editmeta` omits it). A missing/unknown name, or `--resolution` on a
transition without the field, exits 1 listing the allowed names — in dry-run
too. Dry-run/live JSON add `"resolution": {"id", "name"}`. List-mode JSON
(no `--to`) drops each transition's bulky `fields` and instead gives a
transition that carries one `"resolution": {"required": bool, "allowed": [names]}`;
`to` is cut to `{id, name}`.

## CRITICAL write-safety rules

- **All writes are dry-run by default.** `--yes` is required to actually send. Treat the absence of `--yes` as a no-op.
- **On HTTP 401, never retry.** Jira Server locks accounts and triggers a CAPTCHA after a few failed basic-auth attempts. The client exits 2 immediately; any retry loop in user code is a footgun. Reset the CAPTCHA via the web UI before re-running.

## Module layout (`src/cubrid_jira/`)

```text
cli.py        parent argparse + dispatch + payload builders
profiles.py   ServerProfile registry (org/com), pinned entry-point & project-prefix checks; pure
defaults.py   TOML defaults loader ($CUBRID_JIRA_DEFAULTS / defaults.toml); pure
meta.py       createmeta parsing, issuetype alias resolution, required-field validation; pure
patch.py      exact single-match substring replacements + CAS/CRLF verification helpers; pure
http.py       JiraClient (basic-auth, multipart upload, dry-run, retries) + fetch_issue / search_issues / download_file (GET, auth when creds resolve, else anon; 401 fails fast → exit 2)
session.py    SessionClient — JSESSIONID cookies + X-Atlassian-Token for wizard POSTs
wizard.py     pure HTML parsing + form-payload builders for the Convert wizard
markdown.py   Jira-wiki + JEditor-HTML → markdown rendering; pure
jeditor.py    HTML ↔ Markdown rendering/conversion + JEditor markup helpers; pure
walk.py       recursive related-issue traversal + save_issue cache write
auth.py       env (server-scoped on com) → netrc → error credential resolution
cache.py      cache dir resolve + prefix-safe invalidation + createmeta cache
server.py     server default + normalization (bare jira.cubrid.com → http://) + browse-URL inference
legacy.py     deprecation shims for cubrid-jira-search / cubrid-jira-fetch
```

Layering invariants (enforced by `tests/test_layering.py`):

- `markdown.py`, `jeditor.py`, `wizard.py`, `fields.py`, `profiles.py`, `defaults.py`, `patch.py`, and `meta.py` do **not** import `urllib` — rendering, parsing, and planning are pure (`fields`, `profiles`, `defaults`, `patch`, `meta` also never import `subprocess`).
- `http.py`    does **not** import `subprocess` — no pandoc/process spawning.
- `session.py` does **not** import `subprocess` — same rule as http.py.
- `walk.py` is the only *library* module allowed to mix the HTTP and markdown
  layers; `cli.py` is the composition root and may wire any layers together
  (e.g. `jql` calls `http.search_issues` then `markdown.format_search_results_markdown`).

The legacy import path `cubrid_jira_fetcher` re-exports `cubrid_jira` and emits a `DeprecationWarning`; do not write new code against it.

## Tests

```sh
uv run pytest              # unit + mocked integration (a few seconds)
uv run pytest -m live      # also hits real jira.cubrid.org and jira.cubrid.com (read-only)
```

## User docs

`README.md` is the landing page. User-facing behavior lives in `docs/`:
`commands.md` (flags, behavior, cache effects), `output-and-exit-codes.md`
(JSON shapes, exit codes), `setup.md` (install, credentials, servers, paths),
`recipes.md`, and `agent-guide.md` (the contract for agents that call the CLI
from other repositories). When a change alters what a user or a calling agent
sees, update the matching page in the same commit.
`tests/test_docs_examples.py` fails when a documented command stops parsing.

## Agent skills

### Issue tracker

Track CLI development issues and specs in GitHub Issues for `vimkim/cubrid-jira`. Before creating or fetching tickets, read `docs/agents/issue-tracker.md`.

### Triage labels

Before assigning triage roles or publishing agent-ready tickets, read `docs/agents/triage-labels.md` for the label mapping.

### Domain docs

Use a single domain context: root `GLOSSARY.md` and `docs/adr/`. Before exploring code, read `docs/agents/domain.md` for document and vocabulary rules.
