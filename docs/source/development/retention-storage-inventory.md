(retention-storage-inventory)=

# Persistent data retention and storage growth inventory

This is the read-only [#1498](https://github.com/mrmap-community/mrmap/issues/1498)
inventory for [epic #1497](https://github.com/mrmap-community/mrmap/issues/1497),
inspected on 2026-12-16 at develop `c5aca88e3c16cf8694a4c27fe5f765cdf893c8d0`.
[ADR-0004](../design/decisions/ADR-0004-retention-and-storage-growth-policy.md)
records the decisions it led to and the gates it leaves open.

No application code, reader, CLI, exporter, service, schedule, dependency,
Compose file, database or retention setting is changed by this page. Every size,
row count and growth rate in a running deployment is **unmeasured**, never zero:
the repository holds no measurement of a representative deployment, and a
missing reading is reported as unavailable with its reason — see
[the operator runbook](../administration/storage-baseline-operator-runbook.rst)
for the commands which produce the numbers and for what each of them does and
does not answer. Anything below marked *code-derived* is a promise read out of
the source at the named commit; it is a prediction of what a deployment will
show, not an observation of one.

## Reading the inventory

**Growth driver** is the unit that gets bigger without an operator deciding it
should, named with the **owner** — the app which owns the table or prefix, with
its module path, plus the issue which created the behaviour where one exists; an
owner is a place to take a question, not an assignee. **Terminal field** is the
column which says a row has finished deciding about itself — a row without one is
not a retention candidate, it is unfinished work. **Existing semantics** records
what the present cleanup does with its `0`, because the `0` of one knob is not the
`0` of another. **Candidate** is a proposal for the maintainer to accept, narrow
or reject, never a permission to delete.

Rows are risk-ranked within their table: unbounded writers that hold sensitive
content first, bounded writers whose bounds are already enforced last. The
`ID` column is stable for citing.

Unbounded means no sweep exists which takes rows or files back; it does **not**
mean a deployment is in trouble — an installation which never runs the writer
never grows. Which of these actually matters on a real host is exactly what the
baseline in the runbook answers, and which of them are already retired is
recorded in {ref}`etf-conformity-retirement` and the migration that dropped the
conformity family (`registry/0062`), so the ETF tables are *not* a growth driver
any more.

## Database growth drivers

| ID | Growth driver and writer | Time / terminal field, indexes | Existing cleanup and its `0` | Protected references, candidate, risk |
| --- | --- | --- | --- | --- |
| R1 | The six concrete proxy log tables of `backend/registry/models/security.py` — `registry_webmapservicehttprequestlog`, `registry_webfeatureservicehttprequestlog`, `registry_webmapservicehttpresponselog`, `registry_webfeatureservicehttpresponselog`, `registry_webmapserviceanalyzedresponselog`, `registry_webfeatureserviceanalyzedresponselog` — one row per proxied request and response; `url` up to 4096 chars, `headers` as JSON, bodies as files (F2). The three base models (`HttpRequestLog`, `HttpResponseLog`, `AnalyzedResponseLog`) are abstract, so there is no parent table and no shared date index to add once for all of them: whatever is decided has to be migrated six times. | `timestamp` per row; no status or terminal field — a proxy log is complete the moment it is written. Neither the abstract bases nor the concrete children declare `Meta` or `indexes`, so a sweep predicate on `timestamp` is a sequential scan on each of the six. | **None.** No retention setting, no beat row, no management command. Confirmed by the audit's own reading ({ref}`celery-task-orm-audit`, the proxy-log paragraph) and by the absence of any `create_*_task` for these models in `registry/apps.py`. | Holds `user` with `on_delete=PROTECT`: the rows are what refuses to delete an account, and the bodies are proxied payloads plus credentials-adjacent headers. **Highest risk row of this inventory.** Candidate: a retention window on `timestamp` plus a count cap, both defaulting to *disabled* until the privacy and audit decision below is taken. Deleting a row must delete its file, so the sweep needs the notify pattern of collecting names before the rows go. Until then this is the largest unbounded pile of sensitive content in the platform. |
| R2 | `registry_monitoringrun` plus every concrete probe result table (`GetCapabilitiesProbeResult`, `GetMapProbeResult`, the WFS and CSF twins): one run and one to several result rows per probe per cadence of a `*MonitoringSetting`. | `MonitoringRun.date_created` and `date_done`; result rows carry `date_created`. Each concrete run model indexes `("setting", "-date_created")`, which is the "newest run of this service" read the alerts use — it does not serve a global windowed delete, and no result table indexes its date at all, so a windowed delete on the results would scan. | **Rows: none.** Only the stored response *bodies* are swept (R3). The runs and results of a monitored service therefore accumulate for the lifetime of the deployment. | The monitoring history screen and the alert/incident logic read the recent rows; `MonitoringRun.background_process` is `SET_NULL`, so the job history survives the process purge — but `OperationalIncident` names each concrete run with `on_delete=CASCADE`, so deleting a run deletes the incidents it raised. Candidate: retention on `date_done` with the window as a setting, defaulting to keep-everything, so adopting the issue cannot by itself erase a monitoring audit trail. Needs the "how long must monitoring evidence be readable" decision. |
| R3 | `probe_responses/<app_label>.<model_name>/<pk>/response` files behind `response_body` on the six result models of `PROBE_RESULT_MODELS` (`registry/models/monitoring.py:probe_response_artifact_path`). | Cleared by `date_created__lt=cutoff` on the result row. | `registry.tasks.monitoring.delete_expired_probe_response_artifacts`, hourly at :20 on `db-routines` (`create_probe_response_artifact_cleanup_task`), `MRMAP_MONITORING_PROBE_RESPONSE_RETENTION_DAYS` default **30**, paged at `PROBE_ARTIFACT_CLEANUP_PAGE_SIZE = 500` with one bulk clear per page. `0` keeps **every** artifact until an operator removes it. | The result row, its recorded content type and its size stay; only the body and its name go, which is what keeps the history lists intact (#682, #1150). Already bounded and already the model a future sweep should copy. No new policy; only confirm the window and that `0` is understood as "unbounded" by operators. |
| R4 | `registry_temporarymdmetadatafile` rows plus their documents under `<MEDIA_ROOT>/temporary_md_metadata_file/`, written by every harvesting run. | Terminal state lives on the owning `HarvestingJob.phase` (`COMPLETED`/`ABORTED`), not on the file row; the row adds `lease_expires_at`, `error_at` and `request_id`. | On-run cleanup when a run ends, plus the hourly sweep at :40 `registry.tasks.harvest.sweep_ended_harvest_temp_files` (`create_harvest_temp_file_cleanup_task`). `MRMAP_HARVEST_TEMP_FILE_RETENTION_DAYS` default **0 means "take them with the run as soon as it ended"** — here `0` is the *minimum* window and not its absence, unlike R1/R3/R5/R6/R7; the separate `MRMAP_HARVEST_TEMP_FILE_CLEANUP_RETENTION_DAYS` default **1** only bounds what `manage.py cleanup_temporary_harvest_files` names on its own (#1237, #1295). | Bounded by design, and the one family with a *measured* history: {ref}`development-environment` records the 849k files / 24.4 GB of ended runs the issue reported. Keep as is. Any change to the `0` meaning is a behaviour change for the admin's reschedule window and must not be bundled with a new sweep elsewhere. |
| R5 | `notify_backgroundprocess` and `notify_backgroundprocesslog` rows, plus the `BackgroundProcessLog/…` files behind `extented_description` and the retained registration work rows of #1263. | `done_at`, with `status` in `BackgroundProcessManager.TERMINAL_STATUS` as the terminal test for rows whose `done_at` is null; index `bgproc_date_created_idx` covers `date_created` only, while the sweep's predicate is an `OR` over `done_at` and `date_created` — the runbook's `EXPLAIN` decides whether that reads an index at the deployed size. | `notify.tasks.delete_expired_background_processes`, hourly at :30 (`create_background_process_cleanup_task`), `MRMAP_BACKGROUND_PROCESS_RETENTION_DAYS` default **90**. `0` keeps **every** process until an operator removes it. Logs and their stored files cascade with the process; names are collected before the rows go. | The job centre and the realtime lists read it; the post_delete announcement of #1456 fires **per collected instance**, so a bulk purge of a large backlog costs one websocket fan-out per row — a rollout constraint for #1499, not a defect. Already bounded. No new policy; the candidate is a *floor*, see the ADR. |
| R6 | `notify_operationalincident` rows. | `resolved_at` is the terminal decision, `status` distinguishes active from resolved; indexes on `(status, last_occurred_at)`, `dedup_key`, `resolved_at` and a partial unique constraint on `dedup_key` for `status = ACTIVE`. | `notify.tasks.delete_expired_operational_incidents`, hourly at :40 (`create_operational_incident_cleanup_task`), `MRMAP_OPERATIONAL_INCIDENT_RETENTION_DAYS` default **90**. `0` keeps **every resolved** incident. An **active** incident is never purged. | The watchdog's dedup depends on the active-row uniqueness; the authoritative history of the reported operation stays in R5. Bounded and correctly guarded — a model of what a good sweep looks like. |
| R7 | `system_celerytaskattempt` rows (`backend/system/models.py`), written per task attempt by the collector of #1330. | `started_at` (with `outcome` as the terminal test, `quality` carrying `abandoned`), `recorded_at`; indexes `attempt_started_idx`, `attempt_queue_started_idx`, `attempt_recorded_idx`. | `system.tasks.bound_task_attempt_samples`, hourly at :50 on `db-routines` as a singleton (`create_task_attempt_bounding_task`): open rows past `CAPACITY_TELEMETRY_ABANDON_GRACE_HOURS` (48) get flagged, rows older than `CAPACITY_TELEMETRY_RETENTION_DAYS` (**14**) go, and `CAPACITY_TELEMETRY_MAX_ATTEMPTS` (**200 000**) caps the table. A `0` on *either* bound disables *that* bound — `retention_days = 0` keeps history forever and `max_attempts = 0` removes the count cap. | The capacity snapshot of #1326 and the task performance work of #1390/#1391 aggregate these rows, and {ref}`observability-inventory` forbids dropping the table inside the observability migration. Bounded by two independent knobs already; the only open question is whether both bounds are honoured at once in a deployment that raises one of them. |
| R8 | The three concrete update-job tables of `backend/registry/models/update.py` — `registry_webmapserviceupdatejob`, `registry_webfeatureserviceupdatejob`, `registry_catalogueserviceupdatejob` — one job per scheduled service update. The base `ServiceUpdateJob` is abstract, so there is no shared table and no shared index to add once. | `status` (`UpdateJobStatusEnum`) is the terminal field, with `date_created` and `done_at`; the abstract base indexes `date_created` and `done_at` and holds the "only one unfinished update per service" constraint, which is what a stale sweep frees. | Marks stale undecided jobs as errored (`registry.tasks.update.sweep_stale_update_jobs`, hourly at :50) so their schedule frees again; **decided jobs are never deleted**. A mapping awaiting human review is deliberately not swept (#1207). | Row volume grows with the number of scheduled services × update cadence, so it is slow but genuinely unbounded. Two things hang off the job with `on_delete=CASCADE` and disappear with it: `OperationalIncident`, which is the operator's record that this update raised an incident, and the review rows themselves — `registry_layermapping` and `registry_featuretypemapping` name the concrete job, so deleting a decided job also deletes the per-element record of what was reviewed and confirmed for it. Candidate: a retention window on decided jobs only, default disabled, gated on the same audit decision as R5 — the update history is what an operator uses to answer "why did this service change". **Registered by #1505** as three preview-only policies (`wms_update_jobs`, `wfs_update_jobs`, `csw_update_jobs`, one per concrete table): 180 d on `done_at`, at most 100 rows per service, the newest 5 of a service always kept, all `enabled=False` until an operator opts in. The review-record boundary this row and ADR-0004 record as the gate is held by the policy's own guards rather than by a flag: a run which waits for a worker, for a review, to be resumed or for the metadata step of #1274 never ages out, and the floor keeps the newest outcomes `registry/querys/alerts.py` reads. A pruned run takes its `LayerMapping`/`FeatureTypeMapping` rows and the `OperationalIncident` rows which named it with it, and the candidate it staged goes with it through the companion method of the policy, whose stored document goes through the two-phase protocol of #1501. |
| R9 | `registry_harvestingjob` and `registry_harvestinglog`: one job and many log lines per harvesting run, plus `registry_harvestedmetadatarelation`, the per-record relation rows a run writes (all three in `backend/registry/models/harvest.py`; the log cascades from the job, the relation rows cascade from the job or the record). | `ProcessingData.phase` as the terminal field, `date_created`/`done_at`; the relation rows add `history_date` with the generated `history_day` / `history_week` columns and indexes on them and on `("harvesting_job", "collecting_state")`. | **None for the rows.** The run keeps its records and files (R4), its logs and its `HarvestingLog` lines for the lifetime of the deployment. | The harvesting lists, the reference-retry flow and the reconciliation of #1263/#1274 read completed runs; a run which is still import material must never be swept, and `OperationalIncident` names the harvesting job with `on_delete=CASCADE`, so a sweep takes the incidents raised by that run with it. **The constraint #903 puts here:** `registry/querys/harvest_history.py` answers "is this harvest complete" by counting the relation rows of a run's snapshot, and `HarvestingJob` keeps the record of the last snapshot for exactly that — a sweep which takes those rows because they are old makes a completed harvest report as incomplete, so any window must be expressed against a terminal phase *and* a completed accounting, not against age alone. Highest blast radius of the domain rows: candidate is a window on runs whose phase is terminal *and* whose temp-file backlog is drained, default disabled, and it needs an explicit answer on whether an operator may lose the history of a long-abandoned harvest. |
| R10 | The django-simple-history audit tables of the audited models — `accounts` `HistoricalRole`, `HistoricalRoleDefinition`, `HistoricalRoleMembership`; `registry` `HistoricalHarvestingJob`, `HistoricalDatasetMetadataRecord`, `HistoricalServiceMetadataRecord`, `HistoricalApplicationMetadataRecord`, `HistoricalMapContext`, `HistoricalMapContextLayer`, `HistoricalWebMapService`, `HistoricalWebFeatureService`, `HistoricalCatalogueService`, `HistoricalLayer`, `HistoricalFeatureType` — one row per audited write. | `history_date` plus the audited row's own id. The history models whose `HistoricalRecords(...)` declares `bases=[AdditionalTimeFieldsHistoricalModel, ...]` — the harvesting job, the three metadata record histories and the five service-side histories of `registry/models/service.py` — additionally carry generated, persisted and **indexed** `history_day`, `history_week`, `history_month` and `history_year` columns, so a day-granular predicate on those tables has index support today; the `accounts` role histories and the two `mapcontext` histories use plain `HistoricalRecords` and do not, so **index presence must be read per table from `pg_indexes` and not assumed** — the runbook's catalog query is the authority. | **None.** No retention setting exists for history anywhere in `MrMap/settings.py`. | This is the platform's audit trail: who changed which record and when, with `history_user` and the request-derived context — **and it is also a live read model**: since #857 removed the statistics materialized views, `registry/views/statistical.py` answers the statistics endpoints as an aggregation over `Model.change_log.model` with the indexed `history_day` (see `registry/filters/statistical.py`), so a window here is visible in the frontend's charts, not only in an audit export. Deleting it is an accountability decision with privacy, audit and legal sides, not a disk decision; the ADR defers it and this inventory does not propose a window. Read-only history is also the rollback object of a bad bulk change. |
| R11 | `django_knox_authtoken`: one row per issued API token (`INSTALLED_APPS` `knox`, `TOKEN_TTL` of 10 hours and `TOKEN_LIMIT_PER_USER` of 5 in `settings.py`, `AUTO_REFRESH` off). | `created` and knox's own `expiry`; expired rows are refused at authentication but **no code deletes them**. | **None.** `clearexpiredtokens` is knox's own management command and is not scheduled, wrapped or documented by this repository. | Slow — the per-user limit caps how many rows one client can mint, so growth is proportional to re-authentications rather than to requests — but with no ceiling over time at all. Low blast radius: an expired token authenticates nothing, so taking it back early changes no behaviour. Good first candidate: knox's native command on the `db-routines` queue, or a small sweep beside the existing housekeeping, once the operator decides whether an expired token must remain queryable for audit. |
| R12 | `django_session` (sessions app): one row per browser session. `SESSION_ENGINE` is not set, so the database backend is in use, and `SESSION_SAVE_EVERY_REQUEST` with a `SESSION_COOKIE_AGE` of 30 minutes rewrites a row on every request. | `expire_date`; an expired row is dead but stays. | **None.** `clearsessions` is native Django and is not scheduled here. | Row count follows concurrent sessions rather than traffic, so it stays small; it is listed because the *dead* rows have a real ceiling nobody enforces, and because it needs no policy decision beyond "nobody reads an expired session" — the cheapest of the native-command candidates next to R11. |
| R13 | `registry_servicealert` rows: rewritten from the services' states by `registry.tasks.alerts.refresh_service_alerts` (`registry.querys.alerts.refresh_service_alerts`, which clears `ServiceAlert.objects.all()` and rebuilds). | `occurred_at`. | Self-bounding by rebuild, hourly (`create_service_alert_refresh_task`). | Bounded and derived — **not** a retention candidate. Listed because "is it bounded?" must be answered for every writer, and because its per-model object-permission tables are (R14). |
| R14 | guardian's object permission tables: the shared `guardian_userobjectpermission` / `guardian_groupobjectpermission` plus the per-model tables the bootstrap moved out in `accounts/0002` and `registry/0030`. | `content_type` + text `object_pk` + creator; growth is proportional to grants, including grants on objects which are gone. | **None, and a TTL would be wrong.** | Deleting a row changes who may see what — including rows the reads do not consult any more, which the guardian table guard covers, and the uuid-cast trap that makes a stale row a 500 for another model. The candidate is **orphan reaping only**, gated on the per-model guard issue (#735), never a time window. |
| R15 | Third-party and framework tables which are *not* growth drivers but must be read to prove it: `django_celery_beat_periodictask` and its schedule tables (the schedule **is** the sweep's own bookkeeping — a deleted `PeriodicTask` row silently disables a cleanup forever), `django_content_type` / `auth_permission` (bounded by the model list), `django_migrations`, `django_task_result` (its package was removed in #1178 and results go to Redis — rows there are leftovers of an old install), the `mptt2` trees, `spatial_ref_sys` and the PostGIS extension's own catalog. | n/a | n/a | `PeriodicTask` rows carry operator-customised crontabs: preserve them across any rollout and never recreate a row a deployment deliberately disabled. Listed to close the inventory, not as a candidate. |
| R17 | `django_admin_log`: one row per write in the admin, and `MrMap/admin.py` registers every model, so admin activity of any kind writes it. | `action_time`; the content type and object reference of what was changed. | **None**, and Django ships no pruning command for it. | Bounded by how much the admin is used, so slow. It is an audit trail like R10 — the row names who changed what from the admin — so it belongs to the same accountability decision and is not a disk decision; it is listed separately because it is the only audit table whose rows can be deleted without breaking a model's own history. |
| R16 | Keyword relations and the denormalised `keywords_list` array column, maintained by the `pgtrigger` objects of `registry/triggers.py` (`applicationmetadatarecord_keywords_list_sync` and twins). | Bounded by the record and keyword population. | n/a — maintenance is transactional with the relation, so a real delete keeps the array honest. | Not a retention candidate; included because a *bulk* delete which bypasses the ORM (a raw `DELETE`, a restored partition) leaves a stale denormalised column, which is a rollout constraint for #1499 rather than a growth finding. |

## File and media growth drivers

All paths are below `MEDIA_ROOT`, which is `MRMAP_MEDIA_DIR` or
`/var/mrmap/backend/media` with the `check_path_access` fallback to
`backend/media` — the fallback is why a runbook must read the value from the
running deployment instead of assuming the path. The compose volume behind it is
`backend-media`.

| ID | Prefix or root | Writer | Bound today | Notes |
| --- | --- | --- | --- | --- |
| F1 | `logs/` (the slow request dumps of #1390) | `system.logging.formatter.RFC5424Formatter` and every producer with `exc_info` | `system.tasks.delete_old_slow_request_dumps`, hourly at :05; age from `MRMAP_SLOW_REQUEST_DUMP_RETENTION_DAYS` (**14**), optional count cap; **either positive bound deletes the oldest eligible files, `0` disables that bound** | The count cap defaulting to `0` means age is the only bound most deployments have. {ref}`observability-inventory` row H6 keeps this sweep alive through the observability drain; do not retire it here. |
| F2 | `security_proxy/logs/` | the security proxy's `HttpRequestLog.body` / `HttpResponseLog.content` | **Nothing** — same finding as R1 | The files are proxied request and response payloads. Any report of this prefix must name counts and bytes only, never file names or paths. |
| F3 | `temporary_md_metadata_file/` | harvesting (#1237, #1295) | R4's sweeps | The only prefix with a measured size in the repository's own history. |
| F4 | `probe_responses/<app_label>.<model_name>/<pk>/response` | monitoring probes | R3's sweep | Names are fixed by the result, never by the remote response. |
| F5 | `xml_documents/<pk>/backup.xml` | `DocumentModelMixin.xml_backup_file`, written by `ObjectPersistenceHandler._save_xml_backup_file` (`registry/mappers/persistence/handler.py`), which saves under the fixed name `"backup.xml"` on every persisted document | Nothing which removes superseded backups | *Code-derived, unverified in a deployment:* `FileField.save` goes through the storage's available-name logic, so a name which already exists gets a suffix — and this writer does not take the old name away first. The service-update adoption path of `registry/models/update.py` does exactly that and says why in its comment ("away first, so the new bytes land under the same name: a colliding write would be stored under a fresh name"), which is the repository's own statement that the un-guarded direction spreads copies. A repeatedly harvested record can therefore keep more than one backup file while its row names only one, and nothing deletes the file when the row goes — with one exception since #1505:
a candidate service row which the update-job retention policy retires goes
through the two-phase protocol of #1501, which writes the intent while the row
still names the bytes and removes the file after the commit. **Hypothesis to measure, not a defect**: `du` per record directory plus `manage.py check_xml_backups` (which answers the inverse, a row naming a missing file) settles it. Note also that these files are *public media* — `MEDIA_PRIVATE_SUBPATHS` deliberately excludes them — so a cleanup here touches what the map clients and download links open. |
| F6 | `BackgroundProcessLog/<process pk>/<filename>` | `extented_description` of a background process log | Cascades with R5's purge, names collected first | Bounded while the retention is non-zero. |
| F7 | `ext_auth_keys/` | `ServiceAuthentication.key_file` and the extended-auth keys | Bounded by configured services; **never swept, never overwritten by a policy** | Credential material. Guarded from the media route by `MEDIA_PRIVATE_SUBPATHS` (`system/views.py`). A storage report must name this prefix's size only; a name or path here is a secret. |
| F8 | `FILE_IMPORT_DIR` (`/var/mrmap/import`, volume `backend-import`) | the filesystem import of #1474 | Consumed by the import | Residue from failed or abandoned imports is a *possible* orphan source; unmeasured. |
| F9 | `LOG_DIR` (`/var/log/mrmap`, volume `backend-log`) | Django's rotating file handlers | `LOG_FILE_MAX_SIZE` 20 MB × `LOG_FILE_BACKUP_COUNT` 5 per handler — a hard bound in `settings.py` | Bounded; listed so a disk finding is not attributed to the wrong volume. |
| F10 | `celery-state` (`/var/run/celery`) | worker pidfiles, beat heartbeat | Ephemeral per boot | The beat healthcheck reads the heartbeat's mtime; deleting it while beat runs is a liveness bug, not a cleanup. |
| F11 | `preview_images/<pk>/<filename>` | `MapContextLayer.preview_image` (`registry/models/mapcontext.py`), and `preview_image` of `MetadataRecord` and `LayerMetadata`, which have no `upload_to` at all and therefore land **flat in `MEDIA_ROOT`** | Nothing — Django keeps the previous file when a field is re-assigned, and no signal or task takes it back | Same overwrite-leak shape as F5, and the same need to be measured before it is called a defect. Two things make it worth a baseline entry: the per-layer directory grows with every image a layer was ever given, and the flat default `upload_to` means record images are mixed into the media root's top level, so a `du` of the named prefixes alone cannot attribute them (the runbook counts the top-level files for that reason). There is no management command for these orphans — `check_xml_backups` answers XML only — so the measurement is a count of files against a count of rows which name an image. Public media, like F5. |
| F12 | `HarvestingLog/<harvesting job id>/<filename>` | `HarvestingLog.extented_description` (`registry/models/harvest.py`), the long description of one harvesting log line, stored per **job** directory, never per log row | Cascades with the **job**, not with a clock | The rows of R9 have no window, so neither do these files: an old harvesting run keeps its stored descriptions for the life of the deployment. Any R9 candidate must collect these names before its rows go, the way R5's purge does. |

## Caches, broker, results and native stores

| ID | Store | Bound today | Semantics an audit must not blur |
| --- | --- | --- | --- |
| C1 | Redis cache `default` (`{BROKER_URL}/1`, `django_redis.cache.RedisCache` with the zlib compressor) | Every first-party writer passes a finite timeout; the instance is bounded by `maxmemory` from `REDIS_MAXMEMORY` (compose default `768mb`) with `maxmemory-policy volatile-lru` from `docker/redis/redis.conf` | Eviction under `volatile-lru` only ever touches keys that *have* a TTL. `extras/schema_views.py` is the only writer in the backend which passes `timeout=None`, and it writes to `caches["local-memory"]` for exactly that reason — an unbounded key in the shared instance would be neither expired nor evictable. No `TIMEOUT`, `KEY_PREFIX` or `VERSION` is configured, so the timeout is the writer's responsibility, and `IGNORE_EXCEPTIONS` is deliberately off so a cache failure is loud. A `0` here is never "keep forever": a key with no TTL is not bounded by a timer at all. |
| C2 | Redis broker and result backend (`{BROKER_URL}/0`, `CELERY_RESULT_EXPIRES` 24 h) | Results expire; **broker table-0 lists have no expiry and are not eviction victims** — that is why `volatile-lru` is the policy | A stuck consumer turns the broker into a growth driver. That is an operational incident with a queue-depth symptom, not a retention setting, and no TTL should be added to a queue. Redis persists RDB snapshots into `mem-db-data`. |
| C3 | The capacity and realtime caches: capacity snapshot (`CAPACITY_SNAPSHOT_TTL_SECONDS` 900, stored at triple the TTL) and topology (`CAPACITY_TOPOLOGY_CACHE_SECONDS` 60) and demand fingerprint (`CAPACITY_FINGERPRINT_CACHE_SECONDS` 30) in `backend/system`, the task performance export's window cursor, the websocket ticket of `backend/notify/ws_ticket.py` (10 s) and the lease keys of `backend/extras/locks.py` | All finite and all written with an explicit timeout; the locks pass `max(1, ceil(lease))`, the export cursor passes its own TTL rather than relying on django-redis' 300 s default | Cached material, not durable state: shrinking or dropping any of it costs a rebuild, never information — which is why these are the only entries a deployment may clear to reclaim space without a policy decision. `RESPONSE_CACHE_TIME` (1800) is *defined* in `settings.py` and read by no code at all; it is recorded so nobody mistakes it for a live TTL of a cache which is not there. |
| C4 | `db-data-19` (the PostgreSQL 19 cluster) | `retentionPeriod` of nothing — PostgreSQL keeps what it is told | The three sizes are different questions: `pg_database_size` is the database's own bytes, `pg_total_relation_size` is the allocated relation including TOAST and indexes, and the volume's `du` is what the host pays for, including WAL and files PostgreSQL cannot see. Dead tuples are **reusable space, not reclaimed space**: a table which grew and was emptied keeps its high-water mark, so a retention sweep's first effect is reusable, not smaller. The previous `db-data-18` volume remains unmounted for explicit manual migration or restore and is outside the current backup profile. |
| C5 | `vlogs-data` | `-retentionPeriod=14d` | The store reclaims, but `du` shrinks on the store's own schedule. |
| C6 | `vm-data` | `-retentionPeriod=${VICTORIA_METRICS_RETENTION:-90d}` | Same. |
| C7 | `vt-data` | `-retentionPeriod=${VICTORIA_TRACES_RETENTION:-7d}` plus `-retention.maxDiskSpaceUsageBytes=${VICTORIA_TRACES_MAX_DISK_USAGE:-10737418240}` | The only native store in this project with both a time and a size bound. |
| C8 | `grafana-data` | None | Dashboards and provisioning; small by nature, but it is a named volume an unexplained `du` gets blamed for. |
| C9 | Host container logs (`json-file`, capped where the compose profile sets `max-size`) | Per the observability profile | {ref}`compose-profiles` states the retention question for these belongs to #1497; recorded here so the boundary is explicit rather than implied. |

## What is not a candidate

- **Live state**: services, metadata records, layers, contacts, licences, mime
  types, role definitions and their M2M relations. They shrink when the
  deployment deletes content, never on a clock.
- **Shared reference tables** (`registry_keyword`, `MimeType`, `Style`,
  `ReferenceSystem`, `TimeExtent`): shared by many records; a delete is a
  content decision with a cascade shape.
- **Historical/audit state**: the history tables of R10 and the monitoring rows
  of R2. These need a stated accountability decision before any window.
- **Orphans**: files whose row is gone (F5) and grants whose object is gone
  (R14). An orphan sweep is a correctness fix, and the two need different code:
  the media orphan question is answered from the storage side, the grant
  question from the catalog side.
- **Already retired**: the ETF conformity family, dropped by
  `registry/migrations/0062_retire_conformity_check_family.py` under #1527/#1530,
  and the statistics materialized views of #857, dropped by
  `registry/migrations/0026_drops_the_statistics_materialized_views.py`. If a
  baseline still sees such a table, the deployment is not on this develop.

## Findings in risk order

1. **R1/F2 — the security proxy logs have no bound at all** and hold proxied
   payloads while pinning users with `PROTECT`. This is the only unbounded
   writer of sensitive content, so it is the only one which is a privacy finding
   as well as a disk finding.
2. **R2/R9/R8/R10 — four row families grow for the life of the deployment**
   (monitoring runs and results, harvesting runs, update jobs, audit history).
   Three are bounded by a domain screen's expectations, one is the audit trail.
3. **The incident history hangs off three of them by `CASCADE`.**
   `notify_operationalincident` names a concrete monitoring run, a harvesting
   job or an update job with `on_delete=CASCADE` (`backend/notify/models.py`):
   a sweep which deletes such a job deletes the operator's record of the
   incident it raised. A retention window on R2, R8 or R9 is therefore an
   audit-trail decision before it is a disk decision, and its tests must say
   what happens to the incident, not only to the row count.
4. **R11/R12 — expired tokens and sessions are never taken back.** Cheap, low
   blast radius, native commands exist.
5. **F5/F11/F12 — the media-side leak family**: a re-assigned file field keeps
   the previous file, a document backup may be re-saved under a fresh suffix per
   harvest, and a deleted record leaves its trees behind. All three need
   measurement before they are called defects, and all three are public media,
   so a cleanup is visible to the frontend.
6. **Sweep cost, not size**: R5's per-instance post_delete fan-out, the missing
   window indexes on R1 and R2, and the audit tables of R10 which have no
   day-level index at all are what make a large first purge dangerous on a
   production host. The shape of the first run is a rollout constraint for #1499.
7. **Bounded already**: R3–R7, F1, F6, F9, C1–C7. Recording these as bounded is
   part of the deliverable — an inventory which only lists problems invites a
   policy on a table that does not need one.

## Unresolved decisions

Recorded as gates in
[ADR-0004](../design/decisions/ADR-0004-retention-and-storage-growth-policy.md)
and not settled here: whether each of R1, R2, R9, R10 gets a TTL and what
its floor is (R8's is registered by #1505 as a preview-only policy, with the
review-record boundary held by the model's guards and the operator opt-in as the
remaining step); whether a per-category row-count floor or a total-size floor is
correct; whether audit and history content may be deleted at all and on what
evidence; how the coverage of a sweep is shown to an operator; whether the
media-side orphan question (F5) belongs to this issue or to a document-lifecycle
issue; and the overlap with #1499, #1775/#1776 (H6 and C2 both pin the same
dumps and the attempt table), the ETF gate of #1528 and the harvest accounting
which #903 puts on R9.

## Reusing evidence instead of re-deriving it

- {ref}`observability-inventory` — rows H6 (the dump sweep and its two bounds)
  and C2 (the attempt table's non-droppability) are the authoritative wording
  for those two; this page cites them rather than restating them.
- {ref}`celery-task-orm-audit` — the writer and ORM evidence for the sweeps,
  including the proxy-log finding, was produced there.
- {ref}`development-environment` — the per-variable reference for every
  `MRMAP_*` retention knob, including the harvest window of #1237/#1295 and its
  measured 849k files / 24.4 GB.
- {ref}`etf-conformity-retirement` — why the conformity tables are out of scope
  and who owns the remaining retention question of that family (gate #1528).
- {ref}`compose-profiles` — the container-log retention boundary.
- **The repository's evidence for #903 is the harvest snapshot accounting, not
  a privacy scope**: ``registry/querys/harvest_history.py`` and
  ``registry/models/harvest.py`` use it for "a harvest is complete when its
  snapshot is accounted for". That is a constraint on R9 — a sweep which takes
  the rows a completed run's snapshot math reads would silently make past
  harvests look incomplete — and it is recorded here as such. Nothing in this
  repository states a privacy requirement under that number, so this page does
  not invent one; where a privacy boundary for R1/F2 is needed, it is an open
  input from the maintainers, named as a gate in the ADR rather than assumed.

## Reproducing this audit

[Storage baseline operator runbook](../administration/storage-baseline-operator-runbook.rst)
holds the exact read-only commands behind every "unmeasured" above: native
PostgreSQL size and statistics functions with a statement timeout and an
operator-side overall timeout, and `du` / `df` / `df -i` against explicit known
roots with a practical timeout. It also states the two-sample rule: a growth
rate needs two comparable samples, and a single baseline answers size and not
growth. Nothing there writes to a database, and nothing there is a new tool —
the runbook adds no script to `scripts/`, because the platform's storage
readings are the same `psql` and coreutils a host operator already has.

## Representative fixture and expected deletion behaviour

No new reader, fixture factory, CLI or monitoring implementation is added. The
repository's own suites are the contract a future sweep must satisfy, and each
of them is derived from the behaviour it protects rather than from the sweep's
implementation:

| Category | Existing suite | Deletion and reference behaviour it pins |
| --- | --- | --- |
| Bounded job history (R5/F6) | `backend/tests/django/notify/test_retention.py` | Only processes which decided about themselves go, only past the window; their log entries and stored files go with them; `retention_days = 0` purges nothing; the result summary is what the beat log and result report. |
| Deletion announcement (R5) | `backend/tests/django/notify/test_process_delete_signals.py` | A bulk delete — explicitly the retention sweep — delivers the websocket announcement per collected instance, with every stored field present. |
| Row survives, body goes (R3/F4) | `backend/tests/django/registry/tests_monitoring_response_artifacts.py` | Capture, the authenticated artifact route, and the sweep which clears the body and the name while the result row and its recorded size and content type stay; a name whose file the storage lost is cleared too. |
| Harvest backlog (R4/F3) | `backend/tests/django/registry/tasks/tests_harvest_temp_file_cleanup.py` and `tests_cleanup_temporary_harvest_files_command.py` | Only ended runs, rows before files, bounded and repeatable continuations, and nothing outside the temporary tree of the run it was called for; inside the retention window the run stays as retry material. |
| Cascade shape (R1/R2/R14) | `backend/tests/django/registry/tests_monitoring_cascade_baseline.py`, `tests_guardian_object_permission_tables.py` | What a delete takes with it and what it must not reach; a grant which is answered from its own table must not survive in the shared one. |
| Bounded samples (R7) | `backend/tests/django/system/test_capacity_telemetry.py` (bounding of the attempt samples) and `test_slow_request_dumps.py` (age and count bounds of F1) | The two-bound semantics of the dump sweep and the flag-then-expire-then-cap order of the attempt sweep. |
| Orphan reference reporting (F5) | `backend/registry/management/commands/check_xml_backups.py` with `backend/tests/django/registry/tests_check_xml_backups_command.py` | The repository's existing answer to "the row names a file the storage does not hold" — the inverse direction of the orphan question, and the natural place a storage-side answer starts. |

A future policy for any row above is accepted with a test in the suite it
belongs to, asserting the forbidden direction too: that an unfinished row, an
active incident, a protected reference and a file another row still names all
survive the sweep.
