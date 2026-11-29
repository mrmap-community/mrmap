.. _release-rehearsal-0.2.0:

====================================
First stable release rehearsal 0.2.0
====================================

.. sidebar:: Issue #1801

   Part of epic #1577 (release management), issue #1801: rehearse the first
   stable release using native workflows. It is the readiness task of the
   lifecycle, not an authorization to publish: the human maintainer authorizes
   the first real release separately. The tools it exercises are
   :ref:`release-planning` (#1581), :ref:`release-compatibility-gates`
   (#1583), :ref:`release-promotion` (#1798), the candidate image build of
   #1799 and the offline replay :ref:`release-lifecycle-dry-run` (#1586).

What this page is
=================

The recorded result of one rehearsal of the first stable release - the
candidate, the commands that ran, what each answered, and what this rehearsal
therefore does **not** prove. It writes nothing: no tag, no GitHub release, no
image, no permanent branch. The rule it works under is the issue's own -
rehearse the native flows, report exact runs, SHAs and results plus any
limitation, and stop at the first blocker rather than simulate past it.

Two issues stand in front of it and both were open when this was taken: #1800
(bind the required quality gates and the built image digests to the candidate)
and #1610 (the real documentation release and hosting). They are why the
rehearsal stops before publication rather than after it, and why the
promotion's ``publish`` input stays at its default of ``false``.

The candidate
=============

* **Version:** ``0.2.0`` (``VERSION`` on ``develop`` is still ``0.1.0``).
* **Release pull request:** #1681, ``chore(develop): release 0.2.0``, authored
  by the planner; its head is
  ``49e49153b8662a2c3b0f518a33735958c0b9aa0f`` on the planner's own branch
  ``release-please--branches--develop`` of this repository.
* **Base of that pull request:** ``develop`` - **not** ``master``. A stable
  release must stand on ``master``, so this head is a plan and not yet a
  releasable commit.
* **Changelog range it declares:** ``v0.1.0...v0.2.0`` - see B3 for why that
  range cannot be opened on GitHub.
* **``develop`` at rehearsal:** ``4e2357c740fc45bb215b3281244cfe7e0bec4f0e``.
* **``master`` tip at rehearsal:** ``0288afa0d0afb28329cc634559408d4092350254``,
  last written 2026-11-17, and it carries no ``VERSION`` file.
* **Tags: none. GitHub releases: none.**

The empty tag and release set is the honest no-tag baseline of #1578, and the
gate manifest names it as such: ``scripts/release_contract_baseline.json`` is
in ``pre-baseline`` mode with its version and source tag null, which is what
makes the contract and bump halves *pre-baseline* rather than a pass measured
against a published release.

What ran, and what it answered
==============================

Computed gates, offline against the real candidate
--------------------------------------------------

Run from a throw-away worktree of the candidate head, on host Python, with no
container and no credential:

.. code-block:: console

   $ git worktree add -f /tmp/cand1681 49e49153b8662a2c3b0f518a33735958c0b9aa0f
   $ cd /tmp/cand1681
   $ python3 scripts/release_gates.py version --base origin/develop --report /tmp/rel-version.json
   version: ok - 0.2.0, required bump none, 0 breaking, 0 new migration(s), 0 new required setting(s)
   $ python3 scripts/release_gates.py upgrade --base origin/develop --report /tmp/rel-upgrade.json
   upgrade: ok - graph one leaf per app, 6 protected nodes present, 0 new migration(s) checked

Both exit **0**. The two answers are independent rather than one restating the
other: ``version`` reads the classified range and the curated
``### Migration notes`` of the ``UNRELEASED`` section (the
``system.0006``/``registry.0065``/``registry.0064``/``DJANGO_SECRET_KEY``/
``REDIS_PASSWORD``/CSP entries a reviewer has to read), while ``upgrade``
re-runs the migration graph gate of ``scripts/migration_graph_smoke.py`` and
the staged #1180 boundaries. It reports zero new migrations to check because
this candidate adds none - it only prepends the generated release. The
``upgrade`` note is a directive, not a verdict: the PostgreSQL fresh install
and the upgrade from the oldest supported baseline (the release carrying the
marker ``notify.0006_remove_backgroundprocess_threads``) belong to the existing
QA containers, which this rehearsal does not duplicate.

The strict documentation build, on the pinned docs interpreter
-------------------------------------------------------------------

The documentation half of the readiness question needs no container: the
isolated environment of ``backend/.requirements/docs.txt`` (Sphinx 8.2.3,
myst-parser, the Read the Docs theme - #1597) builds the portal on host Python
alone, so the ordinary strict build #1801 asks for ran here rather than waiting
on CI:

.. code-block:: console

   $ python3 -m venv /tmp/docsenv && /tmp/docsenv/bin/pip install -r backend/.requirements/docs.txt
   $ /tmp/docsenv/bin/python -m sphinx -b html -E -W --keep-going docs/source /tmp/docsbuild
   build succeeded.

Both trees that matter built with exit **0** and ``-W``, which turns every
warning into a failure: the ``develop`` checkout carrying this page, and the
candidate head ``49e49153b`` itself. With the same interpreter handed to the
structural suite through ``MRMAP_DOCS_PYTHON``,
``scripts/test_docs_build.py`` reports **all checks passed** including
"a clean tree builds with exit status 0" - the check that otherwise skips
quietly on an interpreter without Sphinx and reads as a pass having tested
nothing.

What this does *not* claim: a strict Sphinx build of a tree is the portal of a
**published** version. #1610 still owns the real managed Read the Docs
configuration, the version switcher and the historical-tag builds, and its
activation stays unproven until that runs. See the #1610 line in *Limitations*.

The third gate, ``api``, did **not** run here. It needs the candidate OpenAPI
document, which CI generates with the application's own ``spectacular`` management command inside the backend image; this rehearsal host cannot build or
start that image (see *Limitations*). Its coverage is the ``api-contract`` job
of ``.github/workflows/release-gates.yml``, which for this candidate is run
46300480689 below - waiting on a person, so the contract verdict for ``0.2.0``
is **not yet recorded anywhere**.

The offline suites of the same tooling, run on host Python:

* ``scripts/test_release_promotion.py`` - **52/52**: the promotion's step
  scripts, extracted from the workflow YAML and executed against synthetic
  repositories and a journaling ``gh`` shim.
* ``scripts/test_release_gates.py`` - **67/67**: every gate driven red and then
  green.
* ``scripts/test_release_lifecycle.py`` - **all checks**: the lifecycle
  description against the files it names.
* ``scripts/test_release_planning.py`` - **25/25**: the planner, including the
  ``last-release-sha`` anchor and its commit-search depth.
* ``scripts/test_release_lifecycle_dry_run.py`` - **58/63**: the five reported
  limits are the real rollback, the environment approval and the human acts.
* ``scripts/check_repo_tooling.sh`` - ok, with one suite failing on a
  Docker/BuildKit limitation of this host rather than on the tool.

Platform state, read live (read-only)
-------------------------------------

These are the checks of #1801 that only the real repository can answer, because
no offline fixture holds them:

* **The protected environment is actually protected.** ``release-stable``
  carries ``required_reviewers`` (one reviewer) and ``branch_policy``, with
  ``can_admins_bypass: false``. This is the precondition #1798 records as an
  administrator's own act - GitHub auto-creates a missing environment
  *unprotected*, so an absent environment would have been a silent bypass. It
  is present and guarded.
* **The promotion refuses this candidate, for the right reason.** Replaying the
  ``verify`` decision against the live state: there is no **merged**
  ``develop`` -> ``master`` pull request, ``master``'s tip is not any release
  merge commit, and that tip carries no ``VERSION``. ``verify`` therefore exits
  1 before writing anything - fail closed, exactly as designed. Nothing here
  moved ``master``, opened a pull request onto it, or pushed a tag.
* **The native publish paths have never run.** The promotion workflow and
  ``.github/workflows/release-images.yml`` have
  zero runs, so no stable tag, no image version tag and no GitHub release
  exists that could be moved, and no digest has ever reached the promotion.
  The digests are consequently **absent**, not merely unverified - the
  candidate has no built image at all.
* **The permanent-branch rulesets are as documented** and were not touched:
  only the same repository's ``develop`` may target ``master``. No
  ``required_status_checks`` rule is configured on ``master``, which is why
  B1 and B2 decide what a merge would actually be waiting for.

Findings - the residual blockers
================================

These are what the rehearsal was for. Each names its evidence and who can
clear it; none is cleared by this page.

**B1 - the security analysis is switched off.** ``.github/workflows/codeql.yml``
exists, is wired for ``pull_request`` into ``master``, ``develop`` and
``epic/**``, and declares a ``codeql-required`` job - but the workflow is
``disabled_manually`` and its last run of any kind is 2026-11-17. Its trigger
is correct, so the deactivation is the cause. the epic integration contract page still lists CodeQL among the checks a change
gets, so platform and documentation disagree: for this candidate, and for every
``develop`` pull request since mid-November, there is no ``codeql-required``
verdict at all. Enabling a workflow is a repository setting and belongs to a
maintainer, not to a worker.

**B2 - nothing has been approved for the candidate, and nothing is silently
skipped.** All five workflows that do trigger on it (Quality Assurance, Release
gates, Documentation build, Script tests, PR Classification) sit in
``action_required`` across three rounds - 2026-11-28T10:51Z (runs
46137110920, 46137110996), 2026-11-29T14:58Z (runs 46275740163, 46275740173,
46275740192, 46275740200, 46275740207) and 2026-11-29T19:21Z (runs
46300480619, 46300480632, 46300480635, 46300480685, 46300480689). The pull
request is authored by ``github-actions[bot]`` and a first-time-contributor
approval gate holds every run of a bot-authored pull request until a person
approves it. **A person approving those runs is the first real step of this
rehearsal**, and until it happens no gate verdict for ``0.2.0`` exists. An
agent must not approve its own or a bot's runs, so this is deliberately left
undone rather than worked around.

**B3 - the changelog's comparison link cannot serve as the review aid.** The
generated section links ``compare/v0.1.0...v0.2.0``, but the repository has
**no tags**: the baseline ``v0.1.0`` was never tagged, because the first
release of #1578 has not happened and ``skip-github-release`` keeps the planner
from tagging. That is correct behaviour, not a defect - but it means "review
the generated changelog against the actual commit range" cannot be done from
the link the changelog offers. The reviewable anchor is the configured
``last-release-sha`` ``e4b59b976f276abea46fd4ed7733c65610bb2b71`` of
``release-please-config.json``, which is what the planner really plans from and
what ``scripts/test_release_planning.py`` holds against ``commit-search-depth``.
A reviewer comparing the range should know the link stays decorative until the
first tag exists.

**B4 - #1800 and #1610 are still open.** On the reviewed head, ``publish`` in
``.github/workflows/release-promotion.yml`` has ``needs: [verify, docs]``: the
compatibility gates, the security analysis, the full QA suites and the built
image digests are **not** in front of the one job that writes, and the
``artifacts`` input is still a string a person types rather than the digest
output of #1799's build. #1610 (the real documentation release and hosting) is
open as PR #1856, so the documentation half of the readiness claim is unproven.
A rehearsal that flipped ``publish`` under these conditions would produce a
green run standing for nothing - the exact failure mode both issues exist to
prevent.

**B5 - the built image digests do not exist.** With zero runs of
``release-images.yml`` there is no ``sha256:`` digest for either first-party
image, so the promotion's publication rule (one digest per first-party image or
no publication) correctly refuses. This is the expected state at a rehearsal; it
is recorded so that no later run mistakes an empty ``artifacts`` input for a
passed check.

Limitations of this rehearsal
=============================

Stated plainly, because a rehearsal that overstates itself is worse than one
that stops early:

* **Nothing was published.** No tag, no GitHub release, no image tag, no
  ``master`` or ``develop`` write, no environment approval. The protected
  environment was read, never exercised - a human reviewer still has to approve
  a ``publish: false`` run before anyone can claim the approval path works.
* **No container-backed evidence.** This host could not build or run the
  backend image: the prebuilt dependency fingerprint ``15550d953c07`` is not
  published for the current inputs, and BuildKit fails here on a bind mount
  with *function not implemented*. So the OpenAPI candidate document, the
  fresh-install and upgrade-from-#1180-baseline PostgreSQL runs, the image
  smoke test and the attestation verification are **not** covered here - the
  documentation build is the one part of the release path that needs no
  container and therefore did run. They
  belong to ``.github/workflows/quality-assurance.yml``,
  ``.github/workflows/release-gates.yml`` and
  ``.github/workflows/release-images.yml``, whose runs on the candidate are
  exactly the runs blocked by B2 - the pull request's CI is the acceptance
  instance for them.
* **The retry and conflicting-tag paths are proven offline only.**
  ``scripts/test_release_promotion.py`` covers a tag standing elsewhere (a
  conflict, never a move), the re-read of ``master`` after the approval, the
  moved tip and the ``publish: false`` rehearsal. A live retry against the real
  repository needs B2 and B4 cleared first.
* **The planner's re-anchoring for the next version was not observed live.**
  Re-anchoring on the first real tag is observable only after that tag exists;
  what was verified is the anchor contract in front of it - ``last-release-sha``
  and the reachability of its depth - in ``scripts/test_release_planning.py``.
* **Not a substitute for #1610.** No documentation gate was activated or
  claimed. The exact reviewed ``master`` commit must still pass the ordinary
  strict Sphinx build before a stable release is authorized, on the real
  managed Read the Docs configuration #1610 delivers - not on a stand-in.

Clearing order
==============

1. A maintainer approves the pending runs of #1681 (B2) and decides on
   re-enabling the security analysis (B1).
2. #1800 lands, so the gate and artifact verdicts sit in front of ``publish``
   through ``needs`` rather than a hand-kept list.
3. #1610 lands and its isolated documentation evidence exists.
4. The candidate is then re-rehearsed from the top on the exact reviewed commit
   - same commands, this page, results replaced - and only a person flips
   ``publish`` for the real first release afterwards.
