.. _system-recovery-poc:

=======================================================
System recovery: Restic/resticprofile proof of concept
=======================================================

.. sidebar:: Issue #1746

    Part of epic #1745 (system recovery), issue #1746: validate the selected
    off-the-shelf backup architecture — Restic driven by resticprofile — on a
    representative MrMap Compose stack and inventory the persistent state a
    restore needs. The engine choice is the epic's decision; this issue proves
    it works and states its limits. No MrMap runtime code changes: the
    integration is host-side only.

    This page is a **validation record, not a tool**. The machine-readable
    inventory, policy, version matrix and privilege boundary live in
    ``scripts/system_recovery.json``; the PoC assets are
    ``scripts/system_recovery/resticprofile.profile.yaml``,
    ``scripts/system_recovery/stage_volumes.sh`` and
    ``scripts/system_recovery/run_poc.sh``; the offline validator is
    ``scripts/system_recovery_poc.py`` with its suite
    ``scripts/test_system_recovery_poc.py`` (run by ``scripts/check_repo_tooling.sh``).

Three kinds of statement are kept apart, as on
:doc:`epic-integration-validation`:

* **measured** — a command was run and its result is quoted.
* **validated** — the offline validator observes a property that matches a row
  of the inventory. Every validated line names the check id of
  ``scripts/system_recovery_poc.py`` that observes it, so a reader can re-run
  the check rather than trust the sentence.
* **not validated here** — what this issue deliberately leaves to the live run
  on a docker host, and why the gap is stated rather than papered over.

Status of this validation
=========================

The agent runner family that produced this deliverable has **no docker
daemon** (AGENTS.md: no services on the runner), so no size, downtime or
restore-duration figure is stated on this page. ``scripts/system_recovery.json``
records every such figure with status ``pending_live_run``, the committed
evidence ``docs/source/development/evidence/system-recovery-1746-report.json``
mirrors that status, and the validator check ``evidence-honest`` refuses to let
a pending figure be reported as measured. The numbers belong to the first run
of ``scripts/system_recovery/run_poc.sh`` on a docker host (see
`Reproducing the live proof`_); when it passes, its report replaces the pending
entries and this page quotes them.

What is validated here (offline, deterministic)
================================================

``python3 scripts/system_recovery_poc.py`` — exit 0 when every property below
holds against the committed reality:

``inventory-classifies-every-volume``
    Every named volume of ``docker-compose.yml`` is classified exactly once in
    the inventory — include, exclude-with-reason, or legacy-unmounted — and the
    inventory names no volume the Compose file does not declare. A future
    service adding a volume cannot silently drop out of the backup scope.

``mounted-volumes-match-decisions``
    Included volumes are really mounted by services
    (``backend-media``, ``backend-import``, ``celery-state``, ``db-data-18``,
    ``mem-db-data``, plus the conditional ``grafana-data``); the legacy slots
    ``db-data`` and ``db-data-17`` stay declared-but-unmounted.

``cold-policy-in-hooks``
    No unsupported live PGDATA copy: fatal pre-backup hooks stop the writer
    services (``backend``, ``celery-beat``, ``celery-worker``, ``postgis``,
    ``redis``) and a second fatal hook asserts no writer container is still
    running before anything is staged. ``post-run-success`` **and**
    ``post-run-error`` hooks bring the stack back up, so a failed backup never
    leaves the deployment down. The database volume (``db-data-18``) and the
    broker's RDB store (``mem-db-data``) are the rows marked ``cold_backup``.

``no-inline-secrets`` / ``secret-custody-complete``
    The profile references the repository only via ``password-file`` (0600,
    outside the project). Every credential the production Compose file demands
    via ``${VAR:?}`` — ``DJANGO_SECRET_KEY``, ``DJANGO_ADMIN_USER``/``PASSWORD``,
    ``DB_USER``/``DB_PASSWORD``, ``REDIS_PASSWORD``, ``PGADMIN_PASSWORD``,
    ``GRAFANA_ADMIN_USER``/``PASSWORD``, plus the required configuration
    ``EXTERNAL_BASE_URL``/``EXTERNAL_PORT`` — has a named custody item; there
    is no custody item for a variable that is not required. No secret *value*
    appears anywhere in the inventory, the profile or the evidence.

``file-backed-credentials-covered``
    ``backend-media`` is included and flagged: it carries
    ``MEDIA_ROOT/ext_auth_keys/...`` — the Fernet key files of
    ``registry/models/security.py`` that decrypt every stored external-service
    credential. The DB alone holds ciphertext that is useless without these
    files, so excluding the volume would orphan every credential the restore
    brings back. The check also reads ``backend/registry/models/security.py``:
    if the key storage ever moves out of ``MEDIA_ROOT``, the inventory goes red.

``privilege-boundary``
    The backup actor is a dedicated host user in the ``docker`` group only —
    no root shell, no sudo, no direct read of ``/var/lib/docker/volumes``:
    staging happens through ``docker run -v <vol>:/src:ro`` containers (see
    below). Backend processes run as UID/GID **1000:1000**
    (``mrmapuser``/``mrmapgroup`` per ``docker/backend/alpine.Dockerfile``,
    verified by the check); a restore must preserve that ownership and the
    live run records ``stat -c '%u:%g'`` before and after. The stack's only
    root container is the docker-api sidecar (``user: "0:0"``), which is
    stateless and out of scope.

``deployment-matrix-and-pins``
    Supported deployments: the production file alone (full), plus
    ``docker-compose.lightweight.yml`` and ``docker-compose.prebuilt.yml``
    overlays. The development/CI overlays (``docker-compose.dev.yml``,
    ``.vscode``, ``.test-low-memory``, ``.prebuilt-frontend``) hold no durable
    state and are excluded as a set — the check refuses a Compose file on disk
    that is in neither set. Tools are pinned exactly: restic ``0.19.0``
    (image ``restic/restic:0.19.0``), resticprofile ``0.34.0`` — the pairing
    resticprofile declares tested upstream; the actual pair and every source
    image digest are recorded by the live run, never assumed.

``runner-cleanup-is-job-owned``
    The host may not be damaged by a PoC run (the review's blocking demand):
    the runner's *executable* lines are read, so no rule can be satisfied by a
    comment. It must fail closed on a pre-existing project or volume name
    before it mutates anything or installs its cleanup trap; every
    ``docker volume create`` must carry the run's ownership label and register
    the volume; the single ``docker volume rm`` must sit behind an ownership
    re-read and a fail-closed refusal; ``compose down -v`` must be guarded by
    this run having started the stack; restore volume names must carry the
    project *and* the run id; no cleanup may sweep resources it did not create;
    ``create``/``remove`` helpers may only address the restored set, never the
    live volumes of the stack; and the staging hook must resolve those live
    volumes through Compose's own labels rather than guess a name. The suite
    plants each violation and asserts the gate goes red.

``evidence-honest`` / ``record-wired``
    The evidence file keeps the pending status consistent with the inventory,
    carries no secret-shaped content (only names, digests, numbers), and this
    page is registered in the development index and names its artifacts.

The integration design (minimal, host-side)
===========================================

No MrMap code change. Four host-side pieces, each doing one thing:

``scripts/system_recovery/resticprofile.profile.yaml``
    the ``mrmap-cold`` profile: repository + ``password-file``, exclude list,
    ``keep-last: 3`` retention (the reproducible proof of one full snapshot
    plus two incrementals; a real keep policy is the operator's promotion
    decision), nightly schedule shape, and the hook chain that *is* the cold
    policy.

``scripts/system_recovery/stage_volumes.sh``
    reads the include set from ``scripts/system_recovery.json`` — the single
    authoritative classification — and stages each volume into
    ``$MRMAP_SR_STAGING/volumes/<vol>`` through read-only ``docker run``
    mounts. The docker volume behind a Compose volume is resolved from the
    labels Compose itself sets (``com.docker.compose.project`` and
    ``com.docker.compose.volume``), never guessed from a naming convention:
    a guessed name would be auto-created empty by ``docker run -v`` and the
    backup would prove nothing. It also copies the deployment's ``.env`` into
    ``config/`` with mode 0600 (credential custody). restic then reads only
    the staging tree.

``scripts/system_recovery/run_poc.sh``
    the disposable-stack proof: seeds durable state (a random file in media and
    import, 1000 probe rows), runs three cold backups via
    ``resticprofile run mrmap-cold`` — the full snapshot, an incremental after
    a second set of writes, and a second incremental after a third set —
    restores the last snapshot into fresh per-run volumes, boots postgis on the
    restored copy through a Compose ``external`` volume override (the live
    database volume of the stack is never mutated, so the proof cannot be a
    freshly initialised cluster), and verifies digests, ownership and row
    counts; it writes the evidence report and exits red on any mismatch. Host
    safety comes first: it fails closed on a pre-existing project or a
    pre-existing volume name *before* it creates anything or installs its
    cleanup trap, labels every volume it creates with its run id, registers
    them, and removes only those after re-reading the ownership label. It
    never sweeps resources it did not create, and ``compose down -v`` runs only
    for a project this run started. It refuses to run without docker, and
    preflight-fails on an uncommitted ``docker/`` state (a dirty deployment is
    not restorable).

``scripts/system_recovery_poc.py`` (+ its suite)
    the offline binding above; the suite additionally plants a fake measured
    report and a secret-shaped report and asserts the validator goes red, so
    the guarantees are tested, not just stated.

RPO and RTO, stated not papered over
====================================

* **RPO**: one cold snapshot per schedule interval. Everything written between
  two snapshots is lost on restore — that is the cost of the no-live-PGDATA
  rule, and the schedule interval is the operator's lever.
* **RTO**: the live run measures ``restore_seconds`` (restic restore of the last
  snapshot into the per-run fresh volumes) and ``stack_back_up_seconds`` (until
  ``pg_isready`` is green on the restored volume), and each of the three cold
  runs records its wall seconds plus ``restic stats`` — the size the full
  snapshot took and what each incremental added on top. No figure is claimed
  before that run.

Reproducing the live proof
==========================

On a host with docker, as the backup actor (docker group only):

.. code-block:: console

    $ export COMPOSE_PROJECT_NAME=<disposable-name>       # AGENTS.md ownership rule
    $ export MRMAP_SR_REPO=<dir>                          # the restic repository
    $ export MRMAP_SR_PASSWORD_FILE=<0600 file>            # restic key, outside the project
    $ scripts/system_recovery/run_poc.sh system-recovery-report.json

    $ resticprofile --config scripts/system_recovery/resticprofile.profile.yaml check mrmap-cold

The runner owns its whole lifecycle: it addresses only its own project
(``-p "$COMPOSE_PROJECT_NAME"``), aborts before creating anything — and before
installing its cleanup trap — if that project already has containers or if a
volume name it would create already exists, names every volume it creates
after the project *and* the run id (so concurrent runs cannot collide), labels
them with that run id, and removes only those after reading the ownership label
back. It never sweeps resources it did not create, and the live volumes of the
stack are never mutated: the restore boots postgis on the restored copy through
a Compose ``external`` volume override. It prints PASS only when the restored
digests, ownership and row counts match.

Upstream limitations (as observed, restic 0.19.0 / resticprofile 0.34.0)
=========================================================================

* restic has **no PostgreSQL quiescing** — copying a running PGDATA is
  unsound by design, hence the cold hook chain. Hot ``pg_basebackup``-style
  backup is an upstream gap, not a MrMap gap; the operator runbook's
  ``pg_dump`` guidance stays as the logical complement.
* resticprofile 0.34.0 declares restic 0.19 as its tested pairing; restic
  0.20.0 exists but its pairing is undeclared upstream, so the matrix pins the
  declared pair and records the actual one.
* restic preserves numeric UID/GID as scanned and does no id mapping — the
  restore must run as the same actor that scanned, which is why ownership is
  measured before/after rather than trusted.
* restic has no Compose awareness: the volume set is this inventory's job and
  the validator turns "new service, unclassified volume" into a red check.
* Scheduling needs the host scheduler to be able to run the backup user's
  jobs; the profile validates the schedule shape, the operator's host owns
  actual firing.
* A locked repository blocks a run until ``restic unlock`` (upstream lock
  design); every unlock is an operational signal, not something to script away.

Not validated here
==================

* **Sizes, cold-window duration, restore duration** (the acceptance criteria's
  "record backup sizes, acceptable downtime and restore duration"): these are
  properties of a docker host and are produced by the first ``run_poc.sh``
  run; committing them is a follow-up of epic #1745's rollout, not of this
  issue's offline scope.
* **Schedule firing** on a real host (systemd/cron permission of the backup
  user): owned by the operator promotion the epic's rollout decision owns.
* **Restore into a *different* PostgreSQL major**: out of scope — the restore
  replays into the image pinned by ``docker-compose.yml``; cross-major is
  upgrade-runbook territory.
* **Off-site repository mechanics** (restic ``copy`` to a second repository,
  key rotation drills): deliberate upstream capabilities the rollout decision
  configures; the PoC proves the local repository path end to end.

Related
===============

* ``docs/source/administration/release-operator-runbook.rst`` — the
  ``pg_dump``-based backup obligations this PoC complements.
* ``docs/source/administration/low-memory-operator-runbook.rst`` (issue #1624) —
  the deployment-mode inventory whose JSON + offline-suite pattern
  (``scripts/low_memory_deployment.json``) this deliverable follows.
