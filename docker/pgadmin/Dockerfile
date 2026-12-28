################################
# Derivative of the pinned upstream pgAdmin image
################################
# Why this exists at all: the #2225 Trivy scan of the pgAdmin image found its
# krb5-libs at 1.22.2-r1, whose open HIGH CVE class (CVE-2026-40355 and 16
# more) is fixed in the Alpine repository at 1.22.3-r0 / 1.22.4-r0, but no
# pgAdmin release has rebuilt the image against the fixed package yet - so
# Renovate bumping the pin cannot clear it. Rebuilding the affected apk
# packages takes those classes from open to gone at the root without forking
# pgAdmin, and unlike a blanket ignore it stays verifiable: the monitoring
# scan of this build (category develop-wrapper-pgadmin) proves the findings
# are gone.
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

# Every patch below comes from the Alpine repository; --no-cache keeps the
# layers free of the apk index, matching what the first-party images do. The
# base defaults to USER 5050, which cannot write the apk database, so the
# patches run as root. A derivative's USER overrides the base's and Docker
# commits the last one to the image config, so the base's non-root user does
# NOT carry over after this: without re-dropping privileges the derived image
# would run pgAdmin as root.
# vuln-expires: drop the USER/RUN pairs below (and the service's build:, back to
# a plain upstream image:) once upstream ships a pgAdmin build whose Alpine
# userland carries every fixed package patched here.
USER root

# #2225: the base's krb5-libs 1.22.2-r1 with its open HIGH CVE class.
RUN apk upgrade --no-cache krb5-libs

# #2351 consolidates the six per-package ledger issues of the same class - the
# Alpine repository has the fixed builds while pgAdmin 9.20 still ships the
# vulnerable ones: busybox (#2223) and busybox-binsh (#2224), libcrypto3
# (#2226) and libssl3 (#2227), sqlite-libs (#2228) and ssl_client (#2229),
# 17 CVEs between them.
# The six go into ONE apk transaction deliberately: busybox-binsh and
# ssl_client pin busybox at its exact version and libssl3 pins libcrypto3, so
# upgrading one of a pair alone leaves the other holding the old version back -
# the same reason docker/flower/Dockerfile upgrades the whole installed set.
# vuln-expires: drop this RUN once upstream ships a pgAdmin build whose Alpine
# userland carries the fixed busybox, openssl and sqlite packages.
RUN apk upgrade --no-cache busybox busybox-binsh libcrypto3 libssl3 sqlite-libs ssl_client

# Re-drop to the base's own unprivileged pgadmin4 user as the final instruction,
# so the committed image config runs the web UI as uid 5050 exactly like the
# upstream dpage/pgadmin4 image instead of as root.
USER 5050
