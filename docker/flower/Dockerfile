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
# The monitoring scan of the w1 build kept reporting three further findings
# of that same Alpine set: busybox-binsh (#2252), sqlite-libs (#2253) and
# ssl_client (#2254). busybox-binsh and ssl_client depend on busybox at its
# exact version, so a blanket upgrade that resolves the family inconsistently
# leaves the children behind at the pinned revision, and sqlite-libs is only
# reached by a repository revision the blanket pass did not force. Naming the
# packages makes apk resolve the whole family and sqlite-libs to the newest
# revision the repositories ship, together and in one layer; the blanket
# upgrade after them keeps the rest of the set at parity with what an upstream
# auto-build of the tag would ship today, so it never carries an older library
# than the tag did.
#
# Keep the Compose wrapper tag (mrmap-flower:<version>-w<N>) in step with this
# base; Renovate's dockerfile manager bumps the FROM line.
FROM mher/flower:2.2

# The base ends as the unprivileged flower user; apk needs root.
USER root
# vuln-expires: drop once upstream auto-builds an image whose busybox family
# (busybox, busybox-binsh, ssl_client) and sqlite-libs all carry the fixed
# repository revisions, then let Renovate bump the base.
RUN apk upgrade --no-cache busybox busybox-binsh ssl_client sqlite-libs \
    && apk upgrade --no-cache
USER flower
