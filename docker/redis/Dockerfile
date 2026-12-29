################################
# Derivative of the pinned upstream Redis image
################################
# Why this exists at all: the daily Trivy scan reports nine open findings for
# the pinned base - three in busybox (#2248), three in busybox-binsh (#2249)
# and three in ssl_client (#2250). The three are one Alpine package set:
# busybox-binsh and ssl_client are built from the busybox source and depend on
# busybox at its exact version, so they only move together. Redis republishes a
# release tag only when it moves its base itself, so no tag bump reaches the
# fixed builds today and Renovate cannot close the class by moving the pin.
# Upgrading the set here clears the findings without waiting for an idle
# release cycle, and unlike a blanket ignore it stays verifiable: the
# monitoring scan of this build (category develop-wrapper-redis) proves they
# are gone.
#
# The FROM carries the pin the Compose service was derived from, so the
# derivative never ships an older Redis than the branch history records.
# Renovate's dockerfile manager bumps only this line: the Compose wrapper tag
# names a local build no registry resolves, so moving the base is a one-PR
# two-file change together with the service's image tag and "Derivative of"
# comment (docs/source/development/code-quality.rst, "Derivative images of
# third-party bases"; scripts/test_redis_derivative.py locks the three
# together). A scanned @sha256 digest replaces the tag once the registry serves
# the one Trivy scanned.
FROM library/redis:8.12.2-alpine

# The whole set, not busybox alone: its two dependants are pinned to its exact
# version, so a single-package upgrade leaves a mismatched tree behind (the
# lesson the flower derivative #2251 recorded). --no-cache refetches the
# repository indexes, so the upgrade resolves to the versions Alpine ships
# today and not to the ones the base image cached (#1958).
#
# There is deliberately no USER pair around this RUN, unlike the grafana and
# pgadmin derivatives: the official image declares no user at all and steps
# down to uid 999 with gosu in its entrypoint, so the build already runs as
# root. Docker commits the last USER to the image config, so declaring one here
# would freeze a runtime identity the upstream image does not have - and the
# entrypoint's step-down only fires when the container starts as uid 0.
# vuln-expires: drop this file, and the service's build:, back to a plain
# upstream image:, once upstream ships a redis alpine build whose busybox set
# carries the fixes.
RUN apk upgrade --no-cache busybox busybox-binsh ssl_client
