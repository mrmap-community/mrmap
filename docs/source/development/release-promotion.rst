.. _release-promotion:

=================
Release promotion
=================

Issue #1798 of epic #1577 reconciles the promotion with the develop-first
policy: ONE reviewed ``develop`` → ``master`` pull request per release, the
build, the approval and the publication all bound to that pull request's
**merge commit**, and no orchestrator of our own in between. The planner
(#1581, :ref:`release-planning`) prepares the version on ``develop``; the
gates (#1583, :ref:`release-compatibility-gates`) judge a candidate; this is
what happens once a person has merged, and it is one workflow of jobs that
judge, jobs that run, and one job that writes.

The mechanism is `.github/workflows/release-promotion.yml`: ``verify``; the
required jobs of #1800 — ``qa``, ``gates``, ``images`` and the documentation
build ``docs`` of #1609, each a ``uses:`` of the workflow an ordinary change
already runs, called with the commit ``verify`` proved; and ``publish``, the one
job that writes. It needs every required job itself through ``needs``, so GitHub
never schedules it while any of them is red, is guarded by one ``concurrency``
group and the one protected environment of the release, and is written with
nothing but the ``git`` and ``gh`` CLIs that already run on a runner. CodeQL
is deliberately not a required job, and :ref:`the section below
<what-is-not-required-and-why>` says so instead of leaving it an oversight.
promote, and ``workflow_call`` exposes the same jobs to the consumers of #1609
and #1800 so nobody maintains a second copy of them. There is no promotion
script, no subcommand to run host-side, no state file and no journal: the run
list is the record, and re-dispatching is the retry story.

Why there is no orchestrator
============================

This is the part of #1798 that removed code, so it is worth stating as
positively as the parts that added it.

* **One dispatch answers and, when approved, publishes.** Nothing sits
  half-done waiting for a later dispatch to notice. ``verify`` decides one
  question about one commit; ``publish`` consumes the answer through ``needs``.
  A state machine exists to be reconciled, and reconciling it was the work.
* **The facts that decide publication are GitHub's, read through ``gh``.** A
  release happens when the reviewed release pull request is merged and
  ``master``'s tip *is* that pull request's merge commit. Both answers are
  fetched, never remembered — which is exactly what a state machine had to
  keep in sync and could get wrong.
* **A required check cannot be bypassed, so the workflow does not
  re-implement one.** A pull request becomes merged only through branch
  protection, and protection refuses the merge while a required check is
  missing, pending or red. ``merged`` with a ``mergeCommit`` therefore *is* the
  evidence that the commit was built and tested on the reviewed tree. Naming
  the specific jobs and pinning the built image digests to that commit is
  #1800; producing them is #1799. This workflow trusts the one thing GitHub
  cannot be talked out of.
* **Approval is the environment, and the environment covers the one job that
  writes.** Splitting the write across jobs would mean either an approval per
  job — a person clicking twice for one act — or a job that writes without an
  approval at all.
* **Publication is not a side effect of a rerun.** ``publish`` re-reads the tag
  at the moment of writing and refuses a tag that stands on another commit, so
  a rerun cannot move, duplicate or quietly complete a release somebody else
  already made.

What the rehearsal measured
===========================

release-please's own ``github-release`` command is the supported way to turn a
merged release pull request into a tag and a release, and it was rehearsed here
end to end on a throw-away repository before deciding. Two upstream facts make
it unusable for *this* repository as it is configured today, and both are worth
recording because they are the reason ``verify`` is a step at all:

* it creates the tag on the release pull request's **base branch** — which for
  us is ``develop``, because #1581 plans on ``develop``. It can therefore only
  ever tag ``develop``, the one thing #1577 and #1581 forbid. Measured:
  ``--target-branch master`` finds no releases to build and POSTs no ref,
  because ``master`` carries no release pull request of its own.
* with ``skip-github-release: true`` — which #1581 sets precisely so
  ``develop`` stays tag-free — it builds no release at all. Measured: 0 refs
  and 0 releases POSTed for a merged release pull request.

Everything upstream still owns stays upstream's: the plan, the version, the
changelog, the release pull request and the merge. Only the tag and the GitHub
release are written here, with ``git tag`` and ``gh release create``, standing
on the commit ``verify`` proved.

The jobs
========

``verify`` answers, in order, and stops on the first no:

1. is the dispatched version a reviewed ``MAJOR.MINOR.PATCH`` — a prerelease is
   never a promotion candidate;
2. is there a **merged** ``develop`` → ``master`` pull request, and what is its
   merge commit (the newest such pull request, since that is the release);
3. is ``master``'s tip still exactly that merge commit — if ``master`` moved
   after the reviewed merge, this run publishes nothing;
4. does that commit carry the dispatched ``VERSION``; and
5. if a ``v<version>`` tag already exists, does it stand exactly on that
   commit. Anywhere else is a conflict, and a published tag is never moved.

It writes nothing. Its outputs — merge commit, version, tag — are what every
later job receives through ``needs``, and the commit each required workflow is
called with. No required job takes a revision from anywhere else: a called
workflow inherits its caller's revision unless it is told otherwise, so a gate
that was not given the commit would have judged the promotion's dispatch commit
instead of the candidate. Each called workflow therefore pins its own checkout
to the input and asserts the tree it actually holds before it runs anything.

``docs`` is the required documentation build of the release (#1609, epic #1589):
it calls `.github/workflows/docs.yml` — the workflow an ordinary change already
runs, not a copy of its steps — with the commit ``verify`` proved. That job
checks the revision out and builds the portal strictly, ``-m sphinx -b html -E
-W --keep-going`` from the one pin file ``backend/.requirements/docs.txt``,
offline and without a credential, so the build's native exit status is the gate
and a warning is a red build. It publishes nothing; the public documentation of
a release is the managed service's own build of the approved tag
(:ref:`docs-hosting-release-gate`).

The required jobs are where #1800 lives, and the rule behind them is that a
release runs the checks that already exist rather than a second set invented for
releases. Each is one ``uses:`` line plus the commit; none of them carries a
copy of a test command, a runner or a credential that its own workflow does not
already have, so a release cannot pass a check an ordinary change skipped, and a
change cannot be green on a suite the release never ran. ``publish`` needs all
of them directly — not a summary of them — because a dependency GitHub itself
enforces cannot be talked out of by anything the run wrote, and because a
verdict job is only ever a second answer to a question already answered: a
summary that could also veto is a verdict able to disagree with the real one, and
a summary that could not was a step waiting to be edited out.

What ``publish`` does before it touches a ref is print what the approval is being
given for: the required jobs and their conclusions from this run's ``needs``
context, the two image digests, the verified merge commit and the version. That
is the reviewer-facing evidence of #1800 — the run's own job results, rendered,
rather than a document the release wrote about itself.

.. admonition:: Why there is no evidence file, and no evidence job either
   :class: note

   #1583 shipped ``release_gates.py promote``, which consumed a JSON file a
   promotion workflow wrote by hand — ``tests``, ``sonar``, ``dependencies``,
   ``artifacts``, each asserting a status and a sha — and attested
   ``(sha, version, channel)`` to those claims. Every claim was somebody's
   assertion about a different run, and the parser could only prove the claims
   were well shaped and mutually consistent. #1800 replaced the whole path with
   GitHub's record of the jobs that just ran for this commit: the subcommand,
   its evidence format and its tests were deleted rather than kept beside the
   native mechanism, because a second attester is a second verdict that can
   disagree with the only one anyone should read.

   The review of #1800 removed the remaining half of the same idea. The
   ``evidence`` job read those conclusions again and could only be redundant —
   ``publish`` already needed each job itself — or wrong, since anything able to
   reach a different answer from the run is one more thing to get right. Its
   ``publish_evidence`` parser, its evidence format and its tests went with it,
   and what survived of its purpose is a step that prints, not one that decides.
   See :ref:`release-compatibility-gates` for the three gates that remain — those
   are genuine MrMap domain checks that nothing else performs.

.. _what-is-not-required-and-why:

What is not required, and why
=============================

The required set is the four jobs above, and the absence of the others is a
decision rather than an oversight, so it is named.

* **CodeQL** analyses the *tree*, on push, on pull request, on merge group and
  weekly (:ref:`github-flow-transition` records it as not a required context on
  either permanent branch). A release dispatch of a commit that is already
  ``master``'s tip has been analysed as that exact tree by the push event that
  landed it, so a second scan inside the promotion re-runs a scan of a tree
  rather than testing something about the act of publishing. A release must not
  wait on a scanner it cannot influence, and a scanner must not become the
  reason a promotion is re-dispatched.
* **Dependency scans and coverage uploads** belong to the workflows that own
  them; the promotion calls the QA workflow, which carries them, and does not
  re-declare them.
* Anything a person must decide is not a job at all: the merge and the protected
  environment approval stay human acts.

``publish`` runs behind the protected environment and re-reads ``master`` and
the tag rather than trusting what ``verify`` saw minutes or hours earlier:

* with ``publish`` false, the default, it is a **rehearsal**: it builds the
  release body, prints it, and writes no ref;
* with ``publish`` true it requires one ``sha256:<64 hex>`` digest per
  first-party image before writing anything — a release body whose digests are
  missing or malformed is an audit trail that dead-ends — and refuses a
  changelog with no ``## [<version>]`` section, because the notes a person
  reviewed *are* the release body; the digests it quotes are the ``images``
  job's outputs of this run, so a release can name only bytes this run built,
  smoke-tested and had attested (#1799). #1800 removed the ``artifacts`` input
  that used to carry them: text a dispatcher assembles is the one channel
  through which a digest could name bytes nobody built;
* then the annotated tag ``v<version>`` on the verified commit, peeled for the
  comparison (a tag object's sha is not its commit's), and the
  ``gh release create`` for it **in the same run**: a ``GITHUB_TOKEN`` push of
  a tag emits no workflow event, so nothing may hinge on catching one later;
* if the tag and its release already stand where this run would put them, the
  run is a skip and duplicates nothing.

The protected environment
=========================

``publish`` runs behind the environment ``release-stable``; its required
reviewers ARE the manual approval the acceptance criteria demand, and the
environment deployment log is the answer to "who approved this release".

Two facts before the first run, because GitHub cannot know them:

* an administrator must create the environment **with required reviewers
  before the workflow is first used** — GitHub auto-creates a
  referenced-but-missing environment UNPROTECTED on the first run, which is
  exactly the hole this issue exists to close;
* publication stays rehearsing until a person flips the input, which is the
  deliberate act and belongs to nobody's convenience. The required jobs of #1799
  and #1800 — including the documentation build of #1609 — are wired in front of
  ``publish`` through ``needs``, so a green ``publish`` means every one of them
  was green for the exact commit, and a red or missing one means Actions never
  scheduled the writing job at all. What still needs a real stack, and what an
  offline walk can only rehearse, is listed in
  :ref:`release-lifecycle-dry-run`.

Offline checks
==============

`scripts/test_release_promotion.py` runs the **workflow's own step scripts**:
they are read out of the committed YAML and executed against throw-away
repositories whose "origin" is a local bare repo, with a journaling ``gh`` shim
in ``PATH``. The reading is done by `scripts/workflow_steps.py` rather than a
YAML library, because PyYAML is no stdlib dependency and the runner that
executes these suites has none — a suite that needed it would either fail shut
or, worse, skip its checks and still report a pass. A test cannot pass by
drifting from the workflow, because there is no second copy of the logic to
drift from. It pins each refusal — no merged
release pull request, ``master`` moved after the merge, the version the commit
does not carry, the tag on a foreign commit, the malformed or missing digest,
the unfolded changelog section — seen REFUSED with nothing written, then the
same worlds promoted to green, with the re-run proving that "already published"
is a skip. `scripts/test_release_lifecycle_dry_run.py` drives the
same scripts through the whole lifecycle. Both run in
`scripts/check_repo_tooling.sh`, and the wiring of the documentation job — the
exact SHA it is handed, and that nothing runs without it — is read out of the
workflow by `scripts/test_release_promotion.py`.

Deliberate limits, named
========================

* **No prereleases.** The planner may propose one (#1579's grammar carries
  ``-rc.1``); ``verify`` refuses one. Q1-Q6 of #1578 are answered policy now
  (ADR-0002) and Q5 makes a release candidate conditional on a supported,
  tested upgrade baseline, which #1800 has to verify first — so the stable path
  is complete and prerelease semantics stay unopened rather than invented here.
* **No rolling aliases.** Q1 of #1578 answered the tag shape and approved no
  alias, so no stable version tag moves once written and neither the
  promotion workflow nor the image build of ``release-images.yml`` can name one
  until a reviewed alias ledger is on record.
* **The tag is the anchor.** The planner re-anchors ``last-release-sha`` from
  the tag itself (see :ref:`release-planning`); promotion emits the tag and the
  release in one run rather than reacting to events.
* **A called workflow runs on its caller's revision unless told otherwise.**
  Every required job is therefore pinned twice over: the promotion passes
  ``sha: ${{ needs.verify.outputs.merge_commit }}``, and the called workflow
  declares the input as required, checks that revision out and asserts the tree
  or the image it is about to judge really carries it. ``test_release_promotion.py``
  reads those assertions out of the *called* files, so a gate that quietly
  stopped honouring the input goes red here instead of staying green for the
  wrong commit.
* **No self-merge** — the rule the retired claim board carried, unaffected by
  its removal: an agent opens, a person reviews, merges and approves the
  environment deployment.
