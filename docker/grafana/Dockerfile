# Derivative image of the pinned upstream Grafana, patching the busybox
# package of the base image's Alpine userland.
#
# Why not just upgrade the base tag:
#   Trivy reported busybox 1.37.0-r31 of grafana/grafana:13.4.0 as vulnerable
#   (CVE-2026-12447, CVE-2026-29310, CVE-2026-33412; all high) while Alpine
#   ships the fixes in r35 - and Grafana republishes a release tag only when
#   it moves the base itself, so no tag upgrade reaches the fixed versions
#   today. The image this deployment runs is the -slim variant of the same
#   release: the same Alpine userland and the same busybox.
#
# Keeping the base pinned:
#   Renovate still updates `grafana/grafana` here, and `docker-compose.yml`
#   keeps the same version in the derivative's tag - the base and the
#   derivative move together.
#
# The marker below is what retires this file: once upstream ships a base
# image with the fixed packages, delete the Dockerfile and the `build:`
# section in docker-compose.yml. See "Derivative images of third-party bases"
# in docs/source/development/code-quality.rst.

# vuln-expires: drop once upstream ships the fixed image
FROM grafana/grafana:13.4.0-slim AS runtime-image

# The base image drops to the non-root "grafana" user, so the package
# manager needs its own root section; the runtime user is restored to the
# 472:472 the base image ships. The upgrade must run before any instruction
# that depends on the service user, which is why nothing else lives here.
USER root
# `--no-cache` refetches the repository indexes, so the upgrade resolves to
# the versions Alpine ships today and not to the ones the base image cached
# (#1958). Base image identity:
#   docker compose run --rm --no-deps grafana cat /etc/alpine-release
RUN apk upgrade --no-cache busybox
USER 472:472
