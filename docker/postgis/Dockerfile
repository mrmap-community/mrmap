################################
# Derivative of the pinned upstream PostGIS image
################################
# Why this exists at all: upstream ships /usr/local/bin/gosu as a copied-in
# Go binary (not an apk package), built with a Go toolchain whose embedded
# standard library carries open crypto/tls findings - CVE-2025-68121 alone is
# CVSS 10.0, and the same binary accounts for the bulk of the HIGH and MEDIUM
# stdlib findings the daily monitoring reports against this image. gosu only
# execve's a command after dropping privileges and never speaks TLS, so none
# of those findings is reachable in it; the upstream maintainer has said so
# explicitly and the newest release is still built on the affected toolchain,
# so no vendor update is scheduled to fix this class. Replacing the single
# binary with one built on a fixed toolchain clears the whole class at the
# root without forking PostGIS, and unlike a blanket ignore it stays
# verifiable: the monitoring scan of this build (category develop-wrapper-
# postgis) proves the findings are gone.
# The patches below cover the other class the monitoring distinguishes: apk
# packages whose fixed build already sits in the alpine repository while the
# upstream image still ships the vulnerable one (#2037: krb5-libs; #2353: the
# nine busybox/openssl/libxml2-class packages patched at the very bottom).
#
# Keep the base in lockstep with the Compose pin; Renovate updates both.
FROM golang:1.27-alpine AS gosu-builder
RUN CGO_ENABLED=0 go install -trimpath -ldflags="-s -w" github.com/tianon/gosu@1.20

FROM postgis/postgis:19-3.7-alpine

# Same upstream release, current toolchain. tianon/gosu#182 tracks upstream's
# own toolchain bump.
# vuln-expires: drop this COPY (and the stage above) once upstream ships a
# gosu built with Go >= 1.24.13 / 1.25.7, then let Renovate bump the base.
COPY --from=gosu-builder /go/bin/gosu /usr/local/bin/gosu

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
