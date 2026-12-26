################################
# Derivative of the pinned upstream Flower image
################################
# Why this exists at all: mher/flower:2.2 is auto-built from a python:alpine
# base, and its layers carry Alpine 3.25 busybox 1.38.0-r9, which is affected
# by CVE-2026-124747 (GHSA alert 641, fixed in 1.38.0-r12). The image is built
# from upstream master with a plain `apk upgrade` at build time, so the only
# way the vendor ships the fix is a fresh auto-build some maintainer triggers;
# 2.2 is the newest tag and there is no patched release to move to. Upgrading
# the installed set here clears the finding without waiting, and unlike a
# blanket ignore it stays verifiable: the monitoring scan of this build
# (category develop-wrapper-flower) proves the finding is gone.
#
# The whole set is upgraded, not only busybox: busybox-binsh and ssl_client
# depend on busybox at its exact version, so a single-package upgrade leaves a
# version-pinned dependency tree behind. This mirrors what the upstream build
# itself does, so it never carries an older library than the tag did.
#
# Keep the Compose wrapper tag (mrmap-flower:<version>-w1) in step with this
# base; Renovate's dockerfile manager bumps the FROM line.
FROM mher/flower:2.2

# The base ends as the unprivileged flower user; apk needs root.
USER root
# vuln-expires: drop once upstream auto-builds an image whose busybox is
# >= 1.38.0-r12, then let Renovate bump the base.
RUN apk upgrade --no-cache
USER flower
