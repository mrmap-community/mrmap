# Derivative image of the pinned upstream VictoriaMetrics, patching the
# busybox family of the base image's Alpine userland.
#
# Why not just upgrade the base tag:
#   The monitoring reported one open CVE on
#   victoriametrics/victoria-metrics:v1.158.0 for each of busybox (#2260),
#   busybox-binsh (#2261) and ssl_client (#2262) while Alpine ships the
#   fixes, and VictoriaMetrics republishes a release tag only with a new
#   release - there is none to move to today. #2355 consolidated the three
#   findings into this one wrapper change, following the grafana recipe of
#   #2347: busybox-binsh and ssl_client pin busybox at its exact version, so
#   a busybox-only line would leave them behind on the vulnerable build and
#   the whole family has to be named for apk to resolve it together. The
#   image runs on a full alpine base - the deployment's own readiness probe
#   is its busybox wget - so the repository is reachable at build time.
#
# Keeping the base pinned:
#   Renovate still updates `victoriametrics/victoria-metrics` here, and
#   `docker-compose.yml` keeps the same version in the derivative's tag - the
#   base and the derivative move together.
#
# The `vuln-expires` marker above the upgrade is what retires this file:
#   once upstream ships an image with the fixed packages, delete the
#   Dockerfile and the `build:` section in docker-compose.yml. See "Derivative
#   images of third-party bases" in docs/source/development/code-quality.rst.

FROM victoriametrics/victoria-metrics:v1.158.0

# No USER instruction, unlike the flower and grafana wrappers: the upstream
# release Dockerfile ships none, so the image runs as root (upstream treats
# runAsNonRoot as a deployment-time hardening, not an image property), and
# the wrapper changes nothing about that - dropping to an unprivileged user
# would reach past the patched CVEs and break the named data volume the
# deployment mounts.
# Base image identity:
#   docker compose run --rm --no-deps victoria-metrics cat /etc/alpine-release
# vuln-expires: drop once upstream ships the fixed image
RUN apk upgrade --no-cache busybox busybox-binsh ssl_client
