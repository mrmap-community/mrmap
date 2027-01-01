# Derivative image of the upstream PostGIS line, built by the ``postgis``
# service of docker-compose.yml (which declares this context together with its
# ``mrmap-postgis`` image name). It exists because upstream publishes no
# release of gosu that is built against a Go version fixing CVE-2025-68121:
# the published gosu 1.19 and 1.20 binaries both embed the Go 1.24.6 toolchain
# (recorded in scripts/third_party_image_triage_baseline.json), and the
# maintainer of gosu has said the reported findings of that toolchain - the
# crypto/tls class of https://osv.dev/GO-2026-4337, open as
# https://github.com/tianon/gosu/issues/176 - are not reachable in a program
# that only drops privileges and execve's a command, so no release is scheduled
# to move off it. gosu publishes no Go module version for its release tags, so
# a release name is not even resolvable by ``go install``; building the source
# of the pinned release commit with the Go image of the build stage below is
# the only path that does not fork or patch gosu.
# The patches below cover the other class the monitoring distinguishes: apk
# packages whose fixed build already sits in the alpine repository while
# the upstream image still ships the vulnerable one (#2037: krb5-libs;
# #2353: the nine busybox/openssl/libxml2-class packages patched below).
#
# The scan target of this derivative is the monitoring's
# ``develop-wrapper-postgis`` category; the upstream pull scan is replaced by
# that build, see the monitoring workflow's scan matrix. Renovate updates the
# published tags of the two ``FROM`` lines below through its ``dockerfile``
# manager; the digest belongs to the tag it pins and moves with it, re-read
# from the registry. It does not update the Compose service's ``image:``: that
# tag names the locally built artifact and no registry knows it, so
# scripts/test_third_party_image_triage.py is what keeps that tag equal to the
# base image tag below and equal to the fixture's record of it.

# Builder for gosu: the only content this image adds. Both inputs are pinned to
# an immutable identity - the Go image by digest, because a tag is mutable, and
# the gosu source by the commit behind release tag 1.20, because a tag can be
# moved and a commit cannot. The module is fetched through the module proxy and
# verified against sum.golang.org, and GOTOOLCHAIN=local stops the go command
# from downloading a fourth, unpinned toolchain. The tag, digest, commit and
# pseudo-version are recorded in scripts/third_party_image_triage_baseline.json
# and scripts/test_third_party_image_triage.py checks them against this file,
# including that the builder's Go release is at least the one that fixes
# CVE-2025-68121.
FROM docker.io/library/golang:1.27-alpine@sha256:8a75a689dd0c842764e6df05ff6d8a06fd2c2824f3668352f747bef28e6b39fa AS gosu-builder
ARG GOSU_VERSION=1.20
ARG GOSU_COMMIT=29b939aa5bd4dc588af765b8248f6e39150d2565
# The module pseudo-version the proxy derives for that commit and the Go
# release that fixes CVE-2025-68121; the assertion below makes the
# version-to-commit binding that the mutable release tag does not carry.
ARG GOSU_MODULE_PATH=github.com/tianon/gosu
ARG GOSU_PSEUDO_VERSION=v0.0.0-20261025094355-29b939aa5bd4
ARG GO_FIXED_IN=1.24.13
ENV GOTOOLCHAIN=local \
    GOSUMDB=sum.golang.org
RUN set -eux; \
    go version; \
    gover="$(go env GOVERSION | sed 's/^go//; s/rc.*//')"; \
    awk -v need="${GO_FIXED_IN}" -v have="${gover}" 'BEGIN { \
        split(need, n, "."); split(have, h, "."); \
        for (i = 1; i <= 3; i++) { \
            if ((h[i] + 0) < (n[i] + 0)) exit 1; \
            if ((h[i] + 0) > (n[i] + 0)) exit 0; \
        } \
        exit 0; \
    }' || { echo "the Go builder ${gover} is older than ${GO_FIXED_IN}, which fixes CVE-2025-68121" >&2; exit 1; }; \
    env CGO_ENABLED=0 GOOS=linux go install -trimpath \
        "github.com/tianon/gosu@${GOSU_COMMIT}"; \
    install -Dm0755 "$(go env GOPATH)/bin/gosu" /out/usr/local/bin/gosu; \
    buildinfo="$(go version -m /out/usr/local/bin/gosu)"; \
    case "${buildinfo}" in *"${GOSU_MODULE_PATH}"*) ;; \
        *) echo "gosu binary does not carry the module ${GOSU_MODULE_PATH}" >&2; exit 1;; esac; \
    case "${buildinfo}" in *"${GOSU_PSEUDO_VERSION}"*) ;; \
        *) echo "gosu binary is not built from ${GOSU_PSEUDO_VERSION}" >&2; exit 1;; esac

# The base tag is the pin develop builds this derivative FROM. It is kept on the
# same PostgreSQL major version as the released cluster and the volume of the
# Compose service, because a PostgreSQL major upgrade cannot be run in place on
# the existing volume: adopting a newer major is an operator decision taken
# together with a fresh major-version volume and the backup and restore steps of
# the operator runbook, not a base image bump in this file.
FROM docker.io/postgis/postgis:18-3.6-alpine@sha256:c53a483fc274072dfa02cd491efa79f3c8ae0a10774a0ece6c9c53b6a632cdef
COPY --from=gosu-builder /out/usr/local/bin/gosu /usr/local/bin/gosu
# vuln-expires: drop this COPY (and the stage above) once upstream ships a
# gosu release built with a Go toolchain that fixes CVE-2025-68121.

# The base ships krb5-libs 1.22.2-r1, which carries the 17 HIGH findings of
# issue #2037; the alpine repository has fixed them in 1.22.3-r0 (and
# 1.22.4-r0 for CVE-2026-137717) ahead of the next upstream image. The
# package cannot simply be dropped - libpq links it for GSSAPI - so the
# derivative takes the fixed build from the same repository the base was
# built from. --no-cache fetches a current index instead of reusing the
# base's stale one, and upgrades only the named package and its deps.
# vuln-expires: drop once upstream ships an image with krb5-libs >= 1.22.4-r0,
# then let Renovate bump the base.
RUN apk upgrade --no-cache krb5-libs

# The consolidated class-C patch of issue #2353 (merging #2039 libexpat,
# #2041 libxml2, #2042 libxslt, #2043 sqlite-libs, #2255 busybox,
# #2256 busybox-binsh, #2257 libcrypto3, #2258 libssl3, #2259 ssl_client):
# the monitoring reported 31 CVEs on these base packages while the alpine
# repository already carries the fixed builds, the same situation as
# krb5-libs above. They move in ONE apk transaction on purpose -
# busybox-binsh and ssl_client depend on busybox at its exact version (see
# docker/flower/Dockerfile), so a subset upgrade would leave a version-pinned
# dependency tree behind, and libcrypto3/libssl3 must not diverge either.
# --no-cache fetches a current index instead of reusing the base's stale one.
# vuln-expires: drop once upstream ships an image with the fixed packages,
# then let Renovate bump the base.
RUN apk upgrade --no-cache busybox busybox-binsh libcrypto3 libexpat libssl3 libxml2 libxslt sqlite-libs ssl_client
