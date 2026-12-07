.. _docs-hosting:

=====================================
Documentation hosting (Read the Docs)
=====================================


The portal is hosted by Read the Docs, and hosting is **configuration in this
repository plus settings in the Read the Docs project** - there is no publisher
script here, no artifact hand-off, and no ``gh-pages`` branch to keep straight.
That is the decision of #1589 as revised on 2026-11-26: the managed service
already has the version switcher, the per-version storage and the build queue,
and a repository-owned publisher would have had to rebuild all three and then
keep the two publishers agreeing. Section 12 of ADR-0001,
``docs/architecture/decisions/ADR-0001-autonomous-documentation-architecture-and-coverage-contract.md``,
is the record of that correction, and :doc:`documentation-portal` stays the page
about *building* the portal.

What the configuration is
=========================

Everything the service needs to build the site lives in ``.readthedocs.yaml``,
and it is deliberately short.

.. code-block:: yaml

    version: 2
    build:
      os: ubuntu-24.04
      tools:
        python: "3.13"
    python:
      install:
        - requirements: backend/.requirements/docs.txt
    sphinx:
      builder: html
      configuration: docs/source/conf.py
      fail_on_warning: true

Five things about it are load-bearing rather than taste.

- **One pin file.** ``backend/.requirements/docs.txt`` is the same file the docs
  image and ``.github/workflows/docs.yml`` install, so the hosted site, the
  image and a contributor's venv are three builds of one environment. An
  ``apt_packages:`` entry here would be a second source of a tool and is
  refused for the same reason: nothing in the corpus needs GDAL.
- **The interpreter is the one the pins were frozen with.** The configuration
  before #1597 named ``ubuntu-20.04`` and Python 3.8 while the committed pins
  required Sphinx 8; it could not have built the toolchain it was pointing at,
  which is one reason the contradictory pins survived.
- ``fail_on_warning: true``. CI builds with ``-W --keep-going`` (see
  :ref:`docs-portal-identity` for why it lists every warning instead of
  stopping at the first); the hosted build uses Sphinx's own flag for the same
  rule. A site that publishes a broken cross reference because a warning was
  tolerated is not reviewable.
- **No link check here.** The hosted build writes and publishes HTML; it does
  not repeat the network-dependent validation the repository already runs.
  ``linkcheck`` is reported by ``.github/workflows/docs.yml`` and is a condition
  of ``docker/docs/entrypoint.sh`` - both places where a red result is
  information for whoever owns the page rather than a refusal to publish. As a
  ``pre_build`` job of the deployment it was neither: the isolated rehearsal of
  #1800 lost its first stable version that way, to ``HTTP 404`` for release-note
  links a disposable repository cannot carry - issue numbers it never opened and
  a ``compare/v0.1.0...v0.2.0`` range whose baseline ref it had not seeded - while
  the gate that decides the release reported the same links and stayed green.
  Publication must not depend on an external host answering, and a generated
  release note quotes a tag that exists only after the promotion has run; see
  :ref:`docs-portal-links` for what is checked where.
- **Which revisions exist is not decided here either.** The service keeps its own
  activation list; the ``smv_tag_whitelist`` and ``smv_branch_whitelist`` in
  ``docs/source/conf.py`` are what the *other* consumer - the docs image, which
  calls ``sphinx-multiversion`` directly - honours for the same tags. The two
  lists have to name the same released tags, and only the second one is bound to
  ``scripts/release_lifecycle.json`` and held by
  ``scripts/test_release_lifecycle.py``. A tag the release policy publishes and
  the service has not activated is therefore invisible to a test and visible to
  a reader - which is why activating tags is rule 1 of the checklist below
  rather than an assumption.

Versions, and what builds on what
=================================

Read the Docs manages version activation and builds. GitHub's protected release
workflow is responsible for allowing only reviewed stable release tags to be
created. Read the Docs is responsible for building and serving those versions.

- ``latest`` follows the project's recorded default branch, configured as
  ``develop``. Keep it available until the first stable release documentation
  has been published successfully. An explicit manual build remains possible.
- ``stable`` is the service-managed stable version. Verify that it tracks the
  approved release tag and that the version's build used the expected commit.
- Approved ``vX.Y.Z`` tags are activated and built automatically. No branch or
  pull request is eligible for an automatic documentation build under the
  intended tag-only rules. Do not remove historical public URLs while the
  replacement is being validated.

.. _docs-hosting-automation-rules:

Automation rules
----------------

Configure these two rules in **Settings → Automation Rules**, in this order.
Use the custom regular expression ``^v[0-9]+\.[0-9]+\.[0-9]+$`` for both
rules, matching the release policy's stable tag names (not prereleases).

.. list-table::
   :header-rows: 1
   :widths: 8 30 18 44

   * - #
     - Description
     - Version type
     - Action
   * - 1
     - Activate stable releases
     - Tag
     - Activate version
   * - 2
     - Build stable releases only
     - Tag
     - Trigger build for version

Do not configure a **Changed files** filter: a release tag must build even
when no documentation file changed. Do not add a branch **Hide version** rule
or any general branch/PR build rule. Disable pull request builds separately.
Read the Docs evaluates version actions in order and gates incoming automatic
build events when a build-trigger rule is enabled; verify these behaviors in
the isolated rehearsal (#1610).

See the official `Read the Docs automation rules
<https://docs.readthedocs.com/platform/stable/automation-rules.html>`_ for the
native configuration.

.. _docs-hosting-release-gate:

The gate that runs before any of this
-------------------------------------

The protected promotion must run the strict Sphinx build of the exact reviewed
commit before any stable publication. The release workflow calls
``.github/workflows/docs.yml`` with that SHA; the actual checkout and the
native job result must be verified (#1800). HTML existing on disk is not a
successful build: Sphinx can generate pages and still exit nonzero. Read the
Docs builds from the approved tag using its own native integration, not a
repository-owned publisher.

Manual setup an administrator has to do
=======================================

#. Connect the existing Read the Docs project to ``mrmap-community/mrmap``
   using the GitHub App integration. Disable the manually configured repository
   URL, set the default branch to ``develop``, and keep the configuration
   file at the repository root.
#. Configure the two tag-only rules above and disable pull request builds.
   Verify the rule order, regular expressions and actual build history.
#. Keep ``latest`` as the default until a successful stable release build
   exists. Then set the default version to ``stable`` and review whether
   to hide old branch versions and add native redirects, without breaking
   existing documentation URLs prematurely.
#. Keep the public domain ``https://mrmap.readthedocs.io`` consistent with
   the image documentation label.

The maintainer confirmed the repository connection, default branch
``develop``, default version ``latest``, creation of two automation rules
and a correct published version on 2026-11-30. These observations do not
establish the exact hosted SHA, the detailed rule configuration or the
behavior of stable-tag builds. Record those in #1610 during the isolated
release rehearsal.

Compatibility of what is already published
------------------------------------------

Read the Docs is the selected hosting service. The existing GitHub Pages
publication and historical links remain untouched until their retirement or
redirects are explicitly decided by a maintainer. Historical observations
about stale builds and the old Pages layout are recorded in #1610 and #1884;
they are not the current configuration contract.

Within a hosted site the corpus keeps its addresses: ``docs/source/index.rst`` is
the root document and no page is renamed or moved by this change, so
``docs/source/development/documentation-portal.rst`` stays
``…/development/documentation-portal.html`` and the ``.. _labels:`` anchors that
links from the README, from issues and from deployed instances point at do not
move.

What *cannot* be configured from this repository is a redirect of the old Pages
URLs: they live on ``github.io``, a different host, and an RTD redirect row only
applies to paths of its own project. So the two shapes differ in host **and**
prefix, and no setting here bridges them. Retiring ``gh-pages`` therefore means
either accepting that URLs written against it stop resolving, or a maintainer
decision to leave a redirect stub on the branch - an act on a live site, and
#1609's to schedule, not this change's. Nothing here deletes a site or a branch;
``gh-pages`` is a published artifact rather than source, and it stays exactly as
it is while this page describes a site that does not depend on it.

Evidence from a non-production check
------------------------------------

What is checkable without touching either site is held by
``scripts/test_docs_build.py``, which asserts this file exists and names the
automation rules, that ``.readthedocs.yaml`` still builds from the one pin file
with ``fail_on_warning`` and publishes HTML without gating on a link check, that
no workflow force-pushes a Pages branch, and that no Pages deployment job has
appeared beside the service. Run it with:

.. code-block:: bash

    python3 scripts/test_docs_build.py

The prior strict Sphinx success and deliberate missing-toctree failure are
recorded in #1610, together with the successful ordinary Actions run
``46439480626``. They are baseline evidence, not proof of the reusable
release gate or native tag publication. The first isolated promotion did reach
a published tag and images while its hosted documentation build was refused by
the ``pre_build`` link check of #1800 - run ``47775757512``, build ``36447955`` -
which is the measurement behind removing that job rather than a guess about it.

Complete the documentation checkpoint of the shared isolated release
rehearsal (#1610 and #1801) after #1800 is merged and the disposable repository,
registry and Read the Docs project are explicitly authorized. Verify the
exact reviewed merge SHA, failed gate blocking publication, approved test-tag
publication, native retry and no ordinary branch or PR builds - and, for the
hosted site, a successful HTML build of the corrected commit followed by the
automatic ``stable`` build of a *new* reviewed test version: a published tag is
never moved or rebuilt to prove this. Record exact SHAs, version and run/build
URLs in the issue. No production tags or additional publisher/test framework are
needed.

What is deliberately absent
===========================

- **A publisher script, an artifact download, an archive layout, a Pages
  workflow.** ``docs/publish_docs.sh`` was a 2021 script that ``git push
  --force``d a build onto ``gh-pages``: it could not say which version or SHA a
  published page came from, it could not reuse a verified build, and a failed
  run replaced good documentation with nothing. Under the revised #1589 a
  repository-owned replacement is not wanted at all - the service provides those
  properties - so the script is deleted with this change and nothing takes its
  place.
- **A dual publisher or a fallback that is also wired up.** If Read the Docs
  cannot serve the minimum needs, the fallback is the *official* GitHub Actions
  artifact upload and Pages deploy actions for the latest stable only, and
  switching to it is an approved change to this page - not a second path that
  runs alongside.
- **Direct Upload as a publishing path.** It stays a possibility for a build of
  a *pre-release gate* artifact and is left disabled until an actual need for it
  exists; naming it here is not wiring it up.
- **A custom build for the multiversion matrix.** Read the Docs calls Sphinx
  itself; the historical versions come from the activated tags. The docs image
  at ``docker/docs/entrypoint.sh`` is a separate consumer and keeps calling
  ``sphinx-multiversion`` directly, which is what it exists for.
- **Publishing from this change.** Nothing here is live. What is checkable from
  the repository is held by ``scripts/test_docs_build.py``; what is only visible
  in the service is the checklist above, and the isolated release-tag rehearsal is the remaining acceptance step (#1610).
