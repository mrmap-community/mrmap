.. _release-sbom:

=============
Release SBOMs
=============

Issue #1973 of epic #1959: the bill of materials that travels with a released
MrMap image. This page owns three things and nothing else: what the SBOM of a
candidate digest claims, how anyone retrieves and verifies it with native
tooling, and what it can and cannot prove. :ref:`versioned-images` owns the
artifact identity - the names, the labels, the candidate tags, the digests and
the provenance attestation; :ref:`security-scanner-benchmark` owns which tool
grades which component and holds the evidence controls used below; the
``Vulnerability monitoring`` section of :ref:`development-code-quality` owns the
alert lifecycle. None of them is restated here.

**Status of this page.** Both builds of
``.github/workflows/release-images.yml`` still state ``sbom: false`` explicitly,
and each build signs its candidate digest with nothing but SLSA provenance
through ``actions/attest``. No SBOM attestation is published today: the
publishing half of the contract below is **not yet wired**, because it lives in
the protected workflow and travels only through the trusted maintainer path.
What is wired today is this page and the offline guard described under
`release-sbom-guard`_, which ties the state of this page to the ``sbom:`` settings of the
builds: the documentation cannot claim an SBOM the workflow does not publish,
and the workflow patch cannot publish one while this page still says otherwise.
Until the wiring lands, the honest answer to "where is the release SBOM" is
*nowhere yet* - ``gh attestation verify`` on a released digest returns the
provenance attestation and nothing else.

The SBOM is advisory evidence, never a release gate. The gates of #1799 and
#1800 - smoke, provenance verification, the promotion approvals - keep judging
exactly what they judge today, and nothing may wait on an SBOM to pass or fail.

What this change delivers
=========================

What ships here is the contract half of the issue: this page and the guard under
`release-sbom-guard`_. It changes no image and produces no document. The
artifact half - a generator that reads the pushed candidate digest and a signed
attestation bound to it - is the half no documentation change can deliver, and
it is still missing (`What still needs the trusted maintainer path`_).

Whether the issue closes is not this page's decision, and it is not one an agent
edit can make either. GitHub closes an issue from the metadata of the pull
request, which a maintainer owns: its title, the messages of its commits, the
linking keyword of its description. None of that is readable from a checkout and
none of it is correctable once a branch is open for review, so this page states
nothing about the keyword the pull request carrying it uses and claims no change
class for itself. An earlier revision asserted both about its own pull request;
a sentence no reviewer can check is the very failure the guard below exists to
catch, wherever it is written. What is verifiable offline - and therefore what
the guard holds - is the record itself: while no build generates, no document an
operator reads may state that a release carries an SBOM, the title of the
change's own commit may not hand the issue to a closing keyword, and the closing
decision is named here as a maintainer's instead of taken here:

**Before a pull request carrying this page merges, a maintainer makes sure its
description does not hand the issue to a closing keyword.** GitHub shuts the
issue the moment a linking pull request merges, so an unchecked keyword leaves a
closed security deliverable of epic #1959 whose only artifact is prose, and the
next auditor reads SBOM coverage no released digest supports. Keeping the issue
open until the artifact exists is a decision of that metadata, not of a file in
this repository. The class of the change is chosen the same way, from
:ref:`commit-classification`: a change whose artifact is missing has no claim on
a class that asserts one.

The criteria of the issue that stay open, in one place so the issue has a
target while it stays open:

1. no generator runs against the pushed candidate digest in either image job;
2. no SBOM predicate is attested onto that digest, so ``gh attestation
   verify`` on a released digest answers with provenance alone;
3. the inventory and native-library controls of
   :ref:`security-scanner-benchmark` have not been run with the chosen
   generator, so no inventory claim of the acceptance criteria may be made;
4. #1971, which owns the inventory and grading tool decision the generator has
   to satisfy, is still outstanding;
5. retrieving and interpreting an SBOM has therefore not been demonstrated by a
   maintainer or operator on a released digest.

`release-sbom-guard`_ is what keeps the record honest while those stay open:
while both builds state ``sbom: false``, no page of this documentation and
nothing in ``CHANGELOG.md`` - the source of a release's notes - may state that
a release carries an SBOM or record this issue as delivered.

What a release SBOM is
======================

The contract the publishing change has to satisfy, per released artifact:

* **One document per image per candidate.** Backend and frontend each get their
  own SBOM, keyed to the candidate's image index; multi-arch is not offered
  (see :ref:`versioned-images`), so today that is the builder's own platform per
  image, and adding a platform later means one SBOM per platform manifest.
* **Generated from the final bytes, by digest and never by tag.** The input is
  the exact digest the build pushed - the same value that leaves the job as
  ``digest``, that ``smoke`` probes, that the provenance attestation covers and
  that ``publish`` of the promotion copies to the version name. No compiler runs
  between the build, the SBOM, the scans, the attestation and the promotion; an
  SBOM of a rebuild is an SBOM of something else.
* **Bound to that digest by signature.** The SBOM is attached as a signed
  attestation with ``subject-digest: ${{ steps.push.outputs.digest }}`` through
  the same ``actions/attest`` path that signs the provenance today, so
  verification proves the document belongs to *this* digest, and a moved or
  swapped artifact breaks verification rather than passing quietly.
* **Machine-readable in a standard interchange format**: CycloneDX JSON and
  SPDX. Neither proprietary nor prose; both are consumable by the tooling the
  repository already uses.
* **An inventory of what is actually in the image**: the Alpine OS packages, the
  installed Python distributions (their ``dist-info`` metadata), the shared
  libraries present as files, and any PEP 770 ``sboms/`` documents the wheels
  carry as sub-components. Embedded SBOMs are *input data to reconcile*, never
  authority over the file listing - see `Reading the inventory honestly`_.
* **Produced without a second publisher.** The build keeps staging candidates
  only, the promotion keeps being the one job that writes a stable name, the
  pinned actions stay the current set (checkout, the four Docker actions,
  ``actions/attest``), and the generator runs as a version-pinned CLI step, not
  as a new third-party action.

Which generator
===============

The issue's own decision procedure: reuse the BuildKit SBOM if it is adequate,
otherwise a maintained generator. Applied to what is known here:

* ``build-push-action``'s ``sbom:`` input is the native first candidate, and it
  stays a candidate only as far as its evidence. Its generators describe the
  build and its OS packaging; nothing in this repository has demonstrated that
  the result names the installed Python distributions or the shared libraries
  bundled inside wheels - the exact components the acceptance criteria demand.
  It is therefore **inadequate until demonstrated**, and a switch to it is a
  reviewed change that must come back with that demonstration.
* The maintained-generator path names Syft (the issue's own example; #1971
  evaluated v1.57.2), run against the published candidate referenced by digest
  and emitting SPDX/CycloneDX. #1971's deferral of Syft + Grype was about
  *grading* - a vulnerability pair that cannot fingerprint the bundled Brotli
  decoder and reads a measured-stale Grype database. Grading stays Trivy's. As
  a *generator* Syft carries the same cataloguing blind spot for that component,
  which is precisely why the evidence rule below applies to whichever generator
  is chosen rather than exempting a familiar one.
* The evidence rule: before anyone states what the inventory can see, the chosen
  generator must be run against the controls of
  :ref:`security-scanner-benchmark` - the vulnerable wheel and the patched
  control - and report what it names. Every scanner row of that page is still
  ``not_run``, so today no inventory claim about native libraries may be made
  by this repository, least of all a completeness claim.

Retrieving and verifying the SBOM of a release
===============================================

The release notes of a version quote the two digests it published. The same
attestation machinery that already proves provenance serves the SBOM:

.. code:: console

    $ digest=sha256:...   # the value the release notes quote for this image
    $ gh attestation verify "oci://ghcr.io/mrmap-community/mrmap-backend@${digest}" \
        --repo mrmap-community/mrmap \
        --signer-workflow mrmap-community/mrmap/.github/workflows/release-images.yml
    $ gh attestation download "oci://ghcr.io/mrmap-community/mrmap-backend@${digest}" \
        --repo mrmap-community/mrmap

The subject of every returned attestation is the digest you asked about -
checked by digest and never by tag - and the SBOM documents are the ones whose
predicate type names CycloneDX or SPDX, distinguished from the SLSA provenance
attestation by that predicate type alone. To read a downloaded document, the
digest-pinned Trivy image of ``.github/workflows/vulnerability-monitoring.yml``
already does it offline, the same way case C9 of the benchmark reads an embedded
SBOM:

.. code:: sh

    # TRIVY_IMAGE: copy the digest-pinned value from the monitoring workflow;
    # a mutable tag is not an acceptable pin for any of these tools.
    $ docker run --rm -v "$PWD:/in:ro" "$TRIVY_IMAGE" sbom /in/backend.cdx.json

Reading the inventory honestly
==============================

The rule #1971 states for scanners applies unchanged to SBOMs: **a document is
evidence about the components its generator can name**, and a component it does
not name is ``unknown``, not absent. Zero findings in a comparison against a
vulnerability feed is evidence only within the named set.

SBOM metadata never overrules the files. The measured example from #1971:
Pillow's wheel carries its own PEP 770 bill of materials, the ``auditwheel.cdx
.json`` inside ``pillow-13.0.0.dist-info/sboms/``, and it names **two**
components while the archive ships eighteen shared libraries - Brotli,
FreeType, HarfBuzz, libjpeg, libpng, libtiff, libwebp and the rest are absent
from it; the sibling document from the same wheel names twenty-four with
vendored entries whose versions are unusable. An SBOM-only pipeline cannot
report a vulnerable decoder that the artifact's own SBOM does not mention. So
the generator catalogs files, embedded SBOMs are reconciled against the
catalogue rather than trusted, and components that are present but ambiguous -
a name without a usable version - are recorded as ambiguous instead of guessed
or dropped.

Stated limits, because a bill of materials invites more trust than it can carry:

* No claim of complete detection without an executed evidence run (see
  `Which generator`_).
* Registry-attached third-party SBOMs - the base image's own attachments - are
  not part of this artifact's inventory; the monitoring workflow records the
  same limitation for its archives.
* The SBOM says nothing about reachability: a vulnerable named component is
  still judged, triaged and alerted by the monitoring workflow, not here.
* Database currency, alert lifecycle and the advisory-complement decision all
  stay with :ref:`security-scanner-benchmark` and the monitoring workflow.

.. _release-sbom-guard:

Guards
======

``scripts/test_release_images.py`` gained the SBOM section of its offline suite
(stdlib only, no network, discovered by ``scripts/check_repo_tooling.sh`` like
the rest of the file). It reads the ``sbom:`` settings and the attestation
predicates out of the workflow - the settings, not the prose, as everywhere else
in that suite - and holds:

* both builds state the setting explicitly and agree with each other;
* this page exists, is in the development toctree, names both interchange
  formats, binds the SBOM to the digest rather than the tag, shows the
  ``gh attestation verify`` / ``gh attestation download`` retrieval, keeps PEP
  770 metadata below the file evidence, and says the SBOM never gates a release;
* **in both states**, because it is the release contract of
  :ref:`versioned-images` and not an SBOM-only rule: no command of the workflow
  publishes an image name - no ``docker push``, ``oras push|cp|attach``,
  ``crane cp|push`` or ``skopeo copy|sync``, and no ``buildx imagetools
  create`` naming a tag - so a companion SBOM job cannot become a second writer
  of a stable name;
* **while generation is off** (the state today): the page carries its pending
  notice and hands the closing decision to a maintainer out loud, and it makes no
  claim about the pull request metadata that decision lives in; no build names an
  SBOM predicate or document it does not produce, no document an operator reads
  states that a release carries an SBOM or records the issue as delivered, and no
  commit message of the change hands the issue to a closing keyword. The
  documentation scan is the whole documentation surface, not two pages: every
  ``.rst`` and ``.md`` under ``docs/source`` plus ``CHANGELOG.md``, which is the
  text the promotion turns into a release's notes. A negated sentence of the
  honest kind - "no SBOM is published yet" - is the state of the world and stays.
  The other half is read where it is actually written: the guard takes the head
  commit's own subject from ``git log``, since that is the line GitHub turns into
  a closing keyword, and it reports the check as not seen rather than as passed
  on a checkout without git;
* **once generation is on**: the pending notice must be gone in the same change,
  each build attests a CycloneDX/SPDX predicate with ``subject-digest`` bound to
  the digest it pushed - the SLSA provenance attestation that is already there
  does not satisfy this - no build grows a second build-push or a raw build
  command (no rebuild for the SBOM), there is still exactly one push per image,
  and any generator line carries an exact version or digest pin.

Tool names do not activate that second block: ``trivy`` is pinned in
``.github/workflows/vulnerability-monitoring.yml`` for *scanning*, so a scan of
the candidate digest is not a generation claim. Activation comes from the
``sbom:`` setting or from an SBOM predicate type.

The activated block is code no build exercises today, so the suite runs it
against mutated copies of the workflow. The violations that must go red:
``sbom: true`` with no SBOM predicate, a companion job running ``oras push``,
``crane cp`` onto ``:latest``, ``docker push`` or a tagged ``imagetools
create``, a surviving pending notice, a generator line that is pulled by a
mutable tag or only says the word "digest", a page that drops its handoff of the
closing decision to a maintainer, a page that states which linking keyword its
own pull request carries, a commit message that hands the issue to a closing
keyword, a documentation or release-notes page that states a release carries an
SBOM, and one that reports the issue as delivered. The allowed paths that
must stay green: a pinned CLI generator plus a digest-bound predicate, the same
predicate on the BuildKit native switch, an ``imagetools create`` that names no
tag, a Trivy scan of the candidate digest, the handoff sentence itself, and the
negated sentences the neighbouring pages carry today.

The pairing of page and workflow is the point: the checks go red if either side
flips without the other, so "we publish SBOMs" can only be true when the
artifact actually carries one.

What still needs the trusted maintainer path
============================================

The functional half of #1973 is a change to the protected
``.github/workflows/release-images.yml``, and per this repository's rules it is
a maintainer-path change, not an agent edit. It is also blocked by #1971, which
owns the inventory and grading tool decision the generator has to satisfy. The
patch has to:

1. generate the SBOM of each pushed candidate digest with a version-pinned
   maintained generator satisfying `Which generator`_, in both image jobs;
2. attest each document onto that digest through the existing ``actions/attest``
   permissions, without touching ``provenance: mode=max``, the candidate tags,
   the smoke probe, ``verify-provenance`` or the promotion's digest interface;
3. run the control evidence of :ref:`security-scanner-benchmark` with the chosen
   generator and commit the graded reports, before any inventory claim;
4. drop the pending notice from this page - the guard demands it in the same
   commit;
5. carry the closing keyword for #1973 in the pull request that does 1-4, so the
   issue closes when, and only when, a released digest actually answers
   ``gh attestation download`` with an SBOM document.

Until 1 to 4 exist on a released digest, #1973 stays open with the criteria of
`What this change delivers`_ listed on it. The pull request that carries this
page, or any part of it, keeps a closing keyword out of its description until
then: the maintainer's step, and the mirror of 5, which no guard can take in
someone else's place. A page and a guard are not the artifact - no documentation
change of any size can complete the issue.

Acceptance beyond the offline guard stays CI's, honestly: that the generator
runs on the real candidate, that the attestation verifies against the pushed
digest from outside the runner, and that the control reports name what they
claim. None of it is claimed here as executed.
