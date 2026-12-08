.. _release-planning:

================
Release planning
================

Issue #1581 of epic #1577 wires the release planner: `release-please`_ reads the
integration history of ``develop`` and prepares the next version and its
changelog entry as a **pull request against ``develop``, and nothing else**.
Cutting a tag or a GitHub release is the promotion of a reviewed version
(issue #1584) and stays an act of people; the baseline it promotes from is the
one #1578 approved and #1579 made canonical (see
:ref:`release-versioning-baseline` and :ref:`canonical-version`).

The four files that carry this
------------------------------

``release-please-config.json``
    the plan: one root component of release type ``simple``, the canonical
    ``VERSION`` as its ``version-file``, the generated projection
    ``backend/MrMap/version.py`` as an ``extra-file``, the Keep a Changelog
    section table, the window anchor, ``skip-github-release``.
``.release-please-manifest.json``
    the last planned version, keyed ``"."``; it must equal ``VERSION`` (pinned
    by ``scripts/test_release_planning.py``) because #1579 made ``VERSION`` the
    single canonical source, and a release PR is exactly the commit that moves
    ``VERSION`` together with its projections.
``.github/workflows/release-planning.yml``
    the transport only: push to ``develop``, a weekly sweep and a manual
    dispatch. It re-reads the config from the branch, holds no secret, has no
    environment and cannot deploy.
``docs/source/development/release-planning.rst``
    this file: the measurements behind every knob. When a key changes, its
    sentence here and its expectation in
    ``scripts/test_release_planning.py`` change in the same pull request.

How a plan is computed, measured on 17.11.2
--------------------------------------------

All of it was measured against ``release-please@17.11.2``, supplied to the
synthetic replay through ``MRMAP_RELEASE_PLEASE_JS``. The workflow pins
``release-please-action@v5.0.0``, which declares ``release-please@^17.6.0``;
the replay's measured version is independent of the action's bundled version.
The synthetic histories replay the shapes #1578 counted on
``develop``: 7585 commits of which 53 parse, 833 GitHub merge commits whose
whole body is the pull request title, and zero tags and zero releases ever
cut. The replay itself is ``scripts/test_release_planning_synthetic.py``; the
raw matrices below were probed the same way.

The window
    release-please computes each plan from the commits between an anchor and
    the branch tip. With ``skip-github-release`` there is never a GitHub
    release on ``develop`` to anchor on, so the anchor comes from two places,
    in this order:

    1. **While no release has ever been promoted** (today's state): the
       configured ``last-release-sha``, measured as
       ``git rev-list -1 --first-parent --before=2023-03-24 origin/develop``
       → ``e4b59b976f`` ("Update django.po, list_permissions.feature, and 39
       more files..."). Its own commit date is 2023-03-24 09:47+01:00 - one
       day after the changelog baseline of ``0.1.0`` (2023-03-23) - and an
       exact date rule cannot be applied on this history: merge commits carry
       old committer dates (the same walk with an explicit
       ``--before=2023-03-24T00:00:00Z`` lands on a merge whose committer
       date is 2021-07-08), so the filter is quoted exactly rather than a
       rule that would not reproduce. The day of the boundary is
       plan-neutral anyway: the anchor and its neighbours are prose-era 2023
       commits that never parse (#1578: 53 of 7585 parse, the conventional
       era starts years later), so no note and no bump hangs on which
       2023-03-2x commit carries the boundary. Everything merged after the
       anchor is unreleased, which is the baseline's meaning: the first
       planned release collects it all. ``commit-search-depth`` (6000) must
       stay larger than the distance between anchor and tip - the offline
       suite measures the distance on every run and fails when the depth
       stops spanning it, because a window that silently truncates is the
       one failure mode that would drop a change from the changelog forever.
    2. **From the first promoted release on** (after #1584): a plain **git
       tag** - nothing else. Verified: with no GitHub release, the planner
       backfills the release from the tag whose name matches the manifest
       version (``v0.2.0`` for a root component with the default tag
       settings), and the window restarts at that tag's commit. The tag is
       created on the release branch by #1584; what makes it visible to the
       ``develop`` plan is that the tag's commit reaches ``develop`` with the
       ordinary ``master`` → ``develop`` synchronisation the git conventions
       already allow. Until that merge lands, the ``develop`` window replays
       from the old anchor - not a wrong number, but a reason to synchronise
       promptly after a promotion.

    The merged-but-untagged guard: if a release PR is merged on the target
    branch and no tag matches it, the planner is meant to refuse to open new
    release PRs ("untagged, merged release PRs outstanding - aborting",
    ``manifest.js::createPullRequests``). That is the behaviour #1581 relied on
    when it let ``develop`` carry a merged plan with no tag, and it did not
    hold. Measured on the repository: after the 0.2.0 plan of #1681 merged, the
    push that merged it opened a second plan, for 0.3.0 (#1934), while the
    promotion of 0.2.0 (#1933) was still queued and no ``v0.2.0`` tag existed.
    The two changelogs listed the same commits twice - 157 entries each, 153 of
    them identical. With no tag to anchor on, the planner had fallen back to
    ``last-release-sha`` of ``release-please-config.json`` and replanned the
    whole window, and the guard that reads the pull-request search API never
    fired. So the planner no longer decides *whether* it runs: the workflow of
    #1935 asks the question in the open, before the action, and stands down
    until the version ``develop`` carries is a published stable release whose
    tag commit ``develop`` carries. See *Deferring the next plan* below.

The parsing
    A commit contributes only what ``conventional-commits-parser`` reads from
    its message. The repository's carriers contribute through the body: the
    merge commit subject never parses, the first body line - the pull request
    title - is split out and parsed, and a footer paragraph travelling in the
    same merge message (``BREAKING CHANGE: ...``, ``Release-As: ...``) parses
    with it. Legacy prose contributes nothing, forever; that history stays
    what #1578 said it is. A pull request's own commits are folded into its
    carrier and contribute notes only through the carrier.

The bump
    ``DefaultVersioningStrategy``, measured from the parse above:

    ======================================  =============  ===========  ======================================
    window                                  default        this config  why
    ======================================  =============  ===========  ======================================
    ``feat``                                0.1.0 → 0.2.0  0.2.0        minor
    ``fix`` / ``perf`` / ``refactor`` /     0.1.1          0.1.1        patch
    hidden-but-parsed types
    ``feat`` + ``fix``                      0.2.0          0.2.0        highest wins
    ``feat!`` or a ``BREAKING CHANGE``      1.0.0          0.2.0        ``bump-minor-pre-major``: below 1.0.0
                                                                        a breaking change is the minor this
                                                                        project promised
    ``docs``/``chore``/… only               0.1.1          -            notes empty → no PR at all
    ======================================  =============  ===========  ======================================

    ``bump-minor-pre-major`` is the recorded Q2 answer of #1578 (Accepted: A,
    ADR-0002): below 1.0.0 a breaking change is the MINOR this project
    promised. Without it, the first breaking window would jump the pre-1.0
    project to ``1.0.0`` - a major release nobody planned, decided by nothing
    but the adoption of a commit-message convention.
    ``bump-patch-for-minor-pre-major`` stays off: it would also demote ``feat``
    to patch.

The notes
    ``changelog-sections`` is the release-facing echo of ``scripts/pr_classify``
    (measured output: ``### Added`` for the feat carrier, ``### Fixed`` for the
    fix carrier, each entry linking its commit - and its pull request, since
    the hosted reader associates the merged pull request with the carrier
    commit through the same query). ``feat``→Added, ``fix``→Fixed,
    ``perf``/``refactor``/``revert``→Changed; the six classes the #1578 matrix
    keeps out of the release notes are ``hidden``. A hidden class still parses:
    a ``chore``-only window *bumps* nothing visible because empty notes mean no
    pull request (strategies/base.js returns no candidate) - verified with the
    ``docs and chore windows prepare nothing`` scenario. This is the recorded
    Q4 suppression (Accepted: A, ADR-0002), kept as reversible as Q2's knob.

What the config must not be read to decide
-------------------------------------------
Prereleases: nothing here produces one; the SemVer grammar of #1579 carries
``-rc.1`` fine and #1584 owns whether a prerelease is ever cut. Q1-Q6 of #1578
were answered by a maintainer on 2026-11-25 through ``scripts/decisions`` and are
policy in ADR-0002, so the two config knobs that touch them are no longer a
reversible guess: ``bump-minor-pre-major`` is the recorded Q2 answer and the
hidden section table is the recorded Q4 answer. Both stay one key away from the
alternative reading on purpose - a recorded decision is still changed by a
reviewed pull request, and none of them authorises a tag: the readiness gates
#1798..#1801 and #1610 stand in front of the first publication.

The found gap: a bang title that only GitHub sees
---------------------------------------------------
Measured, and not fixable from the config: a merge carrier whose title carries
the bang marker (``feat!: ...``) is **not** parsed - release-please 17.11.2
splits the pull-request title out of the merge message with a regex that knows
``type(scope):`` but not ``type!:`` - so a breaking change announced *only* by
a bang in the title contributes neither note nor bump. The repository's own
``PR Classification`` check still reports the bang and the breaking fact on the
pull request, so nothing is lost between people; what the planner needs is the
fact in a place it can read. Three reviewed ways, in order of preference:

* write the breaking fact where the merge message carries it: let the title
  stay ``feat:`` and put ``BREAKING CHANGE: ...`` as the explanatory paragraph
  of the pull request description *into the merge commit message* (GitHub
  shows it there and release-please reads it there - measured: type ``feat!``,
  bump 0.2.0 with this config);
* ``BEGIN_COMMIT_OVERRIDE`` in the pull request description - read from the
  pull request body and measured to parse a bang header (``feat!``);
* the manual dispatch of the workflow, which passes a reviewed explicit
  ``release_as`` - measured to override the computed bump (``0.9.0``).

The synthetic suite pins the gap itself (``a bang title alone prepares nothing
and says so in the log``) so that a future release-please that closes it shows
up as a failing scenario, not as a silent change of behaviour.

Deferring the next plan
------------------------
#1935 moves the answer to "may a new version be planned yet?" out of the
planner and into ``release-planning.yml``, in front of the action, where the
offline suite can execute it. The planner still computes the version; it no
longer decides whether it runs. One step, *Verify the last release is published
and synchronized*, reads ``develop`` as it is now - a checkout of
``refs/heads/develop`` at full depth, fetched by name, never the ref or SHA
that triggered the run, because a queued ``workflow_dispatch`` still carries
the SHA it was created at - and asks of the version ``VERSION`` carries:

=============================================  =========  ==========================================
state of the release ``v<VERSION>``            the step   because
=============================================  =========  ==========================================
no ``v*`` tag has ever been cut                plan       the bootstrap of #1578: no previous release
                                                          to wait for
the GitHub release does not exist              skip       ``release-promotion.yml`` has not published
                                                          this version yet
the release is a draft or a prerelease         skip       it is not a published stable release
the release is published, the tag is absent    **fail**   a promotion died between its two writes
the tag's commit is not on ``develop``         skip       publish, then merge ``master`` into
                                                          ``develop``
published, and ``develop`` carries the tag     plan       the steady state
anything the step cannot read                  **fail**   a guard that skips on an outage is how an
                                                          unpublished version gets planned again
=============================================  =========  ==========================================

Two rows carry a decision worth naming. The bootstrap exemption is *"no*
``v*`` *tag exists at all"*, not "no tag for this version": measured on the
defect, ``VERSION`` was ``0.2.0`` and the only tag in the repository was
``v0.1.0``, so a per-version exemption would have planned 0.3.0 exactly as
before. And the fourth skip is the synchronisation half of the issue's title -
the promotion of #1584 cuts the tag on the release branch, so the tag reaches
``develop`` only with the ``master`` → ``develop`` merge that follows a release.
A plan made before that merge is the duplicate of #1934: the same commits,
counted a second time. The skip says so, and names the remedy.

A deferred run is green, not red. The step records why it stood down and the
planner step is skipped by ``if: steps.last_release.outputs.plan == 'true'``,
which keeps the queue unblocked; the next push to ``develop``, the weekly
schedule or a manual dispatch asks again. The reviewed ``release_as`` override
changes *which* version is planned, never *whether* planning is allowed at all.
The step writes nothing - the release and the tag belong to
``release-promotion.yml`` - and it asks nothing the job was not already given:
no new permission, no new secret beyond the job's own ``GITHUB_TOKEN``, no
script file, no dependency, no state between runs.

Operational notes
------------------
* Checks on the PR the planner opens: GitHub does not run workflows for the
  first push of a pull request created by ``GITHUB_TOKEN``; they run on every
  later push, and reopening triggers them. A reviewer who wants the green
  badge before merging pushes an empty commit or closes and reopens.
* A re-run is a recomputation, not a second pull request: the planner updates
  its own open PR (branch ``release-please--branches--develop``), and the
  concurrency group in the workflow keeps one run at a time against the tip.
* ``release-as`` (dispatch input) is the reviewed override; so are the
  ``Release-As`` footer and ``BEGIN_COMMIT_OVERRIDE`` in a description that
  travels into the merge message. Everything else stays the history's answer.
* Merging the release PR belongs to a promotion run of #1584 (see the guard
  above). An uncoordinated merge does not freeze the planner: it measured as a
  second plan over the same commits (#1934), which then sits unmergeable until
  the promotion catches up. The preflight of #1935 is what keeps that queue
  clear now.
* When the window distance nears ``commit-search-depth``, raise the key - or,
  better, land the promotion that anchors windows on tags; the offline suite
  fails before a truncation can ever happen.

Running the suites
-------------------
.. code-block:: console

    $ python3 scripts/test_release_planning.py
    # config/manifest/workflow/changelog/projection coherence, and the preflight
    # of #1935 executed against throwaway repositories with a scripted gh;
    # offline, stdlib, seconds; part of scripts/check_repo_tooling.sh

    $ npm install --prefix /tmp/rp release-please@17.11.2
    $ MRMAP_RELEASE_PLEASE_JS=/tmp/rp/node_modules/release-please/build/src/bin/release-please.js \
        python3 scripts/test_release_planning_synthetic.py
    # replays the shipped config over synthetic histories: bump arithmetic,
    # suppression, the bang gap, the no-op window, the reviewed override and
    # the post-promotion re-anchor with no repeated note - dry runs against a
    # mock GitHub that answers reads and writes nothing anywhere

Without node or the package the synthetic suite reports SKIP per scenario with
the command that makes it real, like the docker-probing suites of
``scripts/`` before it.

What could not be measured
---------------------------
One behaviour speaks through an API the offline mock does not carry and is
recorded from the tool's source instead of from a run: the pull-request link in
a changelog entry (the local mode used by the dry runs associates pull requests
by regex on the subject and links the commit; the hosted action reads the
association from the same GraphQL query that carries the commit message, so
the entry links the pull request). It belongs to the first real planning run on
``develop`` as its first observable, and that run is what review of this
issue's pull request prepares.

The merged-but-untagged guard stood in that list until it was observed on the
live repository, and what it showed is recorded above: it did not fire, and the
preflight of #1935 is the answer to that. What remains unmeasured offline is
the preflight inside the hosted runner. The offline suite runs the step's own
shell against throwaway repositories, a real ``git`` and a scripted ``gh``,
which covers every decision it makes; the runner's environment around it - the
checkout it is handed, the token it is given - is observable only in a run.

.. _release-please: https://github.com/googleapis/release-please
