---
name: cubrid-jira
description: Look up CUBRID JIRA issue context, choose an issue's status transitions, and publish a reviewed Markdown file as an existing issue's description. Use when a CBRD-XXXXX ticket is mentioned, when the user asks about a JIRA issue, when recommending or running a JIRA transition such as resolving after a PR merge, or when another authorized workflow needs to upload a finished issue report.
---

Read or update CUBRID JIRA issues with the `cubrid-jira` CLI.

Before interpreting an issue's assignee or recommending work, apply the user's current instructions and any configured CUBRID workflow policy (such as the `cubrid-common` skill if installed). Establish the current user's identity once per task from explicit conversation context or `gh api user --jq .login`, and preserve the raw issue output separately from that interpretation.

## Servers and entry points

- Default (`cubrid-jira` or pinned `cubrid-jira-org`): `https://jira.cubrid.org` (`CBRD`, `CUBRIDQA`), Jira wiki markup.
- `RND` / JEditor HTML (`cubrid-jira-com`, or `--server http://jira.cubrid.com`): uses `CUBRID_JIRA_COM_USER` / `CUBRID_JIRA_COM_PASSWORD` or `~/.netrc` (`machine jira.cubrid.com`), caches `createmeta` for required fields (`customfield_10012`, `labels`) and localized issue types (`부작업` → `Sub-task` id `5`), converts Markdown to JEditor HTML by default (with `--from html` and `--replace-file`/`--expected-updated` for surgical HTML edits), and supports `attachment-upload`.

## Preflight

Verify `cubrid-jira` exists in PATH by running `command -v cubrid-jira` (and `cubrid-jira-com` when working on `RND`). If it does not exist, halt immediately and tell the user:

```text
Error: `cubrid-jira` is not installed.

Install it:
    uv tool install git+https://github.com/vimkim/cubrid-jira
    # or from a local checkout: just install
```

Require a concrete issue key such as `CBRD-25123`. If none is available, ask for one.

## Read an issue

Run:

```bash
cubrid-jira search TICKET_ID
```

Present the output as-is. Search contacts JIRA by default and refreshes the local cache. If the command fails after preflight, report the exact error rather than guessing.

## PR lifecycle status transitions

When tracking `CBRD` issues alongside GitHub PR lifecycle stages, apply forward-only transitions and check live offered transitions first (`cubrid-jira transition TICKET_ID --output json`, because unassigned issues do not offer `Start Analysis` or `Start Develop`):

| PR lifecycle event | Eligible JIRA status | Transition | Target status |
|---|---|---|---|
| Draft PR created | `Confirmed` | `Start Analysis` | `Analysis` |
| Draft → Open (`Ready`, active work or awaiting initial review) | `Confirmed` or `Analysis` | `Start Develop` | `Develop` |
| Reviewed / Merge requested (waiting on CI, conflict, force-merge, or re-review) | `Confirmed`, `Analysis`, or `Develop` | `Start Develop` (if needed) → `Accept the fix` | `Handover` |
| Open → Merged (`cleanup`) | `Confirmed`, `Analysis`, `Develop`, or `Handover` | See [Resolve an issue after its fix merges](#resolve-an-issue-after-its-fix-merges) | `Resolved` (`Fixed`) |

Invariants:
- Never move backward if the issue is already at or past the target status, and never auto-triage `Open` issues.
- Never set, change, or clear `Planned Version(s)` (`customfield_210441`), **except** for the narrow post-merge promotion rule: when an issue with `huckleberry` in `Planned Version(s)`, `Affects Version/s`, or `Fix Version/s` merges into `develop` (`guava`), update all three version fields (`Fix Version/s`, `Affects Version/s`, and `Planned Version(s)`) to `guava` (preserving earlier `Affects Version/s` `10.2..11.4` if present) via `cubrid-jira update KEY --allow-planned-version --planned-version ...`.
- `Develop` vs `Handover` boundary: `Develop` means active implementation or awaiting initial `CUBRID/dev2` team review approval; `Handover` means either initial `CUBRID/dev2` team review is already `APPROVED` on the engine PR and every changed `tc/pr-<N>` PR (with no newer `CHANGES_REQUESTED`) OR `/cubrid-pr-merge` / `@mhoh3963` force-merge has been requested at least once on the PR, and the PR is now waiting on CI, conflict resolution, force-merge, or re-review.
- Authorized PR lifecycle workflows execute forward-only transitions automatically without failing GitHub operations if JIRA errors or omits a transition: `cubrid-pr-create` (after publication confirmation) and `cubrid-pr-flow` (Draft start) run `Confirmed → Analysis`; `cubrid-pr-flow` (`gh pr ready`) runs `Confirmed`/`Analysis → Develop`; `/cubrid-pr-merge` Path B (`pr-final-merge-handoff force-merge-request`) runs best-effort forward-only `Confirmed`/`Analysis`/`Develop → Handover` right after posting the `@mhoh3963` comment; and `/cubrid-pr-merge` Path A runs `pr-final-merge-handoff cleanup --pr PR --jira-resolve-fixed --apply` right after merge, behind its [follow-up gate](#post-merge-follow-ups) (`Resolved (Fixed)`), skipping `--jira-resolve-fixed` when other open PRs or open EPIC sub-tasks remain.

## Resolve an issue after its fix merges

When a PR that fixes the issue merged normally, the issue's target is status `Resolved` with resolution `Fixed`, even when the issue skipped Analysis or Develop. Walk the fix route forward from the current status:

| Current status | Transition | New status |
|---|---|---|
| `Confirmed` or `Analysis` | `Start Develop` | `Develop` |
| `Develop` | `Accept the fix` | `Handover` |
| `Handover` | `Check in fix` with `--resolution Fixed` and `Fix Version/s` | `Resolved` |

Transition names depend on the current status, and JIRA lists ` Check in fix` with a leading space (`--to` matches names case-insensitively without the surrounding spaces). Before each step, list the live transitions and their target statuses, and take the one this table names:

```bash
cubrid-jira transition TICKET_ID --output json
```

`Check in fix` also needs `Fix Version/s` (`fixVersions`). A workflow validator enforces it, so JIRA marks the screen field optional and returns HTTP 400 only on the live send. `cubrid-jira` reads the issue during the dry run and exits 1 with `requires Fix Version/s` when the issue has none. Pass the version the fix landed in, which is `guava` for `11.5`/`develop` work:

```bash
cubrid-jira transition TICKET_ID --to "Check in fix" --resolution Fixed --fix-version guava
```

To set it on its own, run `cubrid-jira update TICKET_ID --fix-version guava`. That replaces the whole list. `--field fixVersions=guava` and `--field "Fix Version/s=guava"` do the same.

**`huckleberry` → `guava` promotion after merge to `develop`:** When an issue with `huckleberry` in `Planned Version(s)`, `Affects Version/s`, or `Fix Version/s` merges into `develop` (`guava`), promote **all three** fields (`Fix Version/s`, `Affects Version/s`, and `Planned Version(s)`) from `huckleberry` to `guava` (preserving earlier `Affects Version/s` `10.2..11.4` if present, or setting `guava` if empty) before or alongside `Check in fix`:

```bash
cubrid-jira update TICKET_ID --allow-planned-version --planned-version guava --affects-version guava --fix-version guava
```

`Resolve without fix` and `Ask Reconfirmation` record the issue as unfixed or send it back to the reporter, so they fit only an issue whose fix did not land. An issue already `Resolved` or `Closed` needs no transition. For any other status, such as `Open`, report the status and the listed transitions to the user.

After `/cubrid-pr-merge` Path A merges an engine PR, `/cubrid-pr-merge` automatically runs `pr-final-merge-handoff cleanup --pr PR --jira-resolve-fixed --apply` (resolving each ticket to `Resolved (Fixed)` while completing matching `work-tracker` items and removing implementation worktrees), omitting `--jira-resolve-fixed` when other open PRs or open EPIC sub-tasks remain. For tickets without `Fix Version/s`, it derives `guava` when the PR targets `develop` and accepts `--fix-version VERSION` for other base branches (failing closed before any transition if neither applies; existing `Fix Version/s` values are left untouched). When a loaded personal profile (such as `cubrid-vimkim.md`) grants standing authorization for forward-only JIRA lifecycle transitions (`Confirmed -> Analysis -> Develop -> Handover`), execute those transitions directly after checking live offered transitions (`cubrid-jira transition TICKET_ID --output json`). Elsewhere—such as standalone `Resolve`/`Close` outside `/cubrid-pr-merge` or a TC-only change whose carrier engine PR closed unmerged—show the dry-run and send live writes (`--yes` or `--apply`) only when the user asks or approves in this session.

## Post-merge follow-ups

After a merge, `@mhoh3963` or a reviewer may leave follow-up items on the PR (verify a scheduled test, file a defect, update the manual). `pr-final-merge-handoff cleanup` classifies them before it resolves, and the user decides each item's disposition (see `cubrid-pr-merge`).

- **Record**: post every follow-up as a JIRA comment whose first line is `[post-merge-followups] CUBRID/cubrid#<PR>`, so tools can tell recorded from unrecorded (`cleanup --jira-followup-comment` posts it idempotently; by hand, use `cubrid-jira comment KEY --body-file FILE`). Verification items also become a `후속:` `work-tracker` item; defect, cross-team, and doc items become separate issues linked to the ticket with `cubrid-jira link --type Relates`.
- **Resolved stays Resolved**: a `Resolved` ticket offers only `Need Something` (→ `Handover`) and `Need Backport` (→ `Backport`). Reaching `Develop` again takes two backward steps (`Resolved` → `Handover` → `Develop`), which `Never move backward` rules out, and it reopens a ticket that QA verifies against the build. Record the follow-ups in the comment instead.
- **Hold the resolve** only when the original fix's own scope is unfinished (its fix still needs code under the same ticket). Leave the ticket in `Develop` or `Handover`, and write `보류(hold)` in the marker comment so `cubrid-jira-kanban-sync` stops proposing `Resolved`. `Fix Version/s` is set only at `Check in fix`, so a hold keeps the ticket out of `fixVersion`-based release tracking until it resolves.

## Required and restricted CBRD fields (Affects Version/s, QA Scenario, Planned Version(s))

`CBRD` requires `Affects Version/s` (`versions`) when creating a `Correct Error` issue or triaging it (`Open` -> `Confirmed`). `APIS` and `TOOLS` are exempt (they release only latest versions), and other issue types (`Improve Function/Performance`, `Refactoring`, `Task`, `Sub-task`, etc.) do not require it.

Every new `CBRD` issue (all issue types, including `Correct Error`, `Task`, and `Sub-task`) also requires `QA Scenario` (`customfield_210565`, single-select). Omitting it fails `cubrid-jira create` dry-run validation (exit `1`) and live creation (`HTTP 400`).

- **`QA Scenario` (`customfield_210565`, `CBRD` creation required, single-select):**
  - `--field 'QA Scenario={"value":"Required"}'`: when the fix changes externally observable behavior (crash, wrong result, data loss, HA state change, SQL/CLI behavior).
  - `--field 'QA Scenario={"value":"Not Required"}'`: when no externally observable behavior changes (diagnostic-only change, TC/CI housekeeping, or `[flaky]`/`[seems-broken]` TC sub-task).
  - Raw ID `--field 'customfield_210565={"value":"Required"}'` also works; triage may revise the value later. Non-`CBRD` projects (`CUBRIDQA`, `RND`) do not use `QA Scenario`.
- **Never set, change, or clear `Planned Version(s)` (`customfield_210441`)** during issue creation, ordinary updates, or transitions. Per company policy, triage (`cubrid todo` or team lead `hornetmj`) manages `Planned Version(s)`. **Narrow exception:** only when a `huckleberry`-planned/tagged issue merges into `develop` (`guava`), update `Fix Version/s`, `Affects Version/s`, and `Planned Version(s)` to `guava` (preserving earlier `Affects Version/s` `10.2..11.4` if present) using `cubrid-jira update KEY --allow-planned-version --planned-version ...`.
- **Do not post `Planned Version` request comments on unassigned / triage-pending issues by default** unless the user explicitly asks in the current session (let `Affects Version/s`, EPIC `Relates` links, and description rationale carry triage context).
- When explicitly asked to post a comment mentioning `Planned Version` on `jira.cubrid.org`, include both an **AI-authored marker** and **assignment scope** so the team lead never mistakes a triage note for a self-assignment request:
  - Triage-only / unassigned (default): `[AI 작성 / 트리아지 참고 - 담당자 별도 배정 요청] ... (담당자는 트리아지에서 별도 배정 부탁드립니다.)`
  - Self-assigned only when `vimkim` explicitly plans to own the issue: `[AI 작성 / 담당 진행 예정] 제가 맡아 진행할 예정입니다. ...`
  - `cubrid-jira comment` and `comment-update` reject `Planned Version` comments missing either marker in both dry-run and `--yes` modes (`--allow-planned-version-comment` is reserved for human-authored comments or factual references).
- For **AI-authored JIRA comments in general**, disclose AI authorship (e.g., `[AI 작성]` prefix or `(AI 작성)` footer). Keep fixed machine-parsed first-line protocol markers intact (such as `[post-merge-followups] CUBRID/cubrid#<PR>`) by placing `(AI 작성)` on a later line.
- Developers set only `Affects Version/s` (`versions` via `--affects-version`) and, for `CBRD` multi-version defects, `Affects Later Versions` (`customfield_214134` via `--affects-later-versions`), plus `Fix Version/s` (`fixVersions` via `--fix-version`) when resolving via `Check in fix` — plus `Planned Version(s)` only via `cubrid-jira update --allow-planned-version --planned-version ...` under the merged `huckleberry` → `guava` exception above.
- `cubrid-jira create` strictly forbids `customfield_210441` / `Planned Version(s)` in both dry-run and live (`--yes`) modes; `cubrid-jira update` rejects `--planned-version` and `customfield_210441` / `Planned Version(s)` by default unless `--allow-planned-version` is explicitly passed.
- For defects found on the `11.5` development branch (`develop`), pass `--affects-version guava` (`cubrid-jira` also normalizes `11.5` to `guava` on `create`, `update`, and `transition`). Do **not** set `--affects-later-versions` for `guava`-only defects or specific patch/backport regressions.
- **`Affects Later Versions` (`customfield_214134`, `CBRD` only, Create/Edit/Triage):** When a defect affects a maintained major version and every later maintained version through `guava`, pass `--affects-version <START_MAJOR> --affects-later-versions`. JIRA automatically appends all later versions in `10.2, 11.0, 11.2, 11.3, 11.4, guava` on save (`10.1` and `11.1` are excluded; issues originating before `10.2` start at `10.2`).
  - `cubrid-jira` rejects `--affects-later-versions` on non-`CBRD` projects and rejects patch-only, `guava`-only, `10.1`, or `11.1` inputs without a valid starting major version (`10.2`, `11.0`, `11.2`, `11.3`, `11.4`).
  - **Additive-only caveat:** Unchecking `--no-affects-later-versions` does not remove previously auto-added versions. When editing `Affects Version/s` on an existing `CBRD` issue, check `| Affects Later Versions | Yes |` in `cubrid-jira search` first; if narrowing to a patch or subset, pass both `--no-affects-later-versions` and the exact `--affects-version` list.
- `cubrid-jira create` enforces `Affects Version/s` in dry-run mode for `CBRD` when `--type "Correct Error"`.
- During triage transitions whose screen exposes `versions` (and `customfield_214134`), pass `--affects-version VERSION` (and `--affects-later-versions` when applicable) to `cubrid-jira transition` (or update it with `cubrid-jira update KEY ...`).

## Check for duplicates before a write

Before you create an issue or publish a description, run the `cubrid-jira-dup` skill (or `cubrid-jira-dup candidate-find` if installed) on the Markdown file. Skip it when the calling skill already ran it on the same file content. Report the result with the dry-run output. The check does not block the write and does not replace the user's authorization.

## Publish a Markdown description

Use this mode when the user explicitly asks to upload the specified issue report, when a calling skill states that its triggering request pre-authorizes publication, or when a loaded personal profile (such as `cubrid-vimkim.md`) grants standing JIRA publication authorization (covering description updates, comments, and new follow-up/split issue creation after duplicate, validation, link, and `my-cubrid-jira` push checks pass). Do not request another confirmation in those authorized cases.

Ensure every URL in material intended for other readers is accessible to those readers (such as verified GitHub, JIRA, or CI URLs) and never embeds private or personal viewing hosts (such as `dev2.baboon-rudd.ts.net`). Resolve `link_checker` to `scripts/check-shared-links.py` inside this skill's directory (for example `${CLAUDE_SKILL_DIR:-$HOME/.agents/skills/cubrid-jira}/scripts/check-shared-links.py`). Validation is read-only; report failures and return necessary changes to review rather than rewriting an approved file.

1. Require an existing Markdown file. Extract the complete leading issue key with `^([A-Z][A-Z0-9]*-[0-9]+)(?=[_.-]|$)` and require exact equality with the target key. For example, `CBRD-12345` must not match a file for `CBRD-123456`. Reject a missing key or mismatch. Run `python3 "$link_checker" ISSUE_FILE` on that exact file and stop on failure.
2. Fetch the current issue with `cubrid-jira search TICKET_ID` to verify that the target exists and record its summary and description. This workflow replaces only the description. A local title heading is a proposed title or description heading; changing the live summary requires separate explicit authorization and a summary-field update workflow.
3. Run the default dry-run, inspect its resolved target and converted description, and retain that converted payload for verification:

   ```bash
   cubrid-jira update TICKET_ID \
     --description-file ISSUE_FILE \
     --from markdown \
     --output json
   ```

4. If publication is authorized and the dry-run target is correct, rerun `python3 "$link_checker" ISSUE_FILE` immediately before the live update and stop on failure. If it passes, perform the live update without pausing:

   ```bash
   cubrid-jira update TICKET_ID \
     --description-file ISSUE_FILE \
     --from markdown \
     --yes \
     --output json
   ```

5. Read the live description with `cubrid-jira search TICKET_ID` (or `cubrid-jira-com search TICKET_ID --raw-description` when verifying raw JEditor HTML on `jira.cubrid.com`) and compare it with the approved dry-run converted payload. Allow only documented normalization (such as CRLF/LF differences on `.com` reported as `verified: "crlf_normalized"`), not missing or changed content. If search exposes only rendered text, compare headings, links, tables, code blocks, and meaning as applicable, and report that raw payload equality was not verified. Report the issue URL and comparison result. A mismatch is partial completion. Report the differences without silently rewriting the approved file or claiming publication is verified.

Without explicit or delegated authorization, stop after the dry-run and ask before adding `--yes`. If any command fails, report the exact error and do not claim that the issue was uploaded.

$ARGUMENTS
