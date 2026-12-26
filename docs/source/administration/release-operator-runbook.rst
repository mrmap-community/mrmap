.. _release-operator-runbook:

========================
Release Operator Runbook
========================

A runbook for the human who operates a MrMap instance across releases: what
a release is in this project, what has to be true before one can arrive,
what happens while it does, and what is in the operator's own hands. Every
step below is taken from committed tooling - the scripts, workflows and
policy documents named as sources - not from aspiration.

The machine-readable form of this lifecycle, consumed by the documentation
automation (#1604) and tested by the interface tests (#1586), is
``scripts/release_lifecycle.json``; ``scripts/test_release_lifecycle.py``
holds that description and this page against the same reality.

Sources
=======

- :ref:`Release planning and the release-please interface <release-planning>`
  - who cuts a version and what the Version Release PR is.
- :ref:`Release promotion and lifecycle automation <release-promotion>` - the
  gate and the promotion dispatch, step by step.
- :ref:`Release compatibility gates <release-compatibility-gates>` - the
  evidence a candidate must carry.
- :ref:`Versioning and upgrade policy <release-versioning-baseline>` - which
  change class moves which version component, and how migrations are rated.
- :ref:`Versioned images <versioned-images>` - the image tags, digests and the
  deployment-manifest overlay.
- :ref:`Canonical version <canonical-version>` - the one place the version
  number lives.

Lifecycle
=========

.. code-block:: text

    develop ── release-please PR ──► merged ──► tag vX.Y.Z on master
                                                  │
                                     build & attest images (digests)
                                                  │
                              promotion gates (contract, version, upgrade)
                                                  │
                     "Release promotion" dispatch (environment: release-stable)
                                                  │
                    promote stable tag by digest ──► instance pulls, migrates

1. **Pre-release.** Contributors change code only; nobody bumps versions by
   hand. The canonical version is the root ``VERSION`` file
   (:ref:`canonical version <canonical-version>`); the CI drift gate rejects a
   PR that edits it.
2. **Cut.** When a release is wanted, release-please opens the Version
   Release PR against develop (:ref:`release planning <release-planning>`). A
   human approves and merges it. The merge produces the ``vX.Y.Z`` tag and
   advances master; release notes and ``CHANGELOG.md`` are maintained by that
   PR, never by hand.
3. **Build and promote.** ``.github/workflows/release-images.yml`` builds both
   first-party images once from the exact reviewed commit with the official
   Docker actions, smoke-tests each published image **by digest**, keeps the
   build provenance and verifies it with ``gh attestation verify``; the
   compatibility gates
   (:ref:`release gates <release-compatibility-gates>`) judge the candidate. A
   build pushes candidate tags only - it has no path to a released name, and no
   approval of its own (#1800).

   The one "Release promotion" dispatch then runs the QA suite, the gates, the
   image build and the documentation build for the verified commit and publishes
   from their results. Its single writing job - behind the protected
   ``release-stable`` environment and only with ``publish=true`` - first names
   the two tested digests, **by digest** with ``docker buildx imagetools
   create``, so the tested bytes get the stable name and never a rebuild, and
   then writes the annotated tag and the release that quotes them. Before it
   touches a ref it prints the required jobs and their conclusions, the digests
   and the commit, which is what the approval is given for; the run list is the
   record. Retry a failed publication job in the same run to reuse its tested
   digests. See
   :ref:`release promotion <release-promotion>` for what it requires and what it
   deliberately does not. The first candidate is the ``0.2.0`` cut.
4. **Verify on master.** The promotion step re-runs the version upgrade gate
   against master with the candidate's migrations before anything is called
   stable, and records a machine- and human-readable report as a run
   artifact. A blocked gate pauses the promotion for a human; the step never
   publishes to master, closes issues or advances anything on its own.
5. **Post-release.** The release issue family closes, and the next
   maintenance versions are announced (:ref:`release planning
   <release-planning>`).

Prerequisites
=============

Before the first promotion dispatch, an organisation administrator must
create the ``release-stable`` GitHub environment and give it required
reviewers - the dispatch is gated on that approval and cannot run without it.
The dispatching role needs ``workflow_dispatch`` on the *Release promotion*
workflow and read access to the Actions evidence of the candidate build. The
operator instance needs an image pin of its own (step 3 of *Receiving an
upgrade*) and a current database backup taken with its own backup routine
before the upgrade - no committed tooling backs up an instance; that duty is
the operator's, described under *Backup obligations*.

Receiving an upgrade
====================

An instance upgrades by switching its pinned image references to the new
release, then letting the deployment run the migrations:

1. **Read the release notes first.** The Version Release PR's changelog names
   the breaking-class changes; the upgrade policy
   (:ref:`versioning baseline <release-versioning-baseline>`) states what each
   change class means for you. Only major MrMap releases may require manual
   intervention; a separately pinned PostgreSQL/PostGIS image can have its own
   upgrade procedure, described below. Migration reversibility is
   human-reviewed per migration.
2. **Back up the database** with the operator's own routine (see *Backup
   obligations* below) before pointing at the new version.
3. **Pin the new version.** Follow :ref:`versioned images
   <versioned-images>`: set ``image: <registry>/mrmap-backend:<version>`` and
   ``mrmap-frontend:<version>`` in an overlay. Pin the digest
   (``<version>@sha256:...``) too if the release report provides it; the
   digest is what the promotion attested.
4. **Let the deployment migrate.** The compose deployment runs
   ``python manage.py migrate --noinput`` inside the backend container after
   the new image is up (see the installation guide, :ref:`installation
   <installation>`). Never run migrations against a database that the old
   images are still serving.
5. **Smoke-test.** Log in, open a map and a resource, start an export. The
   promotion run's own report records what the gate checked against the
   candidate.

PostgreSQL/PostGIS image changes
================================

The ``postgis`` image is pinned independently from the MrMap release. Changing
from ``postgis/postgis:18-3.6-alpine`` to ``postgis/postgis:18-3.7-alpine``
keeps PostgreSQL major 18 and the ``/var/lib/postgresql`` volume path, but it
does not update the SQL extension versions stored in an existing database.
A healthy PostgreSQL container alone is not evidence that the extensions were
upgraded.

The procedure below covers a change that keeps the PostgreSQL major version.
That major is the number that opens the tag (``18`` in
``postgis/postgis:18-3.6-alpine``, and the same number in the built
``mrmap-postgis:18-3.6-alpine`` of the ``postgis`` service): another major
cannot open the data directory of the volume in place, so the newer lines
monitoring reports for the branch are not a patch that a scan result recommends
adopting. Moving to one is a maintainer and operator decision, tracked in
`#2298 <https://github.com/mrmap-community/mrmap/issues/2298>`_, and needs a
dump and reload into a fresh volume of the new major instead of the steps below.
The ledger of the pinned images names what is decided and what is still open
(:ref:`third-party triage <third-party-image-triage>`).

Before changing the image:

1. Stop application and worker services that can write to the database.
2. Take and retain a consistent database backup outside the host (see *Backup
   obligations*). Keep the previous image reference for recovery.
3. In every database, record the installed extension versions and check for
   ``postgis_tiger_geocoder`` or ``address_standardizer``:

   .. code-block:: sql

      SELECT extname, extversion
      FROM pg_extension
      ORDER BY extname;

   The upstream PostGIS 3.7 image no longer provides
   ``postgis_tiger_geocoder`` or ``address_standardizer``. Its
   ``update-postgis.sh`` warns and leaves an installed geocoder extension at
   its old version; it does not remove or upgrade that extension. Do not
   assume the geocoder remains usable just because PostgreSQL starts. If an
   instance relies on either extension, keep the previous image until a
   migration or replacement plan for that extension has been reviewed. Do not
   drop the extension as an automatic part of the image change.

For databases whose extensions are supported by the new image, switch the
image while the application remains stopped, then run the upstream extension
upgrade script against the running ``postgis`` service:

.. code-block:: console

   docker compose exec -T postgis update-postgis.sh

Check the script output for warnings and errors. In each application database,
verify ``server_version``, ``pg_extension.extversion`` and
``postgis_full_version()``, then run an application-appropriate spatial query
and data-preservation check before restarting application and worker services.
The image entrypoint does not perform this extension upgrade for an existing
volume.

If the upgrade or validation fails, do not simply start the previous PostGIS
image on a volume whose extension metadata may already have been upgraded.
Keep the failed volume for diagnosis and restore the pre-upgrade backup into a
fresh PostgreSQL 18 volume using the previous PostGIS image. Verify the
restored database before returning it to service.

A change of the PostgreSQL **major** version (``18`` to ``19``, for example)
is not an image change in this sense: the new major cannot open the old data
directory at all, so the volume is replaced and the data moves by
dump/restore. The scripted way is
``python3 scripts/pg_major_upgrade.py run``, which performs preflight (source
volume really on the old major, target volume empty, no extension installed
that the target image dropped), backup (``pg_dumpall --globals-only`` plus
``pg_dump -Fc`` per database, with digests and exact per-table row counts),
restore into the target volume, and verification - writing ``evidence.json``
and ``EVIDENCE.md`` next to the dumps. Keep that report with the upgrade
record: it is what shows the data arrived intact. The source volume is never
written to; ``rollback-plan`` prints the way back, and the failed target
volume stays available for diagnosis. The manual equivalent is the migration
guide comment on the ``postgis`` service in ``docker-compose.yml``.

Backup obligations
==================

The platform's persistent state is the PostgreSQL/PostGIS database (the
``database`` service volume), the media volume and the Redis services. The
documented way to take a consistent database dump from a compose deployment
is a one-shot container against the running database service - the
``database`` service comment in ``docker-compose.yml`` shows the invocation
(``pg_dumpall`` through ``docker compose exec -T``); run it on a schedule the
operator's recovery target requires, and store the dump outside the host.
Media files are ordinary files: back them up with any file-level routine.

Redis carries no durable state that must be restored: the broker queue should
be empty at rest and the result backend is periodically purged (see
:ref:`celery result backend <celery-result-backend>`).

Rollback
========

Rolling back an instance means moving the pinned image references back to the
previous release and redeploying. The limitation is the database: a migration
that has run is only reversible if its reversibility review said so
(:ref:`versioning baseline <release-versioning-baseline>` rates migration
reversibility per class). Therefore:

- Roll back *within* a minor line (``0.2.1`` back to ``0.2.0``) is expected to
  work: no new destructive migrations are allowed to be irreversible
  unnoticed, and the compatibility gates block a destructive or unrated
  migration from reaching a stable tag.
- Rolling back across a migration that rewrote data requires restoring the
  pre-upgrade backup. There is no automatic downgrade; treat the backup as
  the rollback path.
- The stable channel pointer itself is moved forward by promotion only; a
  release is never unpublished. If a stable release must be withdrawn, the
  pointer moves back - instance operators decide for their instance.

Security fixes
==============

There is no standalone security policy document in this repository yet. What
is committed is the classification: a security fix is a ``fix(security):``
commit and moves the patch version
(:ref:`commit classification <commit-classification>`,
:ref:`versioning baseline <release-versioning-baseline>`). A breaking security
fix - one that must change an API shape to close the hole - is a breaking
change and moves the major version. Operators should read release notes of
patch releases for the ``security`` section of the changelog.

Troubleshooting
===============

- **Migrations were not applied after an upgrade.** The deployment runs the
  migrate step inside the backend container; check that step's log
  (:ref:`installation <installation>`). Static assets that look stale after
  an upgrade are the collectstatic case:
  :ref:`collect static <installation-static-assets>`.
- **Background jobs stopped after an upgrade.** A queued task must be
  identical on both sides of the upgrade - check
  :ref:`background jobs <background-jobs>` for the queue layout, and the
  promotion report for the candidate's queue evidence. A clogged result
  backend is cleared per :ref:`celery result backend
  <celery-result-backend>`.
- **The promotion dispatch reports a blocked gate.** The run artifact names
  the missing evidence (contract diff, version gate, upgrade gate or registry
  attestation). Nothing was published; the gate is paused for the operator or
  maintainer who dispatched it - see :ref:`release promotion
  <release-promotion>`.
