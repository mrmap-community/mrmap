################################
# Derivative of the pinned upstream pgAdmin image
################################
# Why this exists at all: the #2225 Trivy scan of the pgAdmin image found its
# krb5-libs at 1.22.2-r1, whose open HIGH CVE class (CVE-2026-40355 and 16
# more) is fixed in the Alpine repository at 1.22.3-r0 / 1.22.4-r0, but no
# pgAdmin release has rebuilt the image against the fixed package yet - so
# Renovate bumping the pin cannot clear it. The same is true for the rest of
# the Alpine userland the daily monitoring reports against this base.
# Rebuilding only the reported apk packages takes those classes from open to
# gone at the root without forking pgAdmin, and unlike a blanket ignore it
# stays verifiable: the monitoring scan of this build (category
# develop-wrapper-pgadmin) proves the findings are gone.
#
# The FROM carries the pgAdmin pin the Compose service was derived from, so
# the derivative never ships an older pgAdmin than the branch history records.
# Renovate's dockerfile manager bumps only this line: the Compose wrapper tag
# names a local build no registry resolves, so moving the base is a one-PR
# two-file change together with the service's image tag and "Derivative of"
# comment (docs/source/development/code-quality.rst, "Derivative images of
# third-party bases"; scripts/test_pgadmin_wrapper.py locks the three
# together). A scanned @sha256 digest replaces the tag once the registry
# serves the one Trivy scanned.
FROM dpage/pgadmin4:9.20

# The fixed packages from the Alpine repository; --no-cache keeps the layer
# free of the apk index, matching what the first-party images do. The base
# defaults to USER 5050, which cannot write the apk database, so the patch runs
# as root. A derivative's USER overrides the base's and Docker commits the last
# one to the image config, so the base's non-root user does NOT carry over after
# this: without re-dropping privileges the derived image would run pgAdmin as
# root.
# The named set is exactly what the daily monitoring reports against this base:
# krb5-libs (#2285) and the Alpine userland of #2112 (shadow), #2230 (busybox),
# #2231 (busybox-binsh), #2232 (sqlite-libs) and #2233 (ssl_client). The three
# busybox packages are named together because busybox-binsh and ssl_client
# depend on busybox at its exact version - upgrading busybox alone would pin
# them, and their findings, to the vulnerable build, the same dependency that
# makes docker/flower/Dockerfile refresh its whole package set.
# vuln-expires: drop the USER/RUN pair below (and the service's build:, back to
# a plain upstream image:) once upstream ships a pgAdmin build where every one
# of these packages is fixed.
USER root
RUN apk upgrade --no-cache busybox busybox-binsh krb5-libs shadow sqlite-libs ssl_client

# Re-drop to the base's own unprivileged pgadmin4 user as the final
# instruction, so the committed image config runs the web UI as uid 5050
# exactly like the upstream dpage/pgadmin4 image instead of as root.
USER 5050
