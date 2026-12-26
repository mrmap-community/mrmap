################################
# Derivative of the pinned upstream pgAdmin image
################################
# Why this exists at all: the base ships krb5-libs 1.22.2-r1, whose open HIGH
# CVE class (CVE-2026-40355 and 16 more, #2225) is fixed in the Alpine
# repository at 1.22.3-r0 / 1.22.4-r0, but no pgAdmin release has rebuilt the
# image against the fixed package yet - so Renovate bumping the pin cannot
# clear it. Rebuilding only that one apk package takes the class from open to
# gone at the root without forking pgAdmin, and unlike a blanket ignore it
# stays verifiable: the monitoring scan of this build (category
# develop-wrapper-pgadmin) proves the findings are gone.
#
# Keep the base in lockstep with the Compose pin; Renovate updates both.
FROM dpage/pgadmin4:9.20

# The fixed krb5-libs from the Alpine repository; --no-cache keeps the layer
# free of the apk index, matching what the first-party images do. The base
# defaults to USER 5050, which cannot write the apk database, so this step
# runs as root and the image stays non-root: the base's own USER carries over
# for every instruction after this one.
# vuln-expires: drop this RUN (and the service's build:, back to a plain
# upstream image:) once upstream ships a pgAdmin build carrying the fixed
# krb5-libs.
USER root
RUN apk upgrade --no-cache krb5-libs
