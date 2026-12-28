# Derivative image of the pinned upstream Grafana, patching the busybox and
# OpenSSL packages of the base image's Alpine userland.
#
# Why not just upgrade the base tag:
#   Trivy reported busybox 1.37.0-r31 of grafana/grafana:13.4.0 as vulnerable
#   (CVE-2026-12447, CVE-2026-29310, CVE-2026-33412; all high) while Alpine
#   ships the fixes in r35 - and Grafana republishes a release tag only when
#   it moves the base itself, so no tag upgrade reaches the fixed versions
#   today. The image this deployment runs is the -slim variant of the same
#   release: the same Alpine userland and the same busybox. The follow-up
#   findings (#2241 busybox-binsh, #2242 libcrypto3, #2243 libssl3, #2244
#   ssl_client) are in the same userland, so they are patched in this one
#   wrapper instead of one derivative per issue.
#
# Why these five packages together:
#   busybox-binsh and ssl_client depend on busybox at its exact version, and
#   ssl_client links against libcrypto3 and libssl3 - upgrading busybox alone
#   leaves the version-pinned dependants, and the crypto libraries are what
#   the remaining findings sit in. One upgrade resolves the set consistently
#   against the current repository indexes, mirroring what the flower
#   derivative does (docker/flower/Dockerfile).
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
# The explicit package list is the consolidated patch of #2240 (#2241, #2242,
# #2243, #2244); scripts/test_grafana_wrapper.py pins it so a future edit
# cannot silently drop one of the patched packages.
RUN apk upgrade --no-cache busybox busybox-binsh libcrypto3 libssl3 ssl_client
USER 472:472
