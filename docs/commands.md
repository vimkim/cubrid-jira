# Command reference

This page lists every `cubrid-jira` subcommand, its flags, and what it does to
JIRA and to the local cache. `cubrid-jira <subcommand> --help` prints the same
flags from the installed version.

Commands fall into three groups:

| Group | Subcommands | Credentials | `--yes` |
|---|---|---|---|
| Read | `search`, `jql`, `attachment`, `lint`, `comment-list`, `cubrid-jira-kanban` | Optional for `search`, `jql`, `attachment`, and `lint`. Required for the others. | Not used |
| Field write | `create`, `comment`, `comment-update`, `comment-delete`, `link`, `unlink`, `transition`, `assign`, `update`, `attachment-upload` | Required to send | Required to send |
| Structural write | `convert-to-issue`, `convert-to-subtask`, `reparent` (`.org` only in Phase 1) | Required to send | Required to send |

For output shapes and exit codes, see
[Output and exit codes](output-and-exit-codes.md). For credentials, servers,
and the cache location, see [Set up cubrid-jira](setup.md).

## Read commands

Read commands send only GET requests. `search`, `jql`, `attachment`, and `lint` attach
credentials when env vars or `~/.netrc` provide them, and fall back to
anonymous access otherwise, so public projects work without an account.
`comment-list` and `cubrid-jira-kanban` always need credentials.

### `search`

`search` prints one issue as Markdown on stdout.

```sh
cubrid-jira search CBRD-26463
cubrid-jira search https://jira.cubrid.org/browse/CBRD-26463
cubrid-jira search CBRD-26463 --no-recurse
cubrid-jira search CBRD-26463 --cache-only
cubrid-jira search RND-2851 --server http://jira.cubrid.com
cubrid-jira-com search RND-2534 --raw-description --output json
```

| Flag | Default | Meaning |
|---|---|---|
| `issue` | | An issue key or a full browse URL. A `.com` browse URL selects `jira.cubrid.com`. |
| `--no-recurse` | off | Fetch only the requested issue. By default `search` also fetches one level of related issues into the cache. |
| `--cache-only`, `--offline` | off | Print the cached Markdown without contacting JIRA. Fails if the issue is not cached. |
| `--raw-description`, `--raw-body` | off | Fetch live and print the raw stored description untouched (useful for extracting HTML snippets before surgical `update`). Does not overwrite the Markdown cache. |
| `--output {text,json}` | `text` | Output format for `--raw-description` (`json` prints `issue`, `updated`, `description`, and `server`). |
| `--force` | | Deprecated. `search` already fetches live. |
| `-d`, `--dir DIR` | see [cache](setup.md#where-files-go) | Cache directory. |
| `--server URL` | `https://jira.cubrid.org` | JIRA installation. |
| `--profile {org,com}` | inferred | Server profile (`org` or `com`). Pinned binaries (`cubrid-jira-org`, `cubrid-jira-com`) fix this automatically. |

A normal `search` fetches the issue, overwrites `<KEY>.md` in the cache, and
prints the fresh Markdown. If the fetch fails, it exits nonzero and does not
print a stale cached copy.

### `jql`

`jql` runs a JQL query and prints the matching issues as a Markdown table.

```sh
cubrid-jira jql "project = CBRD AND created >= -7d" --max 100
cubrid-jira jql "fixVersion = guava" --output json | jq '.issues[].key'
cubrid-jira jql "project = RND" --server http://jira.cubrid.com
```

| Flag | Default | Meaning |
|---|---|---|
| `JQL` | | The query string. |
| `--fields` | `summary,status,issuetype,assignee,updated` | Fields to request. `--output json` uses the list as given. The text table always adds its display columns. |
| `--max N` | `50` | `maxResults`, the page size. Must be 0 or more. |
| `--start-at N` | `0` | `startAt`, the 0-based offset of the first result. |
| `--output {text,json}` | `text` | `text` prints a Markdown table headed `N of TOTAL matching issues`. `json` prints the raw `/rest/api/2/search` response on one line. |
| `--server URL` | `https://jira.cubrid.org` | JIRA installation. |

The table columns are key (linked), status, type, assignee, updated, and
summary. The CLI escapes pipes and newlines in cell values. A malformed query
is an HTTP 400 from the server and exits with code 5, not with zero results.

### `attachment`

`attachment` downloads an issue's attachments, or lists them with `--list`.

```sh
cubrid-jira attachment CBRD-26463 --list
cubrid-jira attachment CBRD-26463 --out ./attachments
cubrid-jira attachment CBRD-26463 --max-bytes 52428800 --output json
cubrid-jira-com attachment RND-2930 --list --filter '*.png'
```

| Flag | Default | Meaning |
|---|---|---|
| `issue` | | An issue key or a full browse URL. |
| `--list` | off | Print size, MIME type, and filename for each attachment. Download nothing. |
| `--out DIR` | `<state>/attachments/<KEY>/` | Download directory. The CLI uses an explicit `--out` exactly as given. |
| `--max-bytes N` | `5242880` (5 MiB) | Skip any attachment larger than `N` bytes. The CLI counts received bytes, so a server that reports a wrong size cannot bypass the limit. Skipped files still appear in the manifest. |
| `--filter GLOB` | none | Only list or download attachments whose filename matches `GLOB`. |
| `--output {text,json}` | `text` | `text` prints one `[OK]` or `[SKIP]` line per file. `json` prints the manifest as one object. |
| `--server URL` | `https://jira.cubrid.org` | JIRA installation. |
| `--profile {org,com}` | inferred | Server profile (`org` or `com`). |

The CLI keeps only the basename of each server-supplied filename, so a name
such as `../../x` cannot write outside the download directory. When two
attachments share a name, the second one gets a `-<id>` suffix. A 401 during a
download stops the whole command with exit code 2.

### `comment-list`

`comment-list` prints the most recent comments on an issue. It always contacts
JIRA and never changes the cache.

```sh
cubrid-jira comment-list CBRD-26463 --limit 5
cubrid-jira comment-list CBRD-26463 --output json | jq -r '.comments[].id'
```

`--limit N` keeps the `N` most recent comments (default 50). In JSON output,
each comment has `id`, `author` (the display name, such as `Daehyun Kim`, not
the username), `created`, and `body`.

### `lint`

`lint` finds `{{` and `}}` markers that touch a letter or digit. JIRA Server
renders `{{name}}의`, `{{name}}s`, and `b{{name}}` as literal braces instead of
monospace. `lint` never writes.

```text
cubrid-jira lint FILE|-  [--from markdown|jira] [--fix] [--output json]
cubrid-jira lint KEY|URL [--server URL] [--output json]
```

A file target (`-` reads stdin) goes through the same conversion as a write:
pandoc for Markdown, then the inline-markup spacing fix. `lint` reports the
markers that remain after that conversion, which means a gap in the spacing fix.
Every write runs the same check and refuses to send such a body; `lint` shows it
before you try. `--fix` prints the converted Jira body on stdout and moves the
report to stderr.

```sh
cubrid-jira lint report.md
cubrid-jira lint body.jira --from jira --fix > fixed.jira
```

An issue target, a key or a browse URL, is checked as it is stored on JIRA:
the description and every comment. It always contacts JIRA. Use it to find
bodies that were uploaded before a spacing fix, or edited in the web UI.

```sh
cubrid-jira lint CBRD-28073
cubrid-jira lint CBRD-28073 --output json | jq '.problems'
```

Each problem names the line and column of the marker. For a broken comment,
stderr prints a `comment-update ... --from jira` command: upload the stored
body again unchanged, and the spacing fix repairs it. `--fix` and `--from`
apply to file targets only; with an issue target they are a usage error
(exit 2). A target that matches a key, such as `CBRD-123`, is read as a key
unless a file with that name exists.

`lint` exits 0 when it finds nothing and 1 when it finds a problem.

### `cubrid-jira-kanban`

`cubrid-jira-kanban` is a separate binary. It lists every ticket assigned to
your account, grouped by status, and leaves out `Closed` and `Resolved`. It
needs credentials because it queries `currentUser()`.

```sh
cubrid-jira-kanban
cubrid-jira-kanban --output markdown > my-active-tickets.md
cubrid-jira-kanban --output json | jq '.groups[] | {status, count}'
cubrid-jira-kanban --server http://jira.cubrid.com
```

| Flag | Default | Meaning |
|---|---|---|
| `--output {text,markdown,json}` | `text` | Terminal tables, Markdown tables, or one JSON object with `total` and `groups`. Each group has `status`, `count`, and `issues`. |
| `--page-size N` | `100` | Issues per request. The command fetches every page, so this is not a result limit. |
| `--no-color` | off | Disable terminal colors. |
| `--server URL` | `https://jira.cubrid.org` | JIRA installation. |

Groups appear in this order: `Open`, `Reopened`, `Confirmed`, `Develop`,
`Test`, `Handover`, then other statuses alphabetically. Within a group, the
most recently updated ticket comes first. Below 100 terminal columns the text
view hides the type column; below 120 terminal columns it hides the `Affects`
column. In text and Markdown views, full maintained `Affects Version/s` suffix
chains (`10.2..guava`, `11.0..guava`, `11.2..guava`, `11.3..guava`, `11.4, guava`)
compact to `<start>+` (for example `10.2+`); JSON output preserves the raw
JIRA `versions` list. If a page request fails, a ticket repeats, the
total changes, or a page comes back empty too early, the command exits nonzero
and prints no partial board.

## Write commands

Every write command is a dry run unless you pass `--yes`. A dry run prints the
resolved URL, masked headers, and JSON body of each request it would send, and
sends nothing. To send, run the same command again with `--yes`.

Write commands need credentials even for a dry run. Without them, the command
exits with code 1 and prints what to set.

The write examples below use placeholder keys such as `CBRD-XXXXX`, so that
copying one with `--yes` cannot change a real issue by accident.

All write commands accept these flags:

| Flag | Default | Meaning |
|---|---|---|
| `--yes` | off | Send the requests. Without it the command is a dry run. |
| `--dry-run` | on unless `--yes` | Print the planned requests. This is already the default. |
| `--output {text,json}` | `text` | `json` prints exactly one JSON object on stdout. |
| `--server URL` | `https://jira.cubrid.org` | JIRA installation. Use `http://jira.cubrid.com` for `RND` issues (or invoke `cubrid-jira-com`). |
| `--profile {org,com}` | inferred | Server profile (`org` or `com`). |
| `-d`, `--dir DIR` | see [cache](setup.md#where-files-go) | Cache directory to update or invalidate after the write. |

### Field writes

```text
cubrid-jira create         --project KEY --type TYPE --summary TEXT
                           [--parent KEY] [--description-file PATH]
                           [--priority NAME] [--assignee USER]
                           [--label L ...] [--component C ...]
                           [--affects-version VER ...] [--affects-later-versions]
                           [--link-relates KEY] [--link-blocks KEY]
                           [--no-defaults] [--refresh-meta] [--no-createmeta]
                           [--field FIELD=VALUE ...] [--from {markdown,html,jira}]
                           [--body-format {auto,jira,html}]
cubrid-jira comment        ISSUE --body-file PATH [--from {markdown,html,jira}] [--body-format {auto,jira,html}] [--allow-planned-version-comment]
cubrid-jira comment-update ISSUE --id COMMENT-ID --body-file PATH [--from {markdown,html,jira}] [--body-format {auto,jira,html}] [--allow-planned-version-comment]
cubrid-jira comment-delete ISSUE --id COMMENT-ID
cubrid-jira link           ISSUE --type {Blocks,Cloners,Duplicate,Relates} --to KEY
cubrid-jira unlink         ISSUE (--to KEY [--type TYPE] | --link-id ID)
cubrid-jira transition     ISSUE [--to NAME] [--resolution NAME]
                           [--affects-version VER ...] [--affects-later-versions]
                           [--fix-version VER ...]
cubrid-jira assign         ISSUE --to USER
cubrid-jira update         ISSUE [--summary TEXT] [--description-file PATH]
                           [--replace-file PATH | --replace-old STR --replace-new STR]
                           [--expected-updated TS] [--backup-dir DIR]
                           [--no-verify] [--strict-verify]
                           [--priority NAME] [--label L ...] [--component C ...]
                           [--affects-version VER ...]
                           [--affects-later-versions | --no-affects-later-versions]
                           [--fix-version VER ...]
                           [--planned-version VER ...] [--allow-planned-version]
                           [--field FIELD=VALUE ...] [--from {markdown,html,jira}]
                           [--body-format {auto,jira,html}]
cubrid-jira attachment-upload ISSUE --file PATH [--file PATH ...]
```

#### `create`

`create` creates an issue. In text mode it prints `Created <KEY>: <URL>` on
stderr. With `--output json`, the key and URL are in the JSON result on stdout.

```sh
cubrid-jira create --project CBRD --type Bug --summary "csql crashes on an empty table" \
  --description-file bug.md --priority Major --link-relates CBRD-XXXXX
cubrid-jira create --project CBRD --type "Correct Error" --summary "fix crash" \
  --affects-version guava
cubrid-jira create --project CBRD --type "Correct Error" --summary "shared bug since 10.2" \
  --affects-version 10.2 --affects-later-versions
```

- `--type Sub-task` requires `--parent KEY`. The CLI rejects a missing or
  malformed parent key before sending anything. If a `--field` also resolves
  to `parent`, its value must match `--parent`.
- `--type "Correct Error"` in `CBRD` requires `--affects-version VERSION` (or
  `Affects Version/s` via `--field`), even in dry-run mode. `APIS` and `TOOLS`
  are exempt. Pass `--affects-version guava` for `11.5` development defects
  (`11.5` automatically normalizes to `guava`).
- `--affects-later-versions` sets `Affects Later Versions` (`customfield_214134`)
  to `Yes` (`CBRD` only). Pass a starting major version from `10.2`, `11.0`,
  `11.2`, `11.3`, or `11.4` (use `10.2` for issues originating before `10.2`);
  JIRA automatically appends all later maintained versions up to `guava` on
  save (`10.1` and `11.1` are excluded). Leave it unset for `guava`-only
  defects and specific patch/backport regressions. The CLI rejects
  `--affects-later-versions` on non-`CBRD` projects or without a valid starting
  major version in dry-run mode too.
- `--priority` is sent in a follow-up `PUT` on `CBRD` (where the create screen
  rejects `priority` with HTTP 400), or included inline in the create `POST`
  when `createmeta` shows `priority` on the project's create screen (such as
  `RND`). The dry run shows the exact request sequence.
- `create` validates issue types and required fields against cached
  `createmeta` (`--refresh-meta` refreshes it; `--no-createmeta` skips it),
  resolving localized issue types (such as `부작업` → `Sub-task` id `5` on
  `jira.cubrid.com`) before sending. Use `--no-defaults` to ignore
  `defaults.toml`.
- `--link-relates` and `--link-blocks` send one link request each, in that
  order, after the priority request.
- `--priority` accepts `Blocker`, `Critical`, `Major`, `Minor`, or `Trivial`.

If the priority request or a link request fails after the issue exists, the
command stops at that request. It does not retry, it sends no later link, and
it does not refresh the cache. stderr names the new key and prints a repair
command for each request that was not sent:

```text
cubrid-jira update <KEY> --priority NAME --yes
cubrid-jira link <KEY> --type TYPE --to OTHER --yes
```

The exit code is the code of the failed request. See
[partial create](output-and-exit-codes.md#partial-create) for the JSON fields.

#### `comment`, `comment-update`, and `comment-delete`

```sh
cubrid-jira comment CBRD-XXXXX --body-file note.md
cubrid-jira comment-update CBRD-XXXXX --id 123456 --body-file note.md
cubrid-jira comment-delete CBRD-XXXXX --id 123456
```

Get a comment ID from `comment-list --output json`. `comment-update` reads the
body from stdin when `--body-file` is `-`. `comment-delete` cannot be undone. In
a live run it prints `# About to DELETE comment ...` on stderr before it sends
the request.

On `jira.cubrid.org` (`org` profile), `comment` and `comment-update` enforce a
guard when the body mentions `Planned Version`: the comment must state both the
assignment scope (for example, `트리아지 참고` / `담당자는 트리아지에서 별도 배정`
for unassigned issues, or `제가 맡아 진행할 예정` when self-assigned) and an
AI-authored marker (such as `[AI 작성]` or `(AI 작성)`). Pass
`--allow-planned-version-comment` only for human-authored comments or factual
references.

#### `link`

```sh
cubrid-jira link CBRD-XXXXX --type Relates --to CBRD-YYYYY
```

`ISSUE` becomes the inward issue and `--to` the outward issue. `--type` must be
`Blocks`, `Cloners`, `Duplicate`, or `Relates`.

#### `unlink`

```sh
cubrid-jira unlink CBRD-XXXXX --to CBRD-YYYYY --type Relates
cubrid-jira unlink CBRD-XXXXX --link-id 490846
```

`unlink` deletes exactly one issue link. It reads `ISSUE`'s links with
`GET /rest/api/2/issue/ISSUE?fields=issuelinks`, which runs in dry runs too,
and then sends `DELETE /rest/api/2/issueLink/ID`.

- Pass `--to KEY`, `--link-id ID`, or both. `--to` matches the other issue in
  either direction. `--type` keeps only links of that type name, compared
  without case. `--link-id` must be one of `ISSUE`'s links.
- If no link matches, the command exits 1 and lists `ISSUE`'s links. If more
  than one matches, for example a link in each direction or links of several
  types, it exits 1 and lists the candidates with their id, type, and
  direction. Narrow the choice with `--type` or `--link-id`. It never deletes
  more than one link.
- `direction` is seen from `ISSUE`, as `search` shows it: `outward` when
  `ISSUE` is the link's source (`ISSUE relates to KEY`), `inward` when `KEY`
  is.
- The dry run prints `Resolved link ID: ...` with the type, the direction, and
  both keys, then the `DELETE` request. A live run prints
  `# About to DELETE link ...` on stderr before it sends the request. The
  delete cannot be undone; recreate the link with `link`.

#### `transition`

```sh
cubrid-jira transition CBRD-XXXXX
cubrid-jira transition CBRD-XXXXX --to "In Progress"
cubrid-jira transition CBRD-XXXXX --to "Bug Invalid" --resolution "Not a bug"
cubrid-jira transition CBRD-XXXXX --to "Confirmed" --affects-version guava
cubrid-jira transition CBRD-XXXXX --to "Confirmed" --affects-version 11.3 --affects-later-versions
cubrid-jira transition CBRD-XXXXX --to "Check in fix" --resolution Fixed \
  --fix-version guava
```

Without `--to`, `transition` lists the transitions available from the current
status. `--to` matches a transition name without regard to case.

Some transitions, such as `Bug Invalid` and `Check in fix`, carry a
`resolution` field. If such a transition is sent without a resolution, JIRA
silently applies its screen default, `Fixed`, and the resolution cannot be
edited afterwards. So when the chosen transition carries a `resolution` field,
`--resolution NAME` is required, even if JIRA marks the field optional. The CLI
matches the name against the allowed values without regard to case and sends
it by id.

Triage transitions (such as `Open` -> `Confirmed` on `Correct Error` issues in
`CBRD`) carry `Affects Version/s` (`versions`) and `Affects Later Versions`
(`customfield_214134`). Pass `--affects-version VERSION` (repeated if needed)
and, when all maintained versions from a starting major version through `guava`
are affected, `--affects-later-versions` (`11.5` normalizes to `guava`).

`Check in fix` needs `Fix Version/s` (`fixVersions`). A workflow validator
enforces it, so the screen marks the field optional and JIRA rejects the
transition with HTTP 400 only after `--yes`. When the issue has no Fix
Version/s, the CLI reads it first and exits with code 1, in a dry run too, until
you pass `--fix-version VERSION` (repeated if needed). The CLI matches each name
against the screen's allowed versions without regard to case, sends JIRA's
spelling, and on a miss exits 1 with close matches. A transition whose screen
has no `fixVersions` field rejects `--fix-version` and prints the
`cubrid-jira update KEY --fix-version ...` command to run instead.

`transition` exits with code 1 and lists the allowed names when:

- the transition needs a resolution and `--resolution` is missing,
- the `--resolution` name is not an allowed value, or
- `--resolution` is given for a transition without a resolution field, or
  without `--to`.

This check also runs in a dry run, so you see the problem before you add
`--yes`. The transition list marks each transition that requires a resolution
or Fix Version/s, or exposes `versions`, and shows its allowed resolution names.

#### `assign`

```sh
cubrid-jira assign CBRD-XXXXX --to jdoe
cubrid-jira assign CBRD-XXXXX --to ""
```

`--to` takes a JIRA username. An empty string clears the assignee.

#### `update`

`update` edits fields of an existing issue. Give at least one of `--summary`,
`--description-file`, `--priority`, `--label`, `--component`,
`--affects-version`, `--affects-later-versions`, `--no-affects-later-versions`,
`--fix-version`, `--planned-version` (with `--allow-planned-version`), or `--field`.

```sh
cubrid-jira update CBRD-XXXXX --description-file notes.md
cubrid-jira update CBRD-XXXXX --label oos --label vacuum
cubrid-jira update CBRD-XXXXX --affects-version guava
cubrid-jira update CBRD-XXXXX --affects-version 11.3 --affects-later-versions
cubrid-jira update CBRD-XXXXX --no-affects-later-versions --affects-version "11.4 Patch 7"
cubrid-jira update CBRD-XXXXX --fix-version guava
cubrid-jira update CBRD-XXXXX --allow-planned-version --planned-version guava --affects-version guava --fix-version guava
```

- `--label`, `--component`, `--affects-version`, `--fix-version`, and
  `--planned-version` replace the whole list. To add one value, pass the
  existing values too. (`11.5` normalizes to `guava` for `--affects-version`
  and `--planned-version`.)
- `--planned-version` (`customfield_210441`) is blocked on `CBRD` by default
  unless `--allow-planned-version` is also passed. Reserve `--allow-planned-version`
  strictly for the narrow post-merge exception where a `huckleberry`-tagged
  issue merges into `develop` (`guava`), updating `Fix Version/s`,
  `Affects Version/s` (preserving earlier `10.2..11.4` if present), and
  `Planned Version(s)` to `guava`.
- `--affects-later-versions` (`CBRD` only) checks `Affects Later Versions`;
  `--no-affects-later-versions` unchecks it. JIRA's checkbox expansion is
  additive only, so unchecking it does **not** remove versions already in
  `Affects Version/s`—pass `--affects-version` alongside
  `--no-affects-later-versions` to replace the list. Check `Affects Later Versions`
  in `cubrid-jira search` before narrowing `Affects Version/s` on an existing
  issue so JIRA does not reject patch-only edits or re-add major versions.
- `--description-file -` reads the description from stdin.
- **Surgical JEditor/text edits (`--replace-file`, `--replace-old`/`--replace-new`)**:
  reads the current issue (`description` and `updated`), backs up the untouched
  raw description into `--backup-dir` (`<cache>/backups/` by default) before
  writing, verifies each replacement `old` snippet matches **exactly once**,
  checks `--expected-updated` (exiting with code `6` on mismatch), and runs a
  post-write `GET` verification (`--no-verify` skips it; CRLF-only
  normalizations report `verified: "crlf_normalized"` and pass unless
  `--strict-verify` is set).

#### `attachment-upload`

`attachment-upload` attaches one or more files to an issue. Before uploading, it
checks `/rest/api/2/attachment/meta` for `enabled` and `uploadLimit`, warns on
duplicate filenames, and sends multipart `form-data` with
`X-Atlassian-Token: no-check`. For image MIME types, JSON and text output
include a ready-to-embed `<img src="...">` snippet (`img_html`).

```sh
cubrid-jira-com attachment-upload RND-XXXXX --file diagram.png --output json
cubrid-jira-com attachment-upload RND-XXXXX --file diagram.png --yes
```

### Set any field with `--field`

`create` and `update` accept `--field FIELD=VALUE`, repeated as needed. Use it
for project-required fields such as `QA Scenario` on `CBRD`.

```sh
cubrid-jira update CBRD-XXXXX --field "Some Free Text=hello"
cubrid-jira create --project CBRD --type Task --summary "Measure vacuum lag" \
  --field 'QA Scenario={"value":"Not Required"}'
```

- `FIELD` is a field id such as `customfield_210565` or `fixVersions`, or a
  display name such as `QA Scenario` or `Fix Version/s`. The CLI resolves names
  and system ids through `/rest/api/2/field` on first use and caches the map in
  `<cache_dir>/field-map.json`. Alternate servers use
  `<cache_dir>/<hostname>/field-map.json`.
- A plain `VALUE` for `versions` (Affects Version/s), `fixVersions` (Fix
  Version/s), or `customfield_210441` (Planned Version(s)) is sent as
  `[{"name": VALUE}]`; an empty value clears the field. Prefer
  `--affects-version`, `--fix-version`, or `--planned-version`.
- A `VALUE` that starts with `{` or `[` is decoded as JSON. Select,
  multi-select, cascading-select, user, and date fields need JSON. Any other
  value is sent as a plain string, which suits text fields.
- If two custom fields share a display name, the CLI exits with an error.
  Pass the field id instead.
- `Planned Version(s)` (`customfield_210441`) is strictly blocked by `create`
  and blocked by default on `update` per company policy (reserved for triage:
  `cubrid todo` / `hornetmj`). Use `--affects-version` for `Affects Version/s`
  (or `--fix-version` on `Check in fix`). Only on `update` for the narrow
  exception where a `huckleberry`-tagged issue merges into `develop` (`guava`)
  may you pass `--allow-planned-version` alongside `--planned-version` (or an
  explicit `customfield_210441` `--field`) to promote `Fix Version/s`,
  `Affects Version/s` (preserving earlier `10.2..11.4` if present), and
  `Planned Version(s)` to `guava`.
  On `org`, `comment` and `comment-update` also require both assignment scope
  and an AI-authored marker whenever `Planned Version` is mentioned (unless
  `--allow-planned-version-comment` is passed).

To find the allowed options of a select field, read the create metadata:

```sh
curl -u "$CUBRID_JIRA_USER:$CUBRID_JIRA_PASSWORD" \
  'https://jira.cubrid.org/rest/api/2/issue/createmeta?projectKeys=CBRD&issuetypeNames=Task&expand=projects.issuetypes.fields' \
  | jq '.projects[0].issuetypes[0].fields["customfield_210565"].allowedValues'
```

### Markdown and HTML bodies

`--body-file` and `--description-file` take Markdown by default. On
`jira.cubrid.org`, Markdown converts to Jira wiki markup via pandoc. On
`jira.cubrid.com`, Markdown converts to JEditor HTML (or pass `--body-format`
to override). Pass `--from html` to send raw JEditor HTML without conversion, or
`--from jira` when the file already contains Jira wiki markup. Note: the inline
`{{ }}` spacing guard runs only on Jira wiki bodies, not JEditor HTML.

The conversion handles these cases:

- **Inline markup spacing.** JIRA Server shows `{{ }}` as literal braces when
  a letter or digit, in any script, touches it, such as `{{name}}의`,
  `{{name}}s`, or `b{{name}}`. A superscript or circled number such as
  `{{n}}²` is neither, renders fine, and gets no space. A brace run such as
  `{{x}}}값` also renders fine: JIRA closes the span at the first `}}`. The
  spacing fix runs on the Jira markup, so
  both input formats get the same `{{ }}` fix. It adds a space there, including
  for a `{{ }}` nested in bold or emphasis, such as `*{{name}}의 값*`. With
  `--from jira`, bold and emphasis markers also get a space from Hangul, because
  `값*강조*값` is clearly meant as bold and JIRA shows it literally. They get
  none from Latin letters or digits, because `foo_bar_baz` and
  `a*b*c` are identifiers that JIRA leaves literal. A `*` or `_` inside
  `{{ }}`, as in `{{col_이름}}`, is code text and never pairs with a marker
  outside it.
  A Markdown body gets no bold or emphasis spacing at all. Pandoc already writes
  what the author meant in a form JIRA reads (`*x*` at a word boundary,
  `{*}x{*}` inside a word), so a bare pair that touches Hangul in its output is
  literal text. `값\*굵게\*값`, `사용자\_이름\_코드`, and `사용자_이름_코드`
  stay literal.
  `{code}` and `{noformat}` content is left alone, wherever the tag sits in
  the line. Tags pair in order over the whole body, as JIRA pairs them, and
  only a bare tag of the same name closes a block. The name matches in any
  case (`{Code}`), but the closing tag must repeat the opener's spelling. A tag after a backslash,
  as in `\{code}`, is text. A tag with no closing tag, such as a macro name
  mentioned in a sentence, opens no block: JIRA shows an empty panel and goes
  on reading, so the text after it still gets the spacing fix and the check.
  Pandoc reads the Markdown as written. A space inside the opening marker, as
  in `** bold**`, is literal text in CommonMark and is no longer turned into
  bold. Hangul next to `**강조**값` needs no space, because pandoc writes it as
  `{*}강조{*}값`, which JIRA renders.
  After the fix, a separate check looks for any `{{` or `}}` that still touches
  a letter or digit. If it finds one, the write stops before sending, dry runs
  included, and stderr names the line and column. Run [`lint`](#lint) to check
  a body first.
- **User mentions.** `[~username]` stays a Jira mention, so the user is
  notified. Pandoc would otherwise send `\[\~username\]`, which JIRA shows as
  text. A mention inside a code span or fenced code block stays literal, and
  `[~x](url)`, `[~x][ref]`, and `\[~x]` are not mentions. `[~x]: text` is a
  mention, not a link reference definition.
- **Literal punctuation.** Pandoc's smart punctuation is off, so `--`, `---`,
  `...`, and straight quotes are sent as written. A command such as
  `cub_commdb --shutdown-reviving-server` keeps its `--` outside a code span
  too; it is not turned into an en dash.
- **Code fence labels.** The CLI maps fence labels to the formatter names that
  `jira.cubrid.org` supports. `text`, `plaintext`, and any unknown label become
  `none`, so the issue does not show an unsupported-formatter error.
- **`{code}` inside code.** A code block that contains the literal `{code}` is
  sent as a `{noformat}` block, which has no syntax highlighting. A block that
  contains both `{code}` and `{noformat}` is rejected before sending, because
  either wrapper would close inside the code.
- **Tables.** Write pipe tables. The CLI rejects Pandoc simple tables (columns
  set by whitespace and a dashed ruler) with an error that names the line,
  because editing a cell past its ruler can change the table silently. `search`
  always prints JIRA tables as pipe tables, so a body you read can be edited and
  written back.

### Structural writes (`.org` only in Phase 1)

These commands change an issue's type or parent on `jira.cubrid.org` (`com`
rejects them with exit code 1):

These commands change an issue's type or parent:

```sh
cubrid-jira convert-to-issue CBRD-XXXXX
cubrid-jira convert-to-subtask CBRD-XXXXX --to CBRD-YYYYY
cubrid-jira reparent CBRD-XXXXX --to CBRD-YYYYY
```

| Subcommand | What it does | Refuses when | Cache entries invalidated |
|---|---|---|---|
| `convert-to-issue` | Sub-task to `--type` (default `Task`), dropping the parent. | The issue is not a Sub-task. | The issue and its previous parent. |
| `convert-to-subtask` | Issue to a Sub-task of `--to`. `--type` defaults to `Sub-task`. | The issue is already a Sub-task, or `--to` is a Sub-task. | The issue and the new parent. |
| `reparent` | Moves a Sub-task to the parent `--to`. | The issue is not a Sub-task, `--to` is its current parent, or `--to` is a Sub-task. | The issue, the old parent, and the new parent. |

#### Why these commands use the Convert wizard

On `jira.cubrid.org`, a `PUT /rest/api/2/issue/{KEY}` that sets
`fields.parent` returns HTTP 204 and changes nothing. The `CBRD` field
configuration leaves `parent` off the Sub-task edit screen, so JIRA drops the
field. These three commands drive the Convert wizard that the web UI uses
(`/secure/ConvertSubTask.jspa` and `/secure/ConvertIssue.jspa`) with a session
cookie and form POSTs. The full rationale, eight traps, and a curl-only smoke
test are in
[Reparenting sub-tasks via the Convert wizard](reparent-subtasks-via-convert-wizard.md).

Issue type ids differ between JIRA installations. On each live run the commands
read them from the wizard page's `<select name="issuetype">` and match by
name, so nothing is hard-coded.

#### Dry run

Without `--yes`, a structural write:

1. Fetches the issue's metadata with the same GET that `search` uses.
2. Runs the refusal checks in the table above.
3. Prints the planned wizard POSTs with `<extracted-at-runtime>` and
   `<resolved-at-runtime>` placeholders for `atl_token`, `guid`, and
   `issuetype`.

A dry run never logs in and never contacts a wizard endpoint.

#### `reparent` is atomic or loud

`reparent` converts the Sub-task to a Task, checks the result, and then
converts the Task to a Sub-task of `--to`. If anything fails after the first
wizard POST, the issue may be left as a Task with no parent. In that case
`reparent`:

- prints `!!! ATOMICITY WARNING` on stderr with what it knows about the state,
  a `cubrid-jira search <KEY> --no-recurse` command to check it, and the
  recovery command, `cubrid-jira convert-to-subtask <KEY> --to <NEW> --yes`,
- exits with code 2 if the cause was an HTTP 401, and with code 1 for any
  other cause, Ctrl-C included, and
- leaves the cache alone. The `search` command in the warning fetches the real
  state and refreshes the cache.

Read the issue first. If it is a Task with no parent, run the recovery command
once. Do not retry `reparent` in a loop.

## Cache effects

| Command | Cache effect after a live run |
|---|---|
| `search` | Overwrites `<KEY>.md` and the files of one level of related issues. |
| `search --cache-only` | None. Reads only. |
| `comment-list`, `jql`, `attachment`, `lint` | None. |
| `create` | Fetches the new issue and saves it. With `--parent`, deletes the parent's cached files so its subtask list refreshes on the next read. |
| `comment`, `comment-update`, `comment-delete`, `transition`, `assign`, `update` | Deletes the issue's cached Markdown, so the next `search` fetches it. |
| `link`, `unlink` | Deletes the cached Markdown of both issues. |
| `convert-to-issue`, `convert-to-subtask` | Deletes two entries. See the table in [Structural writes](#structural-writes). |
| `reparent` | Deletes three entries, unless it prints the atomicity warning. |

## Deprecated binaries

| Binary | Use instead |
|---|---|
| `cubrid-jira-search` | `cubrid-jira search` |
| `cubrid-jira-fetch` | `cubrid-jira search`. `cubrid-jira-fetch KEY --depth N` still fetches related issues to depth `N` and writes them to `./related_issues/`, or to `-d DIR`. It overwrites existing files unless you pass `--skip-existing`. |

The Python import path `cubrid_jira_fetcher` re-exports `cubrid_jira` and
emits a `DeprecationWarning`. Import `cubrid_jira` instead.
