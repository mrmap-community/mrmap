################################
# Derivative of the pinned upstream HAProxy image
################################
# Why this exists at all: the daily Trivy monitoring reports one open CVE
# against each member of the busybox package set this image ships from its
# Alpine base - `busybox`, `busybox-binsh` and `ssl_client` (#2245, #2246,
# #2247). Alpine fixes that series in later -r builds of the same 1.38.0
# version (its 3.25 repository resolves all three to 1.38.0-r13 today), but
# haproxy:3.5-alpine is rebuilt only when HAProxy itself releases, so the
# layers keep shipping the vulnerable builds and no Renovate bump of the pin
# reaches the fix. Rebuilding the packages from the same Alpine repository the
# base was built from clears the class at the root without forking HAProxy,
# and unlike a blanket ignore it stays verifiable: the monitoring scan of this
# build (category develop-wrapper-docker-api) proves the findings are gone.
#
# All three are patched in one instruction, in this one derivative: they are
# one source package's three installables and `busybox-binsh` and `ssl_client`
# depend on `busybox` at its exact version, so upgrading any single one of
# them leaves a version-pinned dependency tree behind - the same trap the
# flower derivative (#2251) records, and the reason the three single-package
# issues are consolidated here.
#
# The FROM carries the HAProxy pin the Compose service was derived from, so the
# derivative never ships an older HAProxy than the branch history records.
# Renovate's dockerfile manager bumps only this line: the Compose wrapper tag
# names a local build no registry resolves, so moving the base is a one-PR
# two-file change together with the service's image tag and its "Derivative of"
# comment (docs/source/development/code-quality.rst, "Derivative images of
# third-party bases").
FROM haproxy:3.5-alpine AS runtime-image

# The base ends as the unprivileged `haproxy` user (uid 99), which cannot write
# the apk database, so the patch runs in its own root section. A derivative's
# USER overrides the base's and Docker commits the last one to the image
# config, so the unprivileged user does NOT carry over on its own: without the
# re-drop below, a deployment that runs this image without the Compose
# `user: "0:0"` override would start HAProxy as root instead of as uid 99 like
# the upstream image does.
# Base package identity, when a patch has to be proven:
#   docker compose run --rm --no-deps --entrypoint apk docker-api info -e busybox
# vuln-expires: drop the three instructions below - and the service's build:,
# back to a plain upstream image: - once upstream ships an HAProxy image whose
# busybox set carries the fixes.
USER root
RUN apk upgrade --no-cache busybox busybox-binsh ssl_client
USER haproxy
