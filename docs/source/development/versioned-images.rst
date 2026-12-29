.. _versioned-images:

=================
Versioned images
=================

What a released MrMap *is* as an artifact: two image names, a candidate tag keyed
by source commit, one immutable version tag per release, labels that name the
commit, and a digest an operator pins a deployment to. Issue #1582 of epic
#1577 defined the names and the policy; #1799 made
``.github/workflows/release-images.yml`` the single place that enforces them,
using nothing but the official Docker actions. The version these names carry is
the canonical file of :ref:`canonical-version` (#1579), and the audit of what a
release policy has to decide is
:ref:`release-versioning-baseline` (#1578).

One workflow holds all of it, because every one of these facts used to be a
second place to compute a value that somebody else could compute differently:

.. code:: console

    $ gh workflow run release-images.yml -f sha=<40 hex> -f version=0.2.0

``docker/setup-buildx-action``, ``docker/metadata-action``,
``docker/build-push-action`` and ``docker/login-action`` do the registry work;
``docker buildx imagetools`` and ``gh attestation verify`` are the only CLI
calls. **A build pushes candidate tags only.** The version tag is written by the
one publishing job of ``.github/workflows/release-promotion.yml``, downstream of
every gate of that run and behind the protected ``release-stable`` environment,
so nothing reaches a released name without a person approving it - and without
the tests, the gates and the documentation having finished first (#1800).

The inventory
=============

Two Dockerfiles build everything a production MrMap runs on:

.. list-table::
   :header-rows: 1
   :widths: 12 34 26 28

   * - image
     - built from
     - serves (``docker-compose.yml``)
     - published by
   * - ``mrmap-backend``
     - ``docker/backend/alpine.Dockerfile``, context ``./backend``
     - ``backend``, ``celery-worker``, ``celery-beat``
     - ``release-images.yml``
   * - ``mrmap-frontend``
     - ``docker/nginx/nginx.Dockerfile``, context ``./``
     - ``frontend``
     - ``release-images.yml``

Three services, one backend image: the worker and the beat differ only by
command, so a release must never run them from different builds. Both are built
with the same ``MRMAP_PRODUCTION=True`` build arg ``docker-compose.yml`` uses, so
the released image *is* the deployment image and not a lookalike of it.

The application code travels in the image. ``docker/backend/alpine.Dockerfile``
copies the application to ``/opt/mrmap`` as ``mrmapuser:mrmapgroup``, which is
also where ``WORKDIR`` and the entrypoint live - a digest that published a venv
and no application would have been a published empty app. The bind mount in
``docker-compose.yml`` still overrides that path, so development keeps editing
source without a rebuild.

Left alone on purpose
    ``mrmap-backend-dev`` and ``mrmap-frontend-dev`` are the *dependency* images
    of epic #959 - tagged by dependency fingerprint, published by
    ``dev-images.yml``, resolved by ``scripts/dev_image_id.py``. They carry test
    tooling (``django-tests``, ``behave``, ``pre-commit-check``, the
    ``frontend-tests`` node modules), not the application, and a release build
    must not disturb the prebuilt cache every agent stack resolves through. That
    contract, its tags and its workflow are untouched here.

    ``victoria-logs`` is pinned to an exact version in ``docker-compose.yml``
    and is versioned by its upstream and Renovate. A release build never writes
    it: a second place to change a pin is a second way to be wrong.

    ``postgis``, ``pgadmin4``, ``flower``, ``grafana``, ``redis`` and
    ``docker-api`` are locally built derivatives, not upstream pulls: their
    Compose services carry no upstream image reference at all - a ``build:``
    context plus a local ``mrmap-<service>:<version>-w<N>`` tag - and the
    upstream pins live in their Dockerfiles, which still name the only base
    those builds start from. They follow the derivative contract of
    :ref:`development-code-quality`, "Derivative images of third-party bases".

Names and tags
==============

The version always comes from ``VERSION`` through ``canonical_version.py``; the
workflow decides from the shape of the version and of the commit what a build may
write:

.. list-table::
   :header-rows: 1
   :widths: 22 30 48

   * - reference
     - written by
     - properties
   * - ``mrmap-backend:candidate-<12 hex of the commit>``
     - ``build-backend`` / ``build-frontend``, no approval
     - staging name. Rebuilding the same commit can produce a new digest.
   * - ``mrmap-backend:0.2.0``
     - ``publish`` of ``release-promotion.yml``, behind ``release-stable`` and
       ``publish=true``
     - immutable. Once the registry serves this tag for a digest, the job refuses
       to point it at any other content; there is no force. It is also the only
       job anywhere that can write it - the build has no path to a stable ref
       (#1800).

The tag is refused before a build starts, not after a push: a ``sha`` that is not
40 hex characters, a ``version`` with build metadata (``0.1.0+9f8e7d6``) and a
prerelease (``0.2.0-rc.1``) all stop the job. Build metadata is not a tag because
the distribution reference grammar allows ``[a-zA-Z0-9_.-]`` and no ``+``; a
prerelease is its own channel and the stable version tag is ``MAJOR.MINOR.PATCH``
alone (ADR-0002). ``org.opencontainers.image.version`` carries the version the
operator dispatched with, which is where an exact build is identified anyway.

No input can name a rolling alias, and nothing pushes ``latest``, ``stable``,
``main`` or ``prod``. Those are the aliases that promise "the current release";
Q1 of #1578 fixed the tag shape and approved no rolling alias (ADR-0002), so
publishing one would be its own reviewed decision rather than a default.

The registry and namespace are an input, ``registry_base``, defaulting to
``ghcr.io/mrmap-community``. An isolated namespace therefore exercises the whole
path without touching the production one, and the login host is derived from the
value rather than hardcoded.

Why two build jobs and not one matrix
    The digests leave the workflow as trusted job outputs, and Actions does not
    aggregate a matrix's outputs - one job id, last writer wins. Publishing a
    release from whichever matrix leg finished last is exactly the artifact swap
    this workflow exists to prevent, so the two images are two named jobs with
    two named outputs, mirrored the way ``dev-images.yml`` already mirrors its
    pair. There is no single-image mode either: a release is both images or it is
    not a release, and ``release-promotion.yml`` refuses a publication whose body
    lacks a digest for each.

Labels and provenance
=====================

Every build carries:

* ``org.opencontainers.image.title`` - which of the two images it is,
* ``org.opencontainers.image.version`` - the canonical version dispatched with,
* ``org.opencontainers.image.revision`` - the full commit SHA,
* ``org.opencontainers.image.source`` and ``.documentation``.

``org.opencontainers.image.revision`` is not decoration: the provenance verifier asks the
registry which commit the published digest claims to carry and refuses the release
when the label does not name the reviewed commit or is absent. An image built from
a moving ref instead of the dispatched SHA fails there rather than shipping.

BuildKit includes its build provenance in the candidate image index. Each build
also signs the resulting digest with GitHub's ``actions/attest``. Before
publication, ``gh attestation verify`` verifies the digest against the expected
repository and signing workflow revision. The signature covers the image whose
revision label the verifier checks against the candidate SHA.
On a reusable call, the signing workflow and the reviewed source can be at
different commits.

The same signature path is the one an SBOM would travel on: a bill of materials
is attached as a signed attestation to the candidate digest, never to a tag. As
of #1973 both builds state ``sbom: false`` and sign nothing but SLSA provenance,
so no SBOM is published yet; :ref:`release-sbom` holds the contract and the
retrieval path for when that setting changes.

The revision label is not git-derived. The exact-SHA checkout deliberately
detaches HEAD, and metadata-action's ``git`` context inspects the tree for a
ref and fails with "Cannot infer ref from detached HEAD" — which is how both
image jobs of the first isolated rehearsal died. The build therefore runs the
action on its ``workflow`` context and overwrites the revision label with the
dispatched SHA, the same value its own assertion step has just compared
against ``git rev-parse HEAD``.

The frontend image carries no dependency fingerprint. #962's frontend manifest
describes ``docker/frontend/tests.Dockerfile`` and not the nginx image, so a label
claiming a fingerprint of a different input set would be worse than no label. The
fingerprint label belongs to the ``-dev`` dependency images of #959, which
``dev-images.yml`` writes.

Multi-arch is not offered. Nothing in this repository passes ``--platform``
today, so both images are of the builder's own platform; advertising
``linux/arm64`` would publish a promise nothing tests. The tag and digest shapes
do not block adding it later.

Build once, publish the tested digest
=====================================

The build and the publication are two workflows, and #1800 is the reason they are
split: a build that could also write the released name lets an approval in front
of a build decide what a release is, before the tests, the gates and the
documentation of the same commit have finished. So the build stages candidates,
and the one publishing job of the promotion writes the stable name - downstream of
every gate, because GitHub only guarantees ordering through ``needs``.

A release is one promotion dispatch, and the step that writes the version name
runs no compiler:

#. ``build-backend`` and ``build-frontend`` of ``release-images.yml`` check out
   the exact reviewed commit, build it once each and push the commit-keyed
   candidate tag. Each reports its digest as a job output - that output is the
   interface, and the promotion consumes it through ``needs``.
#. ``smoke`` takes those digests through ``needs``, asks the registry what each
   digest really is, and runs the **published bytes** - ``docker compose run``
   with the image referenced by digest and the image's own entrypoint replaced,
   so a readiness gate cannot be the probe and the runner's checkout cannot be
   what got tested.
#. ``verify-provenance`` verifies the signed attestation of each digest.
#. ``publish`` of ``release-promotion.yml`` - which needs those jobs and the QA,
   gate and documentation jobs of its own run before GitHub schedules it - writes
   the version tag behind the protected ``release-stable`` environment and the
   ``publish`` input, with
   ``docker buildx imagetools create --prefer-index=false --tag <repo>:<version> <repo>@<digest>``.

The source of that copy is the **digest and never the candidate tag**: a tag could
have been moved by a later run, a digest cannot. Before writing, the job also
requires that the digest resolves in the registry host it logged into and that
the repository belongs to that image - a digest handed to the wrong repository
would give a version name to somebody else's bytes.

Both image references, the current master tip, the Git tag and the reviewed
release notes are checked before either stable image tag is written. For each
image that needs a new tag, the publisher also requires an OCI image index or
Docker manifest list before writing either one. With Buildx pinned to v0.39.1,
``imagetools create`` passes through the original bytes for a single source
index when there are no annotations or platform filters; the copy therefore
retains the tested digest. The digest is still checked after the write, and a
non-index candidate is refused before any stable image tag is written.

An existing version tag must resolve to that exact digest. After an
interruption, rerun the failed publication job with the successful build jobs'
original outputs. A fresh build can produce different bytes for the same commit.

Pinning a deployment
====================

An operator pins a deployment to the digest a release quoted, in the shape
``docker-compose.prebuilt.yml`` established:

.. code:: yaml

      backend:
        image: ghcr.io/mrmap-community/mrmap-backend:0.2.0@sha256:...
        build: !reset null

and runs:

.. code:: console

    $ docker compose -f docker-compose.yml -f mrmap-0.2.0.yml up -d

The digest is the one the release notes quote, which is the digest the smoke test
ran and the attestation covers. ``build: !reset null`` is what makes "pinned" true
rather than likely: with a build section left in place, a compose run that cannot
pull silently builds from whatever checkout the host happens to have - which,
before image references existed at all, was the whole deployment story of MrMap.
Compose itself confirms the semantics; the guard suite asks it (see `Guards`_).

An overlay is written by the operator, not generated by the workflow, and it is
worth checking before it goes to a production host: no service left unpinned (it
would keep building from a checkout), one version throughout, a digest on every
first-party reference, no live ``build:`` section and no overridden third-party
pin. The workflow no longer generates or validates this file - the tool that did
was retired with #1799 - so the two questions it used to ask the registry are
questions an operator asks directly, of **two separate references**:

* resolving ``repo:0.2.0`` answers *is this still what was released*, which is how
  a moved, republished or raced tag is caught;
* resolving ``repo@sha256:…`` and reading its ``org.opencontainers.image.version``
  label answers *are these the bytes of this release*.

Asking the combined ``repo:0.2.0@sha256:…`` form would ask neither: measured in an
isolated registry, a distribution resolves that reference **by the digest and
ignores the tag**, so a digest comparison against it compares a value with itself
and always passes.

The label question is the one nothing else can answer. A publication cannot see
that it was handed the previous release's bytes; a manifest cannot see that its tag
was moved; and one hand-edited line is a backend and its worker on two versions
against one database. The artifact's own label is the answer that comes from the
bytes rather than from the file being checked.

Not wired on purpose
=====================

* **No scheduled or push trigger.** The workflow is dispatched by a person or
  called by another workflow. #1582's scope says publishing to the project's own
  package namespace is a human act - which since #1800 means the protected
  ``release-stable`` environment of the *promotion*, because a build holds no
  approval of its own and pushes nothing but candidates.
* **No ``publish`` input.** The earlier draft had one, behind its own
  ``release-stable`` approval, and it let the released name be written as soon as
  the build was green - beside the tests, gates and documentation rather than
  after them. It is gone rather than defaulted to false: a knob nobody should
  reach for is a path, and the path is what #1800 removed.
* **No rolling aliases**, for the same reason as above.
* **No deployment-manifest generator.** The version-pinned overlay is an operator
  artifact; the workflow's job ends at the digest it hands out.
* ``docker/docs/Dockerfile`` builds nothing and pulls nothing: no compose file,
  workflow or script names it (Read the Docs builds the docs through
  ``.readthedocs.yaml``). It is left in place and named here, because an
  inventory that silently drops a first-party Dockerfile is how the next audit
  starts over.
* **Multi-arch**, as above: not supported by any build path today.

Current OS packages
===================

The final images include the Alpine packages from their base images and any
packages installed by their Dockerfiles. Both Dockerfiles run
``apk upgrade --no-cache`` before adding OS packages and in both final stages,
so vendor fixes can reach the deployed images. ``apk update`` alone only
refreshes the package index; it does not upgrade installed packages.

The frontend production stage names its busybox set in its own upgrade
request before the blanket one: ``busybox-binsh`` and ``ssl_client`` depend
on busybox at its exact revision, so the three packages only resolve when
they are upgraded together (#2350, the same rule
``docker/flower/Dockerfile`` records for its patch). The ``vuln-expires``
marker above the request retires it once the pinned nginx base ships the
fixed set.

The two candidate builds in ``release-images.yml`` use the native
``pull: true`` and ``no-cache: true`` inputs of Docker Build-Push-Action.
The former refreshes the base images, the latter ensures the OS upgrade
instructions run even on a repeated build. Release builds do not import or
export the unused release layer cache. Ordinary development builds retain
their existing cache policy. The release still promotes the exact smoke-tested
and attested candidate digests, never a separate rebuild.

To reproduce a fresh production build locally, use the same build contexts and
production arguments:

.. code:: console

    $ docker build --pull --no-cache --build-arg MRMAP_PRODUCTION=True \
        -f docker/backend/alpine.Dockerfile ./backend
    $ docker build --pull --no-cache --build-arg MRMAP_BUILD_REVISION="$(git rev-parse HEAD)" \
        -f docker/nginx/nginx.Dockerfile .

Verify the actual installed package versions and scan the final image ID or
candidate digest with a current Trivy vulnerability database before promoting
a security release. A successful build alone is not evidence that a CVE is
fixed.

Guards
======

``scripts/test_release_images.py`` (host Python, offline, no registry) runs the
**shell of the workflow's own steps** out of the workflow text and against a fake
``docker`` and a fake ``gh``. The assertions are those steps' own exits, the
references they hand to the CLI and the digests they put into ``$GITHUB_OUTPUT``:
the reference policy (a short or non-hex ``sha``, a prerelease, a build number and
a loose version each stop the build; an isolated ``registry_base`` never resolves
to the production host), the publish-by-digest rules (a rehearsal writes nothing,
a foreign tag is refused before it is written, a re-run is a retry, an empty or
malformed digest stops the publication, a tag that does not carry the tested child
manifests fails the job), the smoke probe (by digest, with the entrypoint replaced,
``--pull always``, ``--no-deps``, and the bind mounts reset so the runner's
checkout cannot be what got tested), and the attestation query
(``oci://<image>@<digest>``, pinned to the signing workflow, a missing attestation
failing rather than being noted).

Reading the steps rather than the text is what makes the checks bite, and the
suite is itself checked by mutating the workflow: turning provenance off, letting
the smoke probe keep the image's own entrypoint, dropping the ``!reset`` of the
volumes, removing ``id-token: write``, renaming the callable ``outputs:`` block and
making the publication source the candidate tag each turn the suite red. The
negative checks read settings and not prose, because the header of the workflow
names ``--provenance=false`` in order to forbid it.

Two of the checks read the live repository rather than only the workflow, and say
what they assume. One asserts the backend bind mount of ``docker-compose.yml`` is
still there - the ``!reset`` of the smoke override guards nothing if the base file
stops mounting the source over the application. The other asserts the application
code is copied into the backend image with its ownership intact, which is the fact
that makes a digest a release rather than a venv.

The Alpine package regression checks require ``apk upgrade --no-cache``
before the first ``apk add`` in the relevant stages and in both final stages.
They also require ``pull: true`` and ``no-cache: true`` in the actual inputs
of both release build steps, and that the frontend production stage names the
busybox trio in its upgrade request under a ``vuln-expires`` marker (#2350).
Removing any of these requirements fails the suite; actual package versions
still require a fresh build and scan.

The registry-facing rules need no registry: the fake answers ``imagetools inspect``
and ``create`` from a state file, so re-publishing identical content reports the
retry against the original digest, another image's
content under a released tag is refused, and an unpublished digest cannot be tagged
at all.

The end to end proof - the workflow building two real images, pushing candidates,
smoke-testing them, attesting and publishing - runs in GitHub Actions, which is
this issue's acceptance instance: a Docker daemon does not start in the
repository's test container, and the suite never pretends otherwise.
