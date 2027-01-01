.. _backup-operator-runbook:

==========================
Backup operator runbook
==========================

.. sidebar:: Issue #1747 · epic #1745

    The operator-facing side of the optional backup add-on: what to set,
    what to run, what a run does and does not prove. It adds no engine of its
    own — the schedule, retention, integrity check, logging and failure hooks
    are resticprofile's, the snapshot engine is restic's, and the pairing
    (restic 0.19.0 on resticprofile 0.34.0) is the one the proof of concept of
    `#1746 <https://github.com/mrmap-community/mrmap/issues/1746>`_ validated
    in :ref:`system-recovery-poc`; which restic the digest-pinned image of
    this add-on bundles is recorded by a live run, never assumed. Nothing on
    this page takes a scheduled backup: that run waits for the lifecycle
    hooks of issue #1748.

A runbook for the human who runs MrMap and is answerable for the restore. It
is written as commands, not as a tool: everything below is ``docker compose``
plus the pinned resticprofile image, so it can be carried to a host the
platform does not own.

Nothing here is enabled by default. A deployment which never hears about this
page keeps exactly the stack it had — the add-on is one Compose file and
four variables, and the base ``docker-compose.yml`` does not know a backup
service exists.

Sources
========

- ``docker-compose.backup.yml`` — the one service the add-on adds, gated by
  the Compose profile ``backup``.
- ``docker/backup/resticprofile.yaml`` — the profile the container reads:
  repository, cache, retention, tags, exclusions, status file, hooks.
- ``scripts/backup_service_smoke.py`` (+ ``scripts/test_backup_service_smoke.py``)
  — the offline check which holds the add-on to its promises; it runs in
  ``scripts/check_repo_tooling.sh``.
- ``scripts/compose_profiles_smoke.py`` — the authority on which service
  belongs to which tier (#1614); it fails the build when this overlay and its
  classification drift.
- ``scripts/system_recovery.json`` — the single authoritative inventory: the
  pinned versions and the include set of volumes that are backed up.
- :ref:`system-recovery-poc` — the validation record, its measurements, its
  upstream limitations and the reason for the cold-window rule below.
- :ref:`release-operator-runbook` — the ``pg_dump`` obligations this add-on
  complements rather than replaces.
- :ref:`storage-baseline-operator-runbook` — the sizes a repository grows with,
  and how to measure them without a backup tool.

What the add-on is, and what it is not
======================================

It is one container on the digest-pinned official ``creativeprojects/resticprofile``
image — the identity of runner, version and digest is one decision, recorded
in ``scripts/system_recovery.json`` and cited in
``docs/source/development/evidence/backup-addon-resticprofile-1747.json`` —
which reads the stack's durable volumes **read-only** and writes snapshots to
an encrypted repository on storage the operator owns. It runs only when you
ask it to, and what it does when it runs is an inspection, not a backup.

Deliberately absent, each for a stated reason:

- **No schedule.** A file copy of a running ``PGDATA`` restored corrupted in
  the #1746 record; restic has no PostgreSQL quiescing. Until #1748 has
  verified pre-freeze and post-thaw lifecycle hooks, a backup is an operator
  decision taken with ``run``, never a timer's. ``backup_service_smoke.py``
  goes red if any ``schedule``/``cron`` key appears in either file.
- **No Docker socket.** The runner asks the daemon for nothing; it reads
  volumes Compose already mounted and talks to its repository and nothing
  else. It is on no application network either, so it sits beside neither
  Django nor Redis.
- **No dependency on the application.** There is no ``depends_on``: inspecting,
  checking and listing a repository must work while the stack is down — that
  is precisely when the answer matters most.
- **No custom scheduler, catalog or notifier.** Scheduling, retention,
  verification, logging and failure notification are resticprofile's own
  features; the profile configures them and adds nothing.
- **No credential in the repository.** The profile references a password
  *file*; no password, key or token value appears in any tracked file, image
  layer or environment variable.

Before you start
================

Four locations belong to you, outside this checkout, and the overlay demands
each of them by name. They are separate on purpose: configuration, cache and
repository have different lifetimes and different blast radii, and the cache
is the only one of the three that is disposable.

.. list-table::
   :header-rows: 1
   :widths: 30 26 44

   * - variable
     - mounted at
     - what it holds
   * - ``MRMAP_BACKUP_CONFIG_DIR``
     - ``/etc/resticprofile`` (read-only)
     - ``resticprofile.yaml``, i.e. ``docker/backup/resticprofile.yaml``
       copied or symlinked into place. Read-only: the runner never edits its
       own policy.
   * - ``MRMAP_BACKUP_CACHE_DIR``
     - ``/var/cache/resticprofile``
     - the restic cache **and** the status file. Writable, disposable: losing
       it costs a re-scan and reads as "no known-good run", which is the safe
       direction of failure.
   * - ``MRMAP_BACKUP_REPO_DIR``
     - ``/repositories``
     - the restic repository (the profile uses ``/repositories/mrmap``).
       Writable, and not on the source host alone in production.
   * - ``MRMAP_BACKUP_PASSWORD_FILE``
     - ``/run/secrets/restic_password`` (read-only)
     - one file, mode ``0600``, holding the repository password. Outside the
       checkout, outside any volume the stack writes to.
   * - ``MRMAP_BACKUP_TZ``
     - environment only
     - the timezone the runner's own clock reads, and the one resticprofile
       would evaluate schedules in; the overlay defaults it to ``UTC`` on an
       Alpine image carrying a timezone database (the Dockerfile citation and
       the live probe of evidence ``backup-addon-resticprofile-1747.json``).
       Irrelevant while no schedule exists, worth setting before #1748.

Each of the first four is required with ``${VAR:?…}``, so a missing one
refuses the run and names the variable instead of quietly defaulting into the
project directory. That behaviour is one of the things
``scripts/backup_service_smoke.py`` asks of a host with docker.

.. code-block:: console

    $ sudo install -d -m 0700 /etc/mrmap/backup /var/cache/mrmap-backup
    $ sudo install -m 0600 /dev/null /etc/mrmap/backup/restic_password   # then edit it
    $ cp docker/backup/resticprofile.yaml /etc/mrmap/backup/resticprofile.yaml
    $ export MRMAP_BACKUP_CONFIG_DIR=/etc/mrmap/backup
    $ export MRMAP_BACKUP_CACHE_DIR=/var/cache/mrmap-backup
    $ export MRMAP_BACKUP_REPO_DIR=/srv/mrmap-backup
    $ export MRMAP_BACKUP_PASSWORD_FILE=/etc/mrmap/backup/restic_password

Custody of the password is yours, and it has to stay independent of the
machine it protects. Restic encrypts with a key derived from this single
password; there is no backdoor and no second factor. Keep the password — and
the ``restic key`` recovery keys you add right after initialization — in your
password manager or secrets vault, off this host. A repository whose only
password copy lives on the source host protects nothing from the incident the
backup exists for, and a lost password is a lost repository:
``backup_service_smoke.py`` fails if a credential-shaped value or file ever
turn up beside the profile.

Enable, disable, and what "enabled" means
=========================================

The service lives in the Compose profile ``backup``, the same opt-in seam
#1614 established for the lightweight tier. Layering the file is not
activation; the profile is.

.. code-block:: console

    # nothing at all happens to the stack - the runner is not part of `up`
    $ docker compose -f docker-compose.yml -f docker-compose.backup.yml up -d

    # activation means naming the profile explicitly
    $ docker compose -f docker-compose.yml -f docker-compose.backup.yml \
        --profile backup run --rm backup

Without ``--profile backup`` the runner does not exist as far as Compose is
concerned. To go back, stop using the overlay: no base file was changed, no
volume was created by it, no service was added to the default set, so removing
the two ``-f`` arguments restores the previous deployment exactly. The
container has ``restart: "no"`` — a run which cannot reach its repository
fails once with a red exit code rather than looping against it.

The default command of the service is ``check``. Activating the profile
therefore verifies the repository; it never writes a snapshot. Snapshots,
initialization, forgets, prunes and restores are all explicit ``run``
arguments, which is the seam ``backup_service_smoke.py`` guards: a default
command containing ``backup``, ``init``, ``forget``, ``prune`` or ``restore``
is reported as a violation.

Initialize once, then inspect freely
====================================

A repository is created by you, on purpose, on storage you chose. Do it before
the first backup, and do the first one yourself, while you are watching.

.. code-block:: console

    # 1. create the repository (fails harmlessly if it already exists)
    $ docker compose -f docker-compose.yml -f docker-compose.backup.yml \
        --profile backup run --rm backup --name mrmap init

    # 2. add a recovery key so the first password is not the only way in
    $ docker compose -f docker-compose.yml -f docker-compose.backup.yml \
        --profile backup run --rm backup --name mrmap key add

    # 3. inspect without the application: the default command is check
    $ docker compose -f docker-compose.yml -f docker-compose.backup.yml \
        --profile backup run --rm backup                     # restic check
    $ docker compose -f docker-compose.yml -f docker-compose.backup.yml \
        --profile backup run --rm backup --name mrmap snapshots
    $ docker compose -f docker-compose.yml -f docker-compose.backup.yml \
        --profile backup run --rm backup --name mrmap check --read-data-subset=5%

None of those needs Django, Redis or a running stack — stop the stack, run
them, and they still answer. That is the acceptance criterion behind the
missing ``depends_on``, and it is also how you verify a restored repository
before trusting it. ``--read-data-subset`` re-reads real packs rather than
only the index, so a repository which merely *looks* healthy cannot survive
it; schedule the deeper ``check`` variants on your own cadence.

If a run stops mid-way (a lost connection, a ``Ctrl-C``, a killed container),
restic leaves a lock and later runs wait for it. Do not auto-unlock from
tooling: run ``restic unlock`` yourself once you have confirmed no other run
is alive, and treat a lock you did not cause as an operational signal.

Taking a backup is a quiesce decision
=====================================

The #1746 record is blunt about the shape of a safe snapshot: restic copies
files; it does not freeze a database. A hot copy of ``PGDATA`` was restored
corrupted during the proof. So a real backup of the database volume is taken
with the writers stopped, which is a short, planned, observable window:

.. code-block:: console

    # announce it, then stop every writer of the included volumes: all of
    # policy.writer_services from scripts/system_recovery.json (the checker
    # fails if one is missing here) plus the UI services that hold their
    # state - flower and pgadmin keep connections against the stopping stack
    $ docker compose stop backend celery-worker celery-beat redis flower pgadmin
    # the database must be the last thing still holding the volume open
    $ docker compose stop postgis

    # the snapshot itself - retention runs with it (retention.after-backup)
    $ docker compose -f docker-compose.yml -f docker-compose.backup.yml \
        --profile backup run --rm backup --name mrmap backup

    # back up, and wait for the healthchecks rather than for the clock
    $ docker compose up -d --wait

Three things make that window acceptable rather than reckless: the runner is
bounded (``deploy.resources.limits``: one CPU, 1 GiB) so a check or a pass
cannot starve the serving stack; every source mount is ``:ro`` so a backup
tool cannot write into live state even if its own logic is wrong; and the
cold window is *measured* rather than estimated — time it, and keep the number
next to the RPO you promised. The logical complement stays in the release
runbook: a ``pg_dump`` of the same database is the artifact you reach for when
a file-level copy turns out to be the wrong tool.

The include set is not yours to improvise and not this file's to duplicate. It
is the ``decision: include`` rows of ``scripts/system_recovery.json`` — media,
imports, Celery state, the PostgreSQL data directory, memcached and the
Grafana data volume — mounted read-only under ``/mnt/*``. A new service with
an unclassified volume is what the #1746 validator turns red; adding a mount
here that the inventory does not include, or dropping one it does, is what
``backup_service_smoke.py`` turns red. If a directory must stay out of a
snapshot, drop a ``.mrmap-no-backup`` file into it: the profile excludes any
directory holding one, which keeps the exception with the data rather than in
the policy.

Retention, and the copy that must never be alone
================================================

Retention is resticprofile's ``forget`` section, applied after each successful
backup and followed by a prune of packs no remaining snapshot references. The
committed policy keeps 14 dailies, 8 weeklies, 6 monthlies and everything from
the last 30 days, tagged ``mrmap`` so provenance is readable from the snapshot
itself.

Two verified facts about restic's ``forget`` are the reason this policy can be
trusted with a lone repository, and ``backup_service_smoke.py`` refuses a
profile without them — both are cited line by line in
``docs/source/development/evidence/backup-addon-resticprofile-1747.json``:

- ``forget`` refuses an empty policy: with no ``--keep-*`` rule at all it
  aborts with "no policy was specified, no snapshots will be removed", so the
  non-empty ``keep-*`` set is the guard that retention cannot silently forget
  everything — and the checker fails any retention rule outside the flags
  restic v0.19.0 actually has;
- within a group, restic keeps the *oldest* snapshot additionally whenever a
  keep count leaves slots unassigned, so a group cannot be thinned to nothing
  while its keep rule still applies.

There is deliberately no ``keep-policy`` cited here: resticprofile 0.34.0 has
no such key, retention is restic's own per-group ``--keep-*`` policy, and a
key the engine does not have guards nothing.

``retention.force`` — and restic's ``unsafe-allow-remove-all``, the one
spelling under which even an empty policy removes snapshots — override those
safeguards, so the check reports either as a violation. These are the only
things here that can strand a deployment. Never set either to make a red run
go green.

Preview before you trust any change to the policy — this is the command that
answers "what *would* disappear" without touching anything:

.. code-block:: console

    $ docker compose -f docker-compose.yml -f docker-compose.backup.yml \
        --profile backup run --rm backup --name mrmap forget --dry-run

Read the list, then compare it against the snapshots you would actually want
back. Run it after every edit to ``retention``, and before promoting a policy
from a local test repository to a production one.

Local test repository versus production storage
===============================================

The same overlay serves both, and the difference is one variable — which is
exactly why it has to be a deliberate one.

For local development and CI, point ``MRMAP_BACKUP_REPO_DIR`` at a disposable
directory on the dev host (an ``mktemp -d`` directory is fine). It exercises
init, backup, list, check, forget and a restore on a real encrypted repository
with real data, and it can be deleted afterwards. It is **not** a backup: the
repository shares the host, the hypervisor and the operator's mistakes with
the data. Never point a development repository at production credentials, and
never let a rehearsal repository's path be the one the runbook's freshness
alert reads.

For production, the repository must survive the loss of the source host:
off-host storage (a mount from a NAS or a second machine) or a restic backend
restic supports natively — S3, SFTP, rest server. Keep a second copy: restic's
own ``copy`` to a second repository is the supported way, and key rotation is
drilled, not assumed. Restic stores numeric UID/GID without id mapping, so
restore as the actor that scanned and verify ownership afterwards rather than
trusting it. Off-site mechanics were explicitly out of the #1746 offline
scope, so treat a first production ``copy`` as a rehearsal with its own
checklist.

Knowing whether the last run was good
=====================================

resticprofile writes a JSON summary of the last run to the ``status-file``
under your cache directory, after every run, good or bad. That file is the
machine-readable answer to "is this deployment still being backed up", and it
is what a freshness alert should read: compare its timestamp against a
threshold of your own choosing — a run older than the interval you promised
means you have no current backup, whatever the schedule believed.

A failed run is distinguishable from a healthy one by three independent
signals, so a silent failure needs a coincidence to stay silent:

- the ``status-file`` records the failed run;
- the profile's ``run-after-fail`` hook prints one greppable line per red run
  into the container log (``MRMAP-BACKUP-FAILED profile=mrmap exit=…``);
- the process exits non-zero, so an explicit ``run --rm`` fails in your shell.

A partial snapshot is a snapshot whose run did not finish; restic does not
produce a half-committed snapshot, so the absence of a success record plus the
failure line is the pair to alert on. A missing status file is *not* a good
sign — the cache is disposable, and its absence must read as "no known-good
run".

To get failure notifications, uncomment the ``send-*`` HTTP hooks at the bottom
of the profile and point them at a healthchecks.io/Watchgoose-style ping URL
or your own webhook. They ship commented out because a hook section with an
unset ``url`` is a configuration error in resticprofile, and an add-on that
starts failing on its own notification wiring is worse than one that is quiet
until you wire it.

Verifying the add-on itself
===========================

Offline, on any checkout, with no docker and no network:

.. code-block:: console

    $ python3 scripts/backup_service_smoke.py
    $ python3 scripts/test_backup_service_smoke.py
    $ bash scripts/check_repo_tooling.sh

The first answers whether the committed add-on still keeps each promise — its
profile gate, the digest-pinned image agreeing with the inventory and the
evidence file, every profile key inside the verified sets of
``docs/source/development/evidence/backup-addon-resticprofile-1747.json``
(resticprofile swallows unknown keys silently, so this is the only gate), the
read-only include set against the inventory, the three separate operator
locations, the required credential bindings, the absence of any schedule, the
retention guards, and the runbook's quiesce recipe stopping every writer
service the inventory names with postgis last. The second reproduces every
one of those failures against a synthetic configuration, so the rule is tested
rather than stated. Both print the docker-dependent checks as skipped on a
host without docker, which is the honest smaller count rather than a green
nobody measured. On a docker host the same checks additionally ask Compose
two questions in a throw-away project — unset operator variables must make
``docker compose config`` refuse the run and name the variable, set variables
must let it resolve — and ask the pinned image three more: which restic it
bundles (against the 0.19.0 pairing of the #1746 matrix), whether its
timezone database is really present, and whether resticprofile itself parses
the shipped profile.

A change to the include set or to a pinned version or image goes through
``scripts/system_recovery.json``, never through the overlay or this page.

Related
========

* :ref:`system-recovery-poc` — what was measured, what was refused, and the
  upstream limitations at the pinned versions.
* :ref:`release-operator-runbook` — ``pg_dump`` and the release-side duties
  this complements.
* :ref:`storage-baseline-operator-runbook` — measuring the growth a repository
  has to keep up with.
* :ref:`compose-profiles` — the tier and profile mechanics this add-on reuses.
* Issue #1748 — the lifecycle hooks after which a scheduled run may be
  configured.
