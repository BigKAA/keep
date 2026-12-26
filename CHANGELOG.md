# Changelog

All notable changes to this fork (BigKAA/keep) are documented in this file.
Upstream changes are documented at https://github.com/keephq/keep/releases.

## [0.55.0-bk-0.7-rc4] - 2026-12-26

Release candidate: the fork coverage invariant enforced - the release carries
every open PR and every fork feature, on top of v0.55.0-bk-0.7-rc3.

### Added
- Topology: service nodes colored by the highest firing alert severity with a
  firing-only badge count and a collapsible legend (PR #6838); cascade warnings
  for services affected by down dependencies (PR #6842); node alert badges
  render again by passing the alert query (PR #6837)
- Providers: the dephealth topology provider ships with the fork release
  (PR #6840): service dependency topology built from `app_dependency_*` metrics
  over any Prometheus/VictoriaMetrics-compatible server, configurable PromQL
  query and label mapping, average check latency appended to edge protocols

### Changed
- Upstream main merged through PR #7067 (OAuth session refresh). The fork
  carried the same content since bk-0.6, so the merge adds ancestry only; the
  fork middleware test suite keeps the Auth.js fail-open regression cases
  (GHSA-8fpg-xm3f-6cx3) on top of the shared URL preservation case

### Fixed
- E2E: the settings panel column search locator is scoped to the panel-columns
  section, matching the PR branches #7079/#7080

### Verification
- Backend pytest in Docker: dephealth provider and providers API (22 passed),
  audit and comments set (117 passed), silence reconciliation and API
  (134 passed, 1 skipped)
- Frontend Jest in Docker: 87 suites, 928 tests passed (rc3 baseline: 86
  suites, 922 tests; delta = the new cascade test suite); `tsc --noEmit` at the
  fork baseline (18 errors, all in __tests__)
- New provider files are ruff 0.11.4, black and isort clean; the cherry-picked
  topology files were reformatted with prettier 3.5.3 (September PR debt)

## [0.55.0-bk-0.7-rc3] - 2026-12-26

Release candidate: two-way Alertmanager silence synchronization, on top of
v0.55.0-bk-0.7-rc2 (the Cards view, label colors and the dotted label keys
fix stay included).

### Added
- Prometheus provider: optional Alertmanager connection settings
  (`alertmanager_url`, `alertmanager_username`, `alertmanager_password`,
  `alertmanager_verify`). `alertmanager_password` is never returned to the
  browser; provider responses expose `alertmanager_configured`
- Alerts: "Silence in Alertmanager" and "Restore Alertmanager silence"
  actions in the single-alert menu (table and Cards view) for alerts from a
  Prometheus provider that has an Alertmanager URL configured. A silence
  requires a future end time and a non-empty comment
- Alerts: silencing in Keep creates a silence in Alertmanager with exact
  non-regex matchers built from the original alert labels and sets the local
  status to `suppressed` only after Alertmanager confirms creation. Restore
  deletes the remote silences and keeps local suppression if deletion is not
  confirmed
- Alerts: periodic two-way reconciliation from the watcher imports silences
  created in Alertmanager (from `status.silencedBy`, ignoring inhibition),
  clears suppression when silences expire or are deleted remotely, expires
  local state on schedule, and retries unconfirmed operations without
  duplicate remote creations. Resolved events stay resolved, and
  reconciliation never creates alert events or runs workflows
- API: authenticated routes `POST`, `GET` and `DELETE`
  `/alerts/{fingerprint}/alertmanager-silence`, persisted in a new
  `alertmanagersilence` table (Alembic migration chained after the fork
  audit migrations)

### Verification
- Backend silence, provider, audit and comments suites in Docker, plus
  enrichment and deduplication regressions; ruff 0.11.4 clean
- Alembic full upgrade head, downgrade and re-upgrade verified on fresh
  PostgreSQL 16 and MySQL 8 databases; MySQL concurrency races and real Redis
  Lua lock ownership/renewal verified in Docker
- Frontend Jest: 86 suites, 922 tests passed (rc2 baseline: 85 suites,
  900 tests); `tsc --noEmit` and `npm run lint` identical to rc2

## [0.55.0-bk-0.7-rc2] - 2026-12-26

Release candidate: the Cards view and label colors for the Alerts page, on
top of v0.55.0-bk-0.7-rc1 (its fix stays included). Both features come from
upstream: issue #7078, PR #7079 and #7080.

### Added
- Alerts feed: a Cards view next to the table, switched with the Table /
  Cards buttons in the feed header. The table stays the default, the choice
  is stored per preset in the browser. A card shows the checkbox, status,
  name, alert menu, source, age, a two-line description and up to six label
  badges; the rest of the labels opens from a "+N" button
- Alerts feed, Cards view: optional sections, chosen with "Section by" in the
  preset toolbar (the alert severity field, status, source or any label). A
  section collapses by a click, Enter or Space, Collapse All / Expand All
  applies to sections, and the section header stays visible while the list
  scrolls
- Alert table settings: a "Label colors" tab with color rules per label key
  (exact values, or a color generated from the value), solid or soft badges,
  JSON export and import. The settings popover widens from 400 to 600 px.
  Rules color the label columns of the table and the label badges on cards
- Alert table: the severity column can be used for grouping

### Fixed
- Alert table: "Correlate Incident" in the alert detail sidebar selects
  exactly the opened alert while alerts are grouped (before: the whole group
  or nothing)
- Alert table: "Create incidents with AI" started from the incidents pages
  takes the last alerts of the page while alerts are grouped, and it also
  works on a cold cache (the URL parameter waits for the first page)

### Known limitations
- "Section by" does not offer label keys that contain a dot (for example
  `app.kubernetes.io/name`); the table column for such a key works (fix of
  v0.55.0-bk-0.7-rc1)
- The Cards view and the label colors are stored in the browser only: they
  are not shared between users and are lost when the site data is cleared

## [0.55.0-bk-0.7-rc1] - 2026-12-26

Release candidate: one fix for the Alerts page, carried from upstream issue
#7076 (PR #7077).

### Fixed
- Alert table: a generated column for a label key that contains dots (for
  example `app.kubernetes.io/name`) now shows the label values instead of
  empty cells; grouping and sorting by that column work
- The same fix applies to a dashboard preset widget column and to the source
  field of the custom severity mapping

## [0.55.0-bk-0.6] - 2026-12-23

OIDC/OAuth session fixes from upstream issue #7066 and PR #7067.

### Fixed
- OAuth sessions: refresh expired sessions reactively with a single retry,
  coalesce concurrent session refreshes, and avoid sign-out when refresh
  returns a new token
- OIDC sessions: schedule token refresh from the actual bearer token expiration
- SSO sign-in: preserve the original path and query string in the callback URL

## [0.55.0-bk-0.5] - 2026-12-18

Fork release: fixes for the five findings of the v0.55.0-bk-0.4 release
audit, accepted on the lab stand. Supersedes rc1..rc3 (content identical
to rc3). Supersedes v0.55.0-bk-0.4, which must not be deployed.

### Added
- REST API: GET /alerts/{fingerprint}/audit accepts the optional query
  parameter `groups` (comma-separated timeline group ids: `transitions`,
  `status`, `comments`, `enrichment`, `dedup`, `service`). The filter is
  applied in SQL before the limit, so events of the requested groups are
  never pushed out of the window by events of other groups. The response is
  a plain list without the " xN" collapse; an empty result is 200 []
- REST API: `GET /alerts/{fingerprint}/audit`,
  `GET /alerts/{fingerprint}/history` and
  `POST /alerts/{fingerprint}/assign/{last_received}` accept fingerprints
  that contain "/" or URL special characters

### Changed
- Database: the `alertaudit` table has two new nullable columns, `status`
  (the alert status after a status event) and `is_dedup` (marks "alert
  enriched" rows written by deduplication). The migration
  `alert_audit_status_is_dedup` backfills existing rows in batches; keep-api
  starts to serve requests only after the migration, so the first start on
  a large `alertaudit` table takes longer. Deploy the upgrade so that the
  old and the new version do not run at the same time (the Recreate
  strategy in Kubernetes, or stop the old keep-api before starting the new
  one; with RollingUpdate the old version overlaps the new one also with
  one replica), otherwise the old version writes audit rows without a
  status after the backfill. The release notes list the query that counts
  such rows and the statements that repair them
- Alert timeline (alert detail sidebar): the event groups are classified on
  the server. The UI sends the enabled group ids and renders what the
  server returns; when exactly 500 events are returned, a note says that
  older matching events are not shown

### Fixed
- Alert timeline filter: firing and resolved transitions are no longer
  lost when newer status changes (for example acknowledgements) fill the
  window (audit finding 3.1)
- Alert timeline filter: a status change made for several alerts at once
  (bulk "Change status", `POST /alerts/batch_enrich`, and incident status
  changes) is classified by its new status, so a change to "firing" is
  shown under the default filter
- Alert timeline filter: the menu stays open when groups are toggled with
  the mouse or with Enter and Space
- Alerts with "/" in the fingerprint: the UI sends the slashes as plain
  path segments instead of "%2F" for the timeline, history, assign and
  comments requests, so the requests pass gateways with default path
  normalization (for example Envoy Gateway)
- Alert timeline filter menu: the items have the role "menuitemcheckbox"
  with "aria-checked" (audit finding 3.4)
- Images: keep-api and keep-ui are built from the release tag, so the UI
  footer reports "v0.55.0-bk-0.5" (audit finding 3.5)

## [0.55.0-bk-0.5-rc3] - 2026-12-18

Fix found during the rc2 acceptance; includes everything from rc1 and rc2.

### Fixed
- Alert timeline filter: a status change made for several alerts at once
  (bulk "Change status" on the Alerts page, `POST /alerts/batch_enrich`,
  and incident status changes) is classified by its new status. Before,
  the audit row of such a change was stored without the status, so a
  change to "firing" was shown under "Other status changes" instead of
  the transitions shown by default

## [0.55.0-bk-0.5-rc2] - 2026-12-18

Fixes found during the rc1 stand acceptance; includes everything from rc1.

### Fixed
- Alert timeline filter: the menu stays open when groups are toggled
  with the mouse or with Enter and Space. Before, every toggle changed
  the number of events, the timeline card was re-created together with
  the menu, and the new menu started closed
- Alerts with "/" in the fingerprint: the UI sends the slashes as plain
  path segments instead of "%2F", for the timeline, history, assign and
  comments requests. Gateways with path normalization (for example
  Envoy Gateway with its default escapedSlashesAction setting) answer an
  encoded slash with a redirect that carries no CORS headers, so the
  browser request failed before the fix

## [0.55.0-bk-0.5-rc1] - 2026-12-18

Release candidate of the audit fixes for v0.55.0-bk-0.4 (findings 3.1-3.5
of the release audit).

### Added
- REST API: GET /alerts/{fingerprint}/audit accepts the optional query
  parameter `groups` (comma-separated timeline group ids: `transitions`,
  `status`, `comments`, `enrichment`, `dedup`, `service`). The filter is
  applied in SQL before the limit, so events of the requested groups are
  never pushed out of the window by events of other groups. The response is
  a plain list without the " xN" collapse; an empty result is 200 []
- REST API: `GET /alerts/{fingerprint}/audit`,
  `GET /alerts/{fingerprint}/history` and
  `POST /alerts/{fingerprint}/assign/{last_received}` accept fingerprints
  that contain "/" or URL special characters

### Changed
- Database: the `alertaudit` table has two new nullable columns, `status`
  (the alert status after a status event) and `is_dedup` (marks "alert
  enriched" rows written by deduplication). The migration
  `alert_audit_status_is_dedup` backfills existing rows in batches; the
  first start on a large `alertaudit` table takes longer
- Alert timeline (alert detail sidebar): the event groups are classified on
  the server. The UI sends the enabled group ids and renders what the
  server returns; when exactly 500 events are returned, a note says that
  older matching events are not shown

### Fixed
- Alert timeline filter: firing and resolved transitions are no longer
  lost when newer status changes (for example acknowledgements) fill the
  window (audit finding 3.1)
- Alert timeline filter menu: the items have the role "menuitemcheckbox"
  with "aria-checked", and the menu stays open when groups are toggled by
  mouse or keyboard (audit finding 3.4)

## [0.55.0-bk-0.4] - 2026-12-18

Fork release: two customer fixes for the Alerts page, accepted by the
customer on the lab stand. Supersedes rc1..rc3 (content identical to
rc3).

### Added
- Alert timeline (alert detail sidebar): the card shows only firing and
  resolved transitions by default. A filter button next to Refresh (the
  accessible name "Filter events") toggles six event groups - firing and
  resolved (on by default), other status changes, comments, enrichment,
  deduplication, service events. The selection is stored per user in the
  browser; "Reset to default" restores the default set. Consecutive
  transitions are never collapsed into " xN" rows
- REST API: GET /alerts/{fingerprint}/audit accepts the optional query
  parameters `actions` (comma-separated action values; unknown values
  are ignored; applied before the limit) and `limit` (1..500, default
  50). With a non-empty `actions` filter adjacent duplicates are not
  collapsed and an empty result is 200 [] instead of 404. Without
  `actions` the response is unchanged
- REST API: every audit event in the response carries the additive field
  `status` (the status after the event, or null) for the triggered,
  resolve and status-change actions

### Fixed
- Alerts table: "Format time" and "Format list" chosen in the column
  header menu now apply to the cells in user-created alert groups
  (presets with server-side column configuration); before the fix the
  setting was saved but the cells kept the default format

## [0.55.0-bk-0.4-rc3] - 2026-12-18

Second fix from the stand acceptance; includes everything from rc2.

### Fixed
- Alerts page: opening the alert sidebar crashed the page with
  "Passing props on Fragment" - with Sentry's prop instrumentation a
  prop-less Headless UI Menu renders a Fragment. The timeline filter
  menu root now renders as an element

## [0.55.0-bk-0.4-rc2] - 2026-12-18

Fix found during the rc1 stand acceptance; includes everything from rc1.

### Fixed
- Alert timeline filter: the menu opened behind the sidebar panel and
  could not be clicked (the shared dropdown portals below the root that
  holds the sidebar dialog). It is now built on the Headless UI Menu in
  the same portal root as the sidebar, and the trigger has the accessible
  name "Filter events"

## [0.55.0-bk-0.4-rc1] - 2026-12-18

Release candidate of two customer fixes for the Alerts page: the alert
timeline shows only firing and resolved transitions by default, and
column time and list formats chosen in the header menu now apply to
alert groups.

### Added
- Alert timeline (alert detail sidebar): the card shows only firing and
  resolved transitions by default. A filter button next to Refresh
  toggles six event groups - firing and resolved (on by default), other
  status changes, comments, enrichment, deduplication, service events.
  The selection is stored per user in the browser; "Reset to default"
  restores the default set. Consecutive transitions are never collapsed
  into " xN" rows
- REST API: GET /alerts/{fingerprint}/audit accepts the optional query
  parameters `actions` (comma-separated action values; unknown values
  are ignored; applied before the limit) and `limit` (1..500, default
  50). With a non-empty `actions` filter adjacent duplicates are not
  collapsed and an empty result is 200 [] instead of 404. Without
  `actions` the response is unchanged
- REST API: every audit event in the response carries the additive field
  `status` (the status after the event, or null) for the triggered,
  resolve and status-change actions

### Fixed
- Alerts table: "Format time" and "Format list" chosen in the column
  header menu now apply to the cells in user-created alert groups
  (presets with server-side column configuration); before the fix the
  setting was saved but the cells kept the default format

## [0.55.0-bk-0.3] - 2026-12-16

Fork feature release: comments on alerts (full stack), accepted by the
customer on the lab stand. Supersedes rc1..rc6 (content identical to
rc6; keep-api identical to rc5).

### Added
- Comments on alerts: a persistent discussion thread per alert
  fingerprint, stored in the dedicated `alertcomment` table (one row =
  one comment; tenant-scoped; survives alert re-arrivals)
- REST API: GET/POST/PATCH/DELETE /alerts/{fingerprint}/comments with
  pagination (order=desc for tail-first loading), rights enforced as
  author-or-admin (403 otherwise), pusher events on every change
- Audit trail: every create/edit/delete writes an append-only echo to
  alertaudit (COMMENT / COMMENT_EDIT / UNCOMMENT) linked to the comment
  via alertaudit.comment_id; the text of a deleted comment is masked,
  leaving only who/when metadata
- Alerts table UI: comments quick-action icon (gray with no comments,
  green when comments exist, "Comments (N)" tooltip) and a thread modal
  with inline edit, two-step delete confirmation, the "(edited)" marker
  with the last edit time, and newest-page-first pagination with "Load
  older comments"
- Alert sidebar UI: the same comments window opens from the sidebar
  actions panel next to Run Workflow, History, Enrich, Self-Assign,
  View Alert, Dismiss; the sidebar stays open under the modal and the
  counter/color stay in sync across both entry points without a page
  reload
- Timeline: comment echoes are rendered as audit events (COMMENT,
  COMMENT_EDIT, UNCOMMENT with author and text)

### Fixed
- Comment mutations survive a realtime (Pusher) outage; comment changes
  emit the standard "poll-alerts" event so open threads and counters
  update live
- Fingerprints containing "/" work on all comment routes; PATCH after a
  concurrent DELETE returns 404 instead of 500; long threads paginate
  instead of hiding older comments; double submits are guarded

## [0.55.0-bk-0.3-rc6] - 2026-12-16

Alert comments: second entry point - the Comments window opens from the
alert detail sidebar actions panel (FR-11, SB-01..SB-06). Includes
everything from rc5.

### Added
- The alert detail sidebar actions panel has a Comments action next to
  Run Workflow, History, Enrich, Self-Assign, View Alert and Dismiss;
  it opens the same comments modal for the current fingerprint
- The sidebar Comments button reuses the table indication: gray with no
  comments, green when comments exist, "Comments (N)" tooltip and a
  "Comments for {alert.name}" aria-label
- Opening the modal from the sidebar keeps the sidebar open (the
  operator stays in the alert context); closing the sidebar closes the
  modal, and the draft is not carried over to another alert
- The sidebar reads the alert from the live feed instead of the
  row-click snapshot, so the counter and color stay in sync across both
  entry points without a page reload

## [0.55.0-bk-0.3-rc5] - 2026-12-15

Audit-fix patch 2: upstream-inherited issues. Includes everything from
rc4.

### Security
- next-auth 5.0.0-beta.27 -> 5.0.0-beta.32 and @auth/core 0.38.0 ->
  0.41.3 (GHSA-8fpg-xm3f-6cx3: on a server configuration error Auth.js v5
  surfaced a truthy error object as request.auth)
- The auth middleware now requires request.auth?.user, so a configuration
  error closes UI routes instead of opening them (regression test covers
  the vulnerable pattern)

### Fixed
- The Keycloak sign-in stores the role resolved from the same source the
  backend verifier reads (client roles of the access token; profile
  keep_role only as fallback): a profile-only user no longer signs in
  into endless API 403s, and a token-only user gets a session role
- Workflow secrets: names that collide after whitespace normalization
  ("TOKEN" and "TOKEN ") return 400 instead of silently overwriting

## [0.55.0-bk-0.3-rc4] - 2026-12-15

Audit-fix patch 1: the alert comments feature (fork functionality).
Addresses the rc3 audit findings on comments; upstream-inherited issues
ship separately in rc5.

### Fixed
- Comment mutations survive a realtime (Pusher) outage: the notification
  is logged and swallowed instead of turning the committed write into a
  500 that made clients retry into duplicate comments
- Comment changes emit the standard "poll-alerts" event (the previous
  "alert-comment" event had no UI subscription), so open threads and
  comment counters update live
- Fingerprints containing "/" work on all comment routes
  ({fingerprint:path}); "%2F" no longer 404s after ASGI decoding
- PATCH after a concurrent DELETE returns 404 instead of 500
  (StaleDataError); a repeated DELETE returns 404; comment edit/delete
  now run in the request session with an explicit rowcount check
- create_all-based environments and the alert_comment_table migration
  agree on the tenant FK (named, ondelete=CASCADE); the DELETE route
  declares status_code=204 in OpenAPI

### Added
- AlertAudit.comment_id links audit echoes (COMMENT, COMMENT_EDIT,
  UNCOMMENT) to their comment (migration alert_audit_comment_id, with a
  best-effort backfill of pre-migration COMMENT echoes; pre-migration
  COMMENT_EDIT rows stay unattributed)
- Deletion retention: the text of a deleted comment is not stored
  anywhere - DELETE masks the text in the comment's audit echoes in the
  same transaction, leaving only who/when metadata (docs
  docs/alert-comments.md updated)
- GET comments supports order=desc for tail-first pagination
- Comments UI: the modal loads the newest page first and offers "Load
  older comments" (long threads no longer hide comment 201+), refreshes
  the open thread live on poll-alerts, blocks double submits, shows the
  time of the last edit in the "(edited)" marker, and renders comment
  text verbatim (the legacy-prefix stripping is gone: every
  alertcomment row is user-authored)

## [0.55.0-bk-0.3-rc3] - 2026-12-14

Second release candidate (supersedes rc1/rc2 intermediates): comments move
from the audit journal to a dedicated `alertcomment` table with full
edit/delete semantics. Note feature (ephemeral "Add note") is rejected by
the customer and removed from the fork UI; the backend endpoint stays
dormant pending the upstream deprecation decision.

### Added
- Dedicated `alertcomment` table (migration alert_comment_table, pure
  CREATE TABLE; applied automatically on keep-api startup): id, tenant_id,
  fingerprint, comment, user_id (author), created_at, edited_at
- Edit with an "(edited)" marker: PATCH /alerts/{fingerprint}/comments/{id}
  sets edited_at; the marker shows the fact of editing and the time of the
  LAST edit; per-edit history (who, when, which text) is kept in the
  alertaudit echo (action COMMENT_EDIT)
- Delete with a two-step UI confirm: DELETE
  /alerts/{fingerprint}/comments/{id}, audit echo UNCOMMENT
- Rights: only the comment author or an admin can edit/delete (403
  otherwise); noc moderates nothing but owns everything of their own;
  NO_AUTH sessions are admin by design
- comments_count is now counted from the alertcomment table (still one
  grouped query, bounded to the batch fingerprints)

### Changed
- Timeline integration kept via the audit echo: every create/edit/delete
  appends an audit row, so the alert sidebar timeline shows "a comment was
  added/edited/removed" events with authors
- The legacy "note" flow is no longer surfaced in the UI (comments replace
  it); existing note enrichments keep their disposal behavior

### Fixed
- PATCH returned 500 on every call (detached ORM instance) - caught by the
  test suite before release
- Dual-write of comment + audit echo made atomic (single transaction per
  request)

### Security
- No default role on unmatched OIDC groups (unchanged); comment text is
  rendered as plain text; strict tenant isolation on every comment query;
  rights are enforced server-side (403) and mirrored in the UI

## [0.55.0-bk-0.3-rc1] - 2026-12-14

Release candidate: threaded alert comments on top of the 0.55.0-bk-0.2 base
(same upstream commit 1dd6a9f1). Pending customer acceptance; the final
0.55.0-bk-0.3 follows approval.

### Added
- Alert comments: a discussion thread per alert, tied to (tenant_id,
  fingerprint) and persisted across alert re-arrivals
  - API: GET/POST /alerts/{fingerprint}/comments - pagination (limit 1..200,
    offset), ascending order, 400 on empty or >4096 chars, 404 on an unknown
    fingerprint; comments are append-only AlertAudit records (action=COMMENT,
    no disposal on new alerts); pusher event alert-comment on
    private-{tenant_id}
  - AlertDto.comments_count on the three alert feed routes (single grouped
    COUNT bounded to the batch fingerprints; opt-in flag, other call sites
    unaffected)
  - UI: Comments icon in the alert row actions (gray = no comments, green =
    has comments, tooltip "Comments (N)", live update without reload);
    thread modal modeled on incident activity - loading/empty/error states,
    Ctrl/Cmd+Enter submit, plain-text rendering (XSS-safe), legacy "note"
    audit entries shown with their prefix stripped for display
  - Comments also appear in the existing alert timeline sidebar (FR-09 of
    the spec, zero extra backend work)
  - Auth: read:alert scope on both endpoints, so the NOC role can comment;
    NO_AUTH records the existing single-tenant email
- Tests: 15 backend cases (tests/test_alert_comments.py) and 4 UI cases;
  accepted on the k3s stand with OIDC roles admin/noc (multi-author threads,
  same-fingerprint re-arrival, timeline, live icon color)

### Changed
- N/A

### Fixed
- N/A

### Security
- No default role on unmatched OIDC groups (unchanged from 0.55.0-bk-0.1);
  comment text is stored raw and rendered as plain text; strict tenant
  isolation on every comment query; the grouped count query is bounded to
  the batch fingerprints

## [0.55.0-bk-0.2] - 2026-12-14

Fork main synced with upstream main at 1dd6a9f1 (2026-12-14): upstream
v0.55.0 plus the 17 commits upstream has not released yet. No fork-specific
code changes - pure upstream catch-up.

### Added
- All upstream main changes from v0.55.0 to 1dd6a9f1, notably:
  - OIDC: predefined roles are listed in the UI (keephq/keep#7012); the
    empty-group fix and KEEP_OIDC_AUTO_CREATE_USER handling (keephq/keep#6919)
    were already in 0.55.0-bk-0.1
  - Keycloak: sign-in is rejected when the user has no Keep role
    (keephq/keep#6979)
  - keep-ui runs on Node 24 and a patched Next.js (keephq/keep#6970)
  - correlation rules provisioned at startup (keephq/keep#7003); alert labels
    shown in the alert sidebar (keephq/keep#6907)
  - workflow fixes: secrets loaded on run (#6911), secret names trimmed on
    write (#6918), kubernetes _notify action arguments declared for the
    editor (#6921)
  - enrichment fixes: mapping executions tracked by database alert id
    (#6980), extraction rule by id with a JSON-safe event id (#6923)
  - incidents: several incidents merged on one database connection (#6974)
  - providers: request timeouts for Mattermost and VictoriaMetrics (#6982)
  - Grafana/Alertmanager: only a past endsAt marks pulled alerts resolved
    (#6993); CEL queries fixed for unlinked alerts (#6997)
  - configurable API binding and workers (keephq/keep#6967)

### Changed
- README "Fork additions" section re-applied on the new base (the dephealth
  provider still lives on the feature/dephealth-provider branch,
  keephq/keep#6840)
- GitHub Actions workflow definitions removed again on the new base (CI
  belongs to upstream)

### Fixed
- N/A

### Security
- No default role on unmatched OIDC groups (unchanged from 0.55.0-bk-0.1,
  now also covering the upstream Keycloak role check from #6979); keep-ui
  base image moved to Node 24 with a patched Next.js (#6970)

## [0.55.0-bk-0.1] - 2026-11-08

Based on upstream v0.55.0. The fork's generic OIDC module and the docs
navigation fix are now part of upstream itself (keephq/keep#6900 and #6903,
merged 2026-11-01), so this release drops the fork's own OIDC commits and
tracks upstream instead.

### Added
- All upstream v0.55.0 changes (see
  https://github.com/keephq/keep/releases/tag/v0.55.0), including the OIDC
  module (originally contributed by this fork) and the docs navigation fix
- OIDC follow-up fixes from upstream main (keephq/keep#6919): an empty OIDC
  group no longer maps to a role in the UI, and
  KEEP_OIDC_AUTO_CREATE_USER=false is honored again

### Changed
- README "Fork additions" section re-applied on the new base (the dephealth
  provider still lives on the feature/dephealth-provider branch,
  keephq/keep#6840)
- GitHub Actions workflow definitions removed again on the new base (CI
  belongs to upstream)

### Fixed
- N/A

### Security
- No default role on unmatched OIDC groups (unchanged from 0.54.3-bk-0.3,
  now via the upstream-maintained module)

## [0.54.3-bk-0.3] - 2026-10-29

Based on upstream main at e5cd8698 (v0.54.3 + 2 upstream fixes). Adds the
generic OIDC authentication module; no other changes from 0.54.3-bk-0.2
(which lives on its own branch with the topology UI refinements).

### Added
- Generic OIDC authentication (`AUTH_TYPE=OIDC`): single sign-on against any
  standards-compliant OpenID Connect provider (Dex, Authentik, Zitadel,
  Authelia, Kanidm, Keycloak without an EE license), and similar
  - backend: RS256 bearer verification via provider JWKS with cached
    discovery (`keep issue #6781` lesson), configurable token type (id_token
    by default, aud=client_id per the OIDC spec), configurable groups claim
    mapped to admin/noc/webhook roles from comma-separated lists, no default
    role (403 without a mapped group), just-in-time user provisioning with
    per-request role and last-sign-in updates
  - keep-ui: NextAuth custom OIDC provider (authorization code + PKCE),
    session role derived from the same role lists, refresh via the
    discovered token endpoint, auto-redirect on the sign-in page
  - documentation: `docs/deployment/authentication/oidc-auth.mdx` with
    step-by-step Keycloak, Dex (incl. ldap connector) and Authentik examples
  - unit tests: `keep/tests/test_oidc_auth.py` (12 cases incl. the discovery
    cache regression)

### Fixed
- N/A

### Security
- No default role on unmatched groups (unlike the okta type); issuer,
  audience and expiry are verified on every API request

## [0.54.3-bk-0.2] - 2026-09-23

Topology UI refinements from lab feedback; backend unchanged from 0.54.3-bk-0.1.

### Changed
- Topology UI: the node alert badge counts firing alerts only; resolved
  alerts no longer badge a node (consistent with border colors and cascade
  warnings; keephq/keep#6838, comment on keephq/keep#6836)
- Topology UI: legend moved to the top-left corner (bottom-left overlapped
  the React Flow controls) and made collapsible (keephq/keep#6838)

### Fixed
- N/A

### Security
- N/A

## [0.54.3-bk-0.1] - 2026-09-23

Based on upstream keep v0.54.3 (+4 commits on main at fork time, fe5c8964).

### Added
- dephealth topology provider: pulls a service dependency topology from
  `app_dependency_*` metrics (topologymetrics SDKs) via any Prometheus /
  VictoriaMetrics-compatible server; configurable PromQL and label mapping;
  deterministic application UUIDs; average check latency appended to edge
  protocols (keephq/keep#6840, issue keephq/keep#6835)
- Topology UI: service nodes colored by highest firing alert severity with a
  legend (keephq/keep#6838, issue keephq/keep#6839)
- Topology UI: cascade warnings shown as a warning-count badge on services
  affected by down critical dependencies, cycle-safe (keephq/keep#6842,
  issue keephq/keep#6841)

### Fixed
- Topology UI: alert badges never rendered on topology nodes because
  `useLastAlerts(undefined)` produced a null SWR key and `/alerts/query` was
  never executed (keephq/keep#6837, issue keephq/keep#6836)
- Topology UI: node data did not recompute when alerts changed (missing
  `allAlerts` effect dependency; included in keephq/keep#6838)

### Security
- N/A
