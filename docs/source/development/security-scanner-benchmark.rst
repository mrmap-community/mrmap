.. _security-scanner-benchmark:

=========================================================
Native library detection: scanner benchmark and selection
=========================================================

Issue #1971. This page decides which vulnerability scanners MrMap relies on for
one specific blind spot: a shared library that a Python wheel carries inside the
artifact. It complements the ``Vulnerability monitoring`` section of
:ref:`development-code-quality`, which owns the alert lifecycle and what the
existing workflow scans, and it does not restate it.

**Status of this page.** The specimen, the patched control and every cataloguer
claim below were measured on 2026-12-15. The scanner runs themselves were
**not executed**: the recording runner had no container runtime, no scanner
executable and no permission to install one. Every case row therefore reads
``not_run``, and the go/no-go for the second tool is **outstanding**, escalated
to the maintainers below. No row of this page may be read as a measurement until
a host with a container runtime fills it in with the commands given here.

The defect class, measured
==========================

Issue #1966 was closed by #1968: the backend image now builds Pillow from
source and takes Brotli from Alpine, because the official wheels bundle a Brotli
decoder in the affected range. The monitoring workflow that was supposed to see
it did not. This page starts from what the vulnerable artifact actually
contains, so the benchmark tests the real blind spot rather than a hypothetical
one.

The specimen is ``pillow-13.0.0-cp313-cp313-manylinux_2_27_x86_64.manylinux_2_28_x86_64.whl``,
sha256 ``5f56499c1a74d2b862beb0c33b8016f99d095858455df9d21583bbbc1c15b582``,
7142544 bytes, 144 entries, its digest compared with the one the PyPI JSON API
publishes for that filename. It is the wheel the previous image installed. It
ships 18 shared libraries in ``pillow.libs/`` (14686786 bytes) next to 8
extension modules in ``PIL/``:

.. code:: text

   libXau 6.0.0            libjpeg 62.4.0       libwebp 7.2.0
   libavif 16.4.2          liblcms2 2.0.19      libwebpdemux 2.0.17
   libbrotlicommon 1.2.0   liblzma 5.8.4        libwebpmux 3.1.2
   libbrotlidec 1.2.0      libopenjp2 2.5.4     libxcb 1.1.0
   libfreetype 6.20.6      libpng16 16.58.0     libzstd 1.5.7
   libharfbuzz 0.61450.0   libsharpyuv 0.1.2    libtiff 6.3.0

Two of those files are the vulnerable component: ``libbrotlicommon-53534446.so.1.2.0``
(sha256 ``72c1ab487e4bd44c906336747bf1926cbf5f164f9d05e0b4fd18b7d8d113b7fe``)
and ``libbrotlidec-7e5462ba.so.1.2.0`` (sha256 ``1b497acc3d8d8e1fc286088f0c288be7c0c54bf5a8fa94b12b23e54de205d48c``).
Neither is named by any ``PIL/*.so``: the extension modules declare ``libc``,
``libjpeg``, ``libopenjp2``, ``libtiff``, ``libxcb`` and ``libz`` in their
``NEEDED`` entries, and ``libfreetype-57f805ba.so.6.20.6`` is what names
``libbrotlidec.so.1``. The decoder is a second-level dependency of the wheel,
which is why a scanner that stops at the declared imports of the extension
modules never reaches it.

The wheel also carries its own bill of materials, as PEP 770 requires:
``pillow-13.0.0.dist-info/sboms/auditwheel.cdx.json``, CycloneDX 1.4, generated
by auditwheel 6.8.2. It names **two** components - ``pkg:pypi/pillow@13.0.0``
and ``pkg:rpm/almalinux/libXau@1.0.9-3.el8`` - while 18 bundled files are in the
archive. Brotli, FreeType, HarfBuzz, libjpeg, liblcms2, liblzma, OpenJPEG,
libpng, sharpyuv, libtiff, libwebp, libxcb and zstd are all absent from it. An
SBOM-only pipeline cannot report the vulnerable decoder for an artifact whose
SBOM does not mention it, whatever the scanner's database contains.

The sibling ``sboms/pillow-13.0.0.cdx.json`` from the same wheel lists 24
components, and its vendored entries carry names without usable versions:
FreeType 2.14.3, HarfBuzz 14.5.0, libjpeg/libjpeg-turbo 3.2.0, libavif 1.4.2,
libimagequant 4.4.1, raqm 0.11.0 and FriBiDi 1.0.17. The two SBOMs disagree
with each other and neither agrees with the archive.

The patched control is the image ``docker/backend/alpine.Dockerfile`` builds
today: ``python:3.15.3-alpine3.24``, ``Pillow==13.0.0`` from
``backend/.requirements/base.txt`` built with ``--no-binary=Pillow``, and
``apk add 'brotli-libs>=1.2.1'`` plus the other libraries Pillow links against.
Its Brotli is the Alpine package, which the fix reached at ``1.2.1-r0``.

The CVE under test
==================

CVE-2026-111497 (GHSA-9v8h-qqgm-4m35), an out-of-bounds write in the Brotli
decoder, reported for Brotli 1.0.3 through 1.2.0 and fixed in 1.0.10, 1.1.1 and
1.2.1. Three independent sources were checked, because a benchmark whose
expected answer is wrong measures nothing:

- Alpine's security database for v3.24 ``main`` records ``secfixes``
  ``1.2.1-r0`` → CVE-2026-111497 for the ``brotli`` package.
- The v3.24 ``main`` ``APKINDEX`` ships ``brotli``, ``brotli-libs``,
  ``brotli-dev``, ``brotli-doc`` and ``brotli-static`` at ``1.2.1-r0``.
- The GitHub Advisory Database lists the identifier under GHSA-9v8h-qqgm-4m35
  with the summary *"Out-of-bounds write in the Brotli decoder ("Node2Shell")
  also affects the PyPI Brotli package"*. The unauthenticated JSON API returned
  404 for that advisory while the page resolves, so the identifier is quoted
  from the page.

There is no fixed upstream wheel to scan: Pillow 13.0.0 is the newest release on
PyPI, and the 12.2.0 manylinux wheel bundles the same decoder version
(``libbrotlicommon-785b7a00.so.1.2.0``, ``libbrotlidec-08d35d18.so.1.2.0``).
The only remediation is the source build the Dockerfile performs.

The false positive probe is ``pip-26.3.1-py3-none-any.whl`` (1951159 bytes):
``pip/_vendor/vendor.txt`` pins ``setuptools==70.3.0`` and ``pip/_vendor/pkg_resources/__init__.py``
carries that code, but the wheel contains no setuptools ``dist-info``, so no
setuptools distribution is installed. A tool that reports vulnerable setuptools
there has matched a vendored copy that is not an installed component. The
identifier the issue names for this probe is issue-supplied and was not
independently confirmed, so the case tests the mechanism, not that identifier.

Raw evidence for this section, machine readable:
:download:`security-scan-benchmark-1971.json <evidence/security-scan-benchmark-1971.json>`.
The wheel and its ``.so`` files are deliberately **not** committed - the
repository must not carry a vulnerable executable, and the digest above plus the
download commands below reproduce the artifact byte for byte.

How a case is scored
====================

Each case is one tool against one target, with a pre-registered expected answer.
Classifications are fixed before the run:

.. list-table::
   :header-rows: 1
   :widths: 22 78

   * - Label
     - Meaning for this benchmark
   * - ``true_positive``
     - The component is vulnerable and the tool reports that component and that
       CVE; on the patched control it also covers correctly reporting nothing
       for a package that is fixed, which is the difference between a fingerprint
       and a keyword match.
   * - ``false_positive``
     - The tool reports a vulnerable component that is not present or not
       reachable, such as the vendored setuptools that pip carries but does not
       install.
   * - ``false_negative``
     - The vulnerable component is present and the tool reports nothing for it.
   * - ``unknown``
     - The tool did not analyze the component at all: unsupported format,
       skipped path, stale database, absent cataloguer. Recorded separately from
       a clean result, never folded into one.

The last row is the rule the whole page turns on. A zero-finding report is
evidence only about the components the tool can name, so **every case records
the analyzed component count next to the verdict**, and case C12 checks it
against the 18 bundled libraries and 8 extension modules the specimen contains.
This is the same discipline ``Vulnerability monitoring`` applies to missing
targets, applied to components instead of targets.

The case ledger
===============

Durations are wall-clock seconds for the whole command, including database
download, on the first cold run and the second warm run, because the download is
what made the monitoring workflow slow enough to matter.

.. list-table::
   :header-rows: 1
   :widths: 6 26 14 22 14 18
   :stub-columns: 1

   * - ID
     - Target
     - Tool
     - Expected
     - Verdict
     - Cold / warm seconds
   * - C1
     - Specimen wheel unpacked
     - Trivy ``fs``
     - CVE-2026-111497 vs brotli 1.2.0
     - not_run
     - - / -
   * - C2
     - Specimen wheel unpacked
     - Syft + Grype
     - CVE-2026-111497 vs brotli 1.2.0
     - not_run
     - - / -
   * - C3
     - Specimen wheel unpacked
     - cve-bin-tool
     - CVE-2026-111497 vs brotli 1.2.0
     - not_run
     - - / -
   * - C4
     - Specimen wheel unpacked
     - earlylight ``scan fs``
     - CVE-2026-111497 vs the bundled decoder
     - not_run
     - - / -
   * - C5
     - Patched control image
     - Trivy ``image``
     - no brotli finding
     - not_run
     - - / -
   * - C6
     - Patched control image
     - earlylight ``scan image``
     - no brotli finding
     - not_run
     - - / -
   * - C7
     - Alpine base with ``brotli-libs=1.2.0-r0``
     - Trivy ``image``
     - CVE-2026-111497 with fixed version 1.2.1-r0
     - not_run
     - - / -
   * - C8
     - Alpine base with ``brotli-libs=1.2.1-r0``
     - Syft + Grype
     - no brotli finding
     - not_run
     - - / -
   * - C9
     - The specimen's embedded CycloneDX SBOM
     - Trivy ``sbom``
     - no brotli finding, 2 components analyzed
     - not_run
     - - / -
   * - C10
     - pip 26.3.1 wheel unpacked
     - Trivy ``fs``
     - no setuptools finding
     - not_run
     - - / -
   * - C11
     - ``base.txt`` plus the pip wheel
     - OSV-Scanner
     - findings for pinned distributions only
     - not_run
     - - / -
   * - C12
     - Specimen wheel unpacked
     - all tools
     - analyzed count vs 18 libraries + 8 modules
     - not_run
     - - / -

Expected classification per case, which is the answer key the scorer grades
against: ``false_negative`` for C1, C2, C3 and C9 - the cataloguers cannot name
a library none of their rules fingerprints; ``true_positive`` for C4, C5, C6 and
C7; ``unknown`` for C8, whose database age must be printed with the result;
``false_positive`` for C10 and C11 if a finding appears; ``unknown`` for C12
until the counts are read out of the reports. Each row also records the tool
pin, so a verdict can always be attributed to a version.

What the candidates can name
============================

Measured against each project's own documentation and repository at the
recorded date, and against the release artifacts. Versions, dates and sizes are
from the release metadata; coverage claims are the projects' own words.

.. list-table::
   :header-rows: 1
   :widths: 14 12 26 30 18
   :stub-columns: 1

   * - Candidate
     - Release
     - Documented component sources
     - Ability to name ``pillow.libs/libbrotlidec-*.so.1.2.0``
     - Assessment
   * - Trivy
     - v0.77.0, 2026-12-01, 50.6 MB
     - Python: pip, Pipenv, Poetry, uv, pylock, plus egg, wheel and conda
       packaging. C/C++: Conan v1 and v2 lock files only. SBOM input: CycloneDX
       and SPDX, with the documented caveat that SBOMs produced by other tools
       may detect inaccurately.
     - No documented shared-library version fingerprinting; the wheel is read
       for its package metadata.
     - Backbone. Already used, digest-pinned, SARIF output, Alpine OS data.
   * - Syft + Grype
     - v1.57.2 (2026-11-16) and v0.122.1 (2026-11-18), about 30 MB each
     - Container images, filesystems and SBOMs; OS ecosystems including Alpine;
       language ecosystems including Python.
     - The Syft repository at HEAD contains no occurrence of the string
       ``brotli`` at all, and its shared-library binary relationship index has
       no such rule, so the decoder is never cataloged.
     - Deferred. A second cataloguer that cannot see the defect class, reading a
       database whose newest public build measured 2026-03-07, adds cost without
       answering this issue.
   * - cve-bin-tool
     - v3.4, 2024-09-17, no release assets
     - 460 binary checkers over NVD, Red Hat, OSV, GitLab and Curl feeds;
       console, JSON, CSV, HTML and PDF reports.
     - The repository has no brotli checker, so no feed can help.
     - Excluded. No checker for the component under test, no release for more
       than two years, and no SARIF output for the Code Scanning page the
       workflow already feeds.
   * - OSV-Scanner
     - v2.7.1, 2026-11-09, 55.5 MB
     - 11+ ecosystems and 19+ lock file types; the OSV API is also queried to
       identify vendored C/C++ dependencies.
     - Lock-file and SBOM driven, so a library no lock file names is out of
       scope.
     - Candidate for a different gap: the Python dependency-file coverage
       :ref:`development-code-quality` records as unsupported. Not a fix for the
       embedded-library gap.
   * - earlylight
     - v0.7.1, 2026-12-11, static binaries plus a GHCR image
     - One detector per emerging vulnerability, with ``fs``, ``image`` and
       ``host`` targets; the ``brotli`` detector covers CVE-2026-111497 for
       Brotli 1.0.3 through 1.2.0.
     - It is the only measured candidate that looks at the decoder itself rather
       than at a package list.
     - Recommended complement, gated on C4 and C6. Young project, detector set
       chosen by its own maintainers; its claims are corroborated above by
       Alpine secdb and the GitHub Advisory Database, not by MrMap.
   * - auditwheel
     - 6.8.2 is the specimen's SBOM generator
     - Reports and repairs wheel linkage; produces the SBOM that demonstrates
       the blind spot.
     - Not a scanner: it has no notion of a vulnerability.
     - Kept as a linkage diagnostic, not added as a gate.

Trivy's databases are distributed through ``ghcr.io/aquasecurity/trivy-db`` and
``trivy-java-db``; the GitHub releases of ``trivy-db`` were frozen in February
2023, so a database check must read the OCI registry, as the table below does
for Grype's public database listing.

The recommendation
==================

The smallest set that covers the class, preferring tools already in place:

1. **Keep Trivy as the single backbone** - it is already the workflow's scanner,
   digest-pinned, it emits SARIF for the alerts page, and its Alpine OS data is
   what the ``brotli-libs`` remediation depends on. Its Python analyzers stay
   the authority for installed distributions.
2. **Add one complementary detector, earlylight's ``brotli`` detector**, as an
   advisory job, **only if C4 reports the bundled decoder and C6 stays clean on
   the patched control**. If either fails, the complement is rejected and the
   gap stays open as a documented limitation rather than being papered over with
   a tool that cannot demonstrate it sees the component.
3. **Do not add Syft + Grype, cve-bin-tool or OSV-Scanner for this issue.** None
   of the three can name the component; the first two for the additional reason
   of a stale database and a stale release respectively. Re-evaluate Syft +
   Grype if it gains a shared-library fingerprint for this class. OSV-Scanner
   belongs to the separate lock-file question.
4. **Close the gap where it can actually be closed**: the patched control's
   mechanism - build from source and take the library from the distribution,
   which is what #1968 did - remains the fix. Detection is a tripwire over it,
   not a substitute.

Cost and security of the recommendation, stated rather than assumed:

- Trivy adds nothing: same image, same pinned digest, same cache directory the
  workflow already mounts.
- earlylight is a second artifact and a second supply chain. It would be pinned
  by image digest like ``TRIVY_IMAGE``, its ``checksums.txt`` is signed through
  Sigstore, its image is scanned by the same pipeline before use, and it runs
  read-only against a mounted path with no Docker socket - the same constraints
  the existing scans use. It is advisory: it cannot gate a release until its
  false positive rate on MrMap's own images is known.
- The per-scan cost is unknown until C1-C6 are timed. Adding an untimed second
  scanner to a workflow whose scan timeout is already 10 minutes per target is
  not acceptable on faith.

What is explicitly out of scope: no new server or service, no custom scanner or
orchestrator, no blanket ignore list, no production integration in this issue.
A maintainer decision is required before any of the recommendation above
changes a workflow.

Reproducing the runs on a host with a container runtime
=======================================================

Nothing here runs at build time of this page; these are the commands that
produce the ledger rows. Set ``WORK`` to a scratch directory and create the
layout the plan uses - specimen, probe download, image archives, reports:

.. code:: sh

   mkdir -p "$WORK/specimen" "$WORK/pip" "$WORK/image" "$WORK/reports"

Fetch the specimen and the probe, and check them against the digests recorded
above - a mismatch means the ledger's answer key no longer describes the
artifact:

.. code:: sh

   filename=pillow-13.0.0-cp313-cp313-manylinux_2_27_x86_64.manylinux_2_28_x86_64.whl
   url=$(curl -fsSL https://pypi.org/pypi/Pillow/13.0.0/json | python3 -c '
   import json, sys
   name = sys.argv[1]
   print(next(u["url"] for u in json.load(sys.stdin)["urls"] if u["filename"] == name))' "$filename")
   curl -fsSL -o "$WORK/$filename" "$url"
   sha256sum "$WORK/$filename"   # 5f56499c1a74d2b862beb0c33b8016f99d095858455df9d21583bbbc1c15b582
   python3 -m zipfile -e "$WORK/$filename" "$WORK/specimen"
   pip download --no-deps -d "$WORK/pip" pip==26.3.1   # the wheel the probe reads
   python3 -m zipfile -e "$WORK/pip/pip-26.3.1-py3-none-any.whl" "$WORK/pip"

Read the pre-registered answers out of the committed fixture instead of typing
them again, and let it refuse to emit a plan if the fixture drifted:

.. code:: sh

   python3 scripts/test_security_scan_benchmark.py --plan --work "$WORK"

The emitted commands either redirect each scan's JSON into ``"$WORK/reports"``
or, for a tool that writes its own output file, ask for that file under exactly
the filename ``--score`` later reads; the comment above each one names the
report file and the expected verdict. The commands below are those emitted
commands, annotated; the pins are the same ones the monitoring workflow uses,
so a verdict here transfers to the workflow:

.. code:: sh

   TRIVY_IMAGE=aquasec/trivy@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36
   export CONTROL_IMAGE=mrmap-control:1971
   export VULNERABLE_OS_IMAGE=mrmap-prefix:1971

   # C1: the bundled decoder, filesystem scan
   time docker run --rm -v "$WORK/specimen:/scan:ro" -v trivy-cache:/root/.cache \
     "$TRIVY_IMAGE" fs /scan --format json --exit-code 0 \
     > "$WORK/reports/C1-trivy-fs.json"

   # C9: the wheel's own SBOM, which names neither Brotli nor FreeType
   docker run --rm -v "$WORK/specimen:/scan:ro" -v trivy-cache:/root/.cache \
     "$TRIVY_IMAGE" sbom /scan/pillow-13.0.0.dist-info/sboms/auditwheel.cdx.json \
     --format json > "$WORK/reports/C9-trivy-sbom.json"

   # C10: vendored but not installed setuptools
   docker run --rm -v "$WORK/pip:/scan:ro" -v trivy-cache:/root/.cache \
     "$TRIVY_IMAGE" fs /scan --format json > "$WORK/reports/C10-trivy-pip.json"

   # C5: the patched control. A scanner container cannot see the host's image
   # store, so the control is handed to it as a read-only docker save archive.
   docker build -f docker/backend/alpine.Dockerfile -t "$CONTROL_IMAGE" docker/backend
   docker save "$CONTROL_IMAGE" -o "$WORK/image/control.tar"
   docker run --rm -v trivy-cache:/root/.cache -v "$WORK/image:/input:ro" \
     "$TRIVY_IMAGE" image --input /input/control.tar --format json --exit-code 0 \
     > "$WORK/reports/C5-trivy-image.json"

   # C7: the pre-fix Alpine build: python:3.15.3-alpine3.24 plus the
   # brotli-libs release the fix replaced
   docker build -t "$VULNERABLE_OS_IMAGE" - <<'EOF'
   FROM python:3.15.3-alpine3.24
   RUN apk add --no-cache brotli-libs=1.2.0-r0
   EOF
   docker save "$VULNERABLE_OS_IMAGE" -o "$WORK/image/prefix.tar"
   docker run --rm -v trivy-cache:/root/.cache -v "$WORK/image:/input:ro" \
     "$TRIVY_IMAGE" image --input /input/prefix.tar --format json \
     > "$WORK/reports/C7-trivy-os.json"

   # C4 and C6: the complementary detector
   docker run --rm -v "$WORK/specimen:/scan:ro" \
     ghcr.io/defectdojo/earlylight@sha256:PIN_FROM_RELEASE checksums.txt  # verify before first use
   docker run --rm -v "$WORK/specimen:/scan:ro" \
     ghcr.io/defectdojo/earlylight:v0.7.1 scan fs /scan \
     > "$WORK/reports/C4-earlylight-fs.json"
   docker run --rm ghcr.io/defectdojo/earlylight:v0.7.1 scan image "$CONTROL_IMAGE" \
     > "$WORK/reports/C6-earlylight-image.json"

The image rows give the scanner a ``docker save`` archive because that is how a
scanner container reaches a locally built image without the Docker socket; a
tool that supports it should get the same ``"$WORK/image"`` read-only mount.
C6's earlylight image scan runs where earlylight's own documentation says it
can reach the daemon - keep the control image available there - or against the
same archive if the tool accepts one. The host-tool rows (C2, C3, C8, C11)
write their output file into the current directory; save them into
``"$WORK/reports"`` under the names the plan prints.

Pin the earlylight image by digest after checking ``checksums.txt``; the tag is
written above only to name the version, and no result from a mutable tag counts.
Record Grype's printed database build date inside the C8 report as
``{"evidence": {"grype_db_build_date": "YYYY-MM-DD"}}``; a clean result from a
database older than the case allows is ``unknown``, not clean.

Grade the reports offline - this reads the JSON the commands wrote and never
calls a scanner:

.. code:: sh

   python3 scripts/test_security_scan_benchmark.py --score "$WORK/reports"

A row grades only when its report is non-empty JSON of the format the tool
emits and names what it analyzed - the scanned artifact for Trivy, the source
for grype, the scanned paths for osv-scanner. A malformed, empty, unsupported
or coverage-silent report is listed as a problem to reconcile and graded
``unknown``, never as a passing control: an absence of findings counts only
for a scan that provably looked. The graded evidence is also the *file* the
matrix names: a report reached only through its case-id prefix is read and
graded, but always listed as a problem to reconcile, so a renamed or swapped
file can never turn a run green.

Fill the ledger rows and the ``cases[]`` fields of the fixture from the graded
output. The guard script fails while a row claims a result the fixture says was
never executed.

Regression guard
================

``scripts/test_security_scan_benchmark.py`` is the reusable check the issue asks
for as V6, and ``scripts/check_repo_tooling.sh`` discovers it by glob like the
other suites in ``scripts/``. It runs offline in milliseconds and never
invokes a scanner or touches the network, which is why it is a guard and not a
second orchestrator. It holds:

- the fixture parses and every case keeps its answer key - classification,
  expected finding, tool pin, duration fields;
- no case claims a measurement while ``scanner_runs_executed`` is false;
- the specimen digest, the two Brotli file digests and the bundled-library count
  stay what was measured, because the answer key is only valid for that artifact;
- the embedded SBOM still names only two components and still omits Brotli,
  which is the premise of the recommendation;
- the Trivy pin cannot drift from ``TRIVY_IMAGE`` in
  ``.github/workflows/vulnerability-monitoring.yml``;
- no wheel, ``.so`` or other vulnerable artifact is committed under the evidence
  directory;
- this page stays in the development toctree and names every case ID of the
  fixture, so the ledger and the guard cannot drift apart;
- the scorer refuses reports that cannot have scanned - malformed JSON, an
  empty or unsupported document, or a report silent about what it analyzed is
  graded ``unknown``, never as a passing control - and matches a case's signals
  inside one finding record, so a document that merely mentions the CVE and the
  fixed version in unrelated places cannot score a detection;
- synthetic reports driven through the real ``--score`` handoff grade exactly as
  the answer key says, and corrupting or deleting one is reported as a problem
  to reconcile;
- the repeatable regression run below grades honest reports clean, names a
  silenced detection as the false negative it became, refuses a clean label
  when the run cannot be attributed to tool versions and a database timestamp,
  fails a run whose graded evidence is not the file the matrix names, and
  flags a reports directory whose recorded dates show it was reused from an
  earlier run.

The ``--plan`` and ``--score`` modes above read and validate the same fixture, so
the commands and the checks cannot disagree about what is expected.

The repeatable regression run
=============================

The guard proves the record is honest; #1975 asks for more, namely that the
measurement itself be repeatable rather than a one-off page. The same script
therefore has a fourth mode that consumes the reports the plan above wrote::

    python3 scripts/test_security_scan_benchmark.py --regression "$WORK/reports"

It grades those reports with the same ``classify`` rule that ``--score`` uses -
one authoritative grading path, not a second one that can drift from it - and
reports expected against observed per case plus the tally over ``true_positive``,
``false_positive``, ``false_negative`` and ``unknown``, the last being the
*unsupported* bucket: a case the harness cannot grade at all, which is never the
same thing as a clean result. It writes two artifacts into the reports directory:

``regression-report.json``
    the machine readable record of one run - every case with its expected and
    observed classification, the tally, the fixture's SHA-256 so a row can be
    tied to the answer key it was graded against, the run's wall-clock duration,
    the provenance block and the canary result;

``regression-summary.md``
    the same facts as a table for a workflow step to append to
    ``$GITHUB_STEP_SUMMARY``, so a scheduled run is readable without opening the
    artifact.

A run counts as clean only when three things hold at once: no case leaves a
problem to reconcile - every observation lands on the answer key's
classification on the very file the matrix names as its evidence -, the
provenance is complete, and the canary below fired. Anything else exits 1 and
lists the reasons, because the failure mode this benchmark exists to refuse is
a scan that says nothing and is recorded as having found nothing.

Provenance and fixture identity
-------------------------------

A clean row that cannot be dated or attributed is not evidence, so the run reads
a ``run-meta.json`` beside the reports and reports what it finds:

.. code-block:: json

    {
      "tool": "trivy",
      "tools": {"trivy": {"version": "v0.77.0"},
                "syft+grype": {"version": "syft v1.57.2, grype v0.122.1"},
                "osv-scanner": {"version": "v2.7.1"}},
      "database_timestamp": "2026-12-15T00:00:00+00:00"
    }

The keys of ``tools`` are the tool names of the matrix, one entry per tool that
scanned, and ``database_timestamp`` is the scan's vulnerability-database or
signature timestamp. The runner never fills a gap in: a missing sidecar, a
missing timestamp or a missing version for a tool that actually produced a
report makes the run incomplete and therefore not clean, with the gap printed as
``unknown`` rather than smoothed over. The dating is checked, not just quoted: a
recorded timestamp more than a week behind the run, or graded reports older than
their own sidecar, is printed as a ``WARN`` line and recorded in the report, so
a directory copied from an earlier scan re-grades with its staleness visible
instead of masquerading as today's scan. Together with the fixture digest and
the duration, that is what makes two runs of this page comparable - and what
makes an incomparable run admit it. ``--plan`` ends with these two steps, so the
printed commands lead to a gradeable run rather than to a directory of reports
nobody can attribute.

A broken detection is caught
----------------------------

A harness that only ever sees passing reports cannot tell whether it would
notice a failing one, so every regression run grades two deliberately broken
documents in memory before it reports anything:

* the vulnerable Alpine OS package report of C7 with its finding stripped, which
  must no longer read as the true positive the answer key expects;
* the patched control's report of C5 blanked to an empty object, which must no
  longer read as a true positive either.

Both use the real ``classify`` path, and both must be pulled out of their
expected label for the run to pass; if either still graded clean, the harness
has gone blind and the run fails. The same guarantee is exercised end to end
offline: driving the eleven report-bearing cases through the real
``--regression`` mode with the C7 finding removed exits 1, names C7 among the
mismatches and grades it ``false_negative`` against an expected
``true_positive`` - which is exactly what a silently stopped detector looks
like. A run that prints a clean result without firing its canary is rejected by
the suite that owns this page, so the demonstration cannot rot into a comment.

Blind spots and how they close
==============================

What this page measures is one defect class - the Brotli out-of-bounds write of
`CVE-2026-111497 <https://nvd.nist.gov/vuln/detail/CVE-2026-111497>`_ - on one
specimen: the built backend image with the vulnerable wheel, the wheel itself,
its lock file and a pinned Alpine prefix. It is not a claim of general CVE
coverage, and a clean regression run must not be read as one. The known blind
spots, and what closes each:

*   **The scan rows are still unmeasured.** Every case row is recorded
    ``not_run`` because the runner that wrote this page had no container runtime,
    and no measurement is claimed for it. Closing it is mechanical: run the
    printed plan on a host with one, write ``run-meta.json``, grade the
    directory with ``--regression``, and let the rows be filled from the report
    rather than from expectation. Until then the go/no-go below stays
    **outstanding**.
*   **The wiring is a workflow change.** The monitoring workflow already runs
    Trivy on a runner that has Docker, keeps the raw reports for 30 days and
    gates an empty result before publishing; the regression mode is the missing
    last step in front of that evidence. Workflow files are maintainer-owned, so
    this page specifies the step - plan, execute, write provenance, grade, post
    the summary, retain the JSON - and the guard pins the pin it depends on, but
    the commit is a maintainer's.
*   **The Trivy pin can go stale.** The guard fails if the page's pin diverges
    from ``TRIVY_IMAGE``, but it cannot notice that upstream yanked the digest
    or that a newer release changes a classification. Closing it: re-record the
    release table on this page and re-run the plan after every pin bump, so
    numbers from different runs are never compared as if they came from the same
    tool.
*   **One row is time dependent.** The C8 verdict holds only for the
    vulnerability-database revision it was written against; a database that has
    since added the advisory would grade the same report differently. The
    provenance timestamp is what makes that visible after the fact - a run whose
    database is far from the recorded one deserves a re-measurement, and an
    ungradeable row belongs in the unsupported bucket with a dated note, not as a
    pass.
*   **The complementary detector is unmeasured.** C4 and C6 have no verified
    image digest and no result, so the second-tool decision is open; earlylight
    is not part of the backbone, and nothing here should be read as endorsing it.
    It closes when the two rows exist and a maintainer decides on the gated job.
*   **The class boundary is the lock file.** Coverage of Python dependencies
    outside the lock file, of the OS packages beyond the pinned Alpine release,
    and of the other services in the Compose stack is out of scope here and
    belongs to a separate issue; a new class needs its own cases with their own
    answer keys, because an answer key copied from this class would grade a
    different question.

Status and outstanding checks
=============================

Executed on the recording runner: the offline measurements behind every claim
above (wheel digest and inventory, embedded SBOM contents, both 12.2.0 and
13.0.0 Brotli bundling, the pip vendoring probe, the Alpine secdb and APKINDEX
records, the published release digests, and each candidate's release metadata,
artifact size and documented coverage), plus this repository's own tooling suites
for this page and the docs build.

Not executed, and not claimed: C1 to C12, all durations, the database cache
behaviour, and any run against the published ``mrmap-backend`` digest itself.
That work needs a host with a container runtime, which the recording runner did
not have, and it is the precondition for the go/no-go decision below.

Open for the maintainers:

1. Approve or reject the complementary detector, once C4 and C6 have real rows.
2. Decide whether an advisory earlylight job may be added to the monitoring
   workflow, and with which timeout, given the existing 10-minute scan budget.
3. Confirm that the Python lock-file coverage gap stays a separate issue rather
   than being merged into this one.

Follow-up state (#1972)
------------------------

Issue #1972 built the advisory lane this page selects; it did not close the three
open items above. ``scripts/vuln_native_scan.py`` now pins the selected image,
verifies its release attestation, runs one bounded scan per image of the daily
monitoring matrix, and writes SARIF under its own tool and upload category so it
cannot move a Trivy alert; the scope, limits and cost of that lane are described
in the ``Native binary lane (Early Light)`` subsection of
:ref:`development-code-quality`. The wiring is a patch the script prints and a maintainer
applies, so item 2 above is still decided by a human, and applying it is what
makes the lane run on a schedule.

That does not fill any ledger row: items 1 and 3 stay open, and C1 to C12 remain
unmeasured until a host with a container runtime runs ``--plan`` and ``--score``.
What the scheduled lane does produce is the scanner's own report for the published
digests, retained per run, which is the first evidence a graded row can be filled
from without a one-off harness.
