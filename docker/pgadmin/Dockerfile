# Derivative image: this Dockerfile is the single source of truth of MrMap
# for the image `mrmap-pgadmin:9.20-w2`, which docker-compose.yml builds and
# runs.  It is NOT the upstream image and NOT a copy of it.
#
# Upstream image: dpage/pgadmin4:9.20  <registry>/<org>/<name>:<version>
# Its source is the upstream project pgAdmin (make target `container`).
# Derivative images of third-party bases are the documented way to carry
# fixes upstream does not ship: docs/source/development/code-quality.rst,
# section "Derivative images of third-party bases".
#
# What is patched: krb5-libs, whose 1.22.2-r1 in this tag carries the open
# HIGH CVE class the daily monitoring reports (#2225, #2285), plus the base
# image's Alpine userland - busybox, busybox-binsh, libcrypto3, libssl3,
# shadow, sqlite-libs and ssl_client - which the monitoring reports too.
# Together they carry the 17 CVEs of #2351 (consolidating #2223, #2224,
# #2226, #2227, #2228 and #2229) and the earlier reports #2112, #2230,
# #2231, #2232 and #2233.  None of them ships fixed in ANY upstream
# pgAdmin release, so no tag bump can remove this.
#
# Removing this file: do NOT just delete it - that silently falls back to the
# vulnerable upstream image.  Delete it only together with its compose
# service and its test, and open a follow-up issue so the service runs on a
# maintained image again.  The marker below lets a review find those.

FROM dpage/pgadmin4:9.20

# Upgrade to the latest release of each patched package, the one of the base
# image's own Alpine version (9.20 is built on 3.22).  Not --update, which
# would pull the whole repository into the latest 3.23 and so upgrade all
# 252 packages: a derivative must change only what it has a reason to change.
# The fixed build already sits in the Alpine repository, so no --update is
# needed to reach it.  All of them in ONE transaction: they depend on each
# other (ssl_client needs libssl3, busybox-binsh needs busybox), so apk
# resolves and installs them in a single layer.
# The upgrade runs as root: apk needs to write to the database and to replace
# files owned by root, and the base image ends with USER 5050, the unprivileged
# pgAdmin4 user; without this switch the RUN would fail with "ERROR: unable to
# open database file".  USER 5050 at the end restores the base image's
# configuration, and it must stay the LAST instruction.
# vuln-expires: none - the Alpine fix has not been published for any patched
# package.  Drop the USER/RUN pair below (and the service's build:, back to a
# plain upstream image:) once upstream ships a pgAdmin build where every one
# of these packages is fixed.
# See the section "When a patch becomes unnecessary" in docs/source/development/code-quality.rst.
USER root
RUN apk upgrade --no-cache krb5-libs busybox busybox-binsh libcrypto3 libssl3 shadow sqlite-libs ssl_client
USER 5050
