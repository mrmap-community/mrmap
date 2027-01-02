################################
# Base build Image
################################  
FROM python:3.15.3-alpine3.24 AS compile-image
ARG MRMAP_PRODUCTION

RUN apk upgrade --no-cache && \
    apk add --no-cache build-base gdal libressl-dev \
        freetype-dev lcms2-dev libavif-dev libjpeg-turbo-dev libwebp-dev \
        libxcb-dev openjpeg-dev tiff-dev zlib-dev

ENV VIRTUAL_ENV=/opt/venv
RUN python3 -m venv $VIRTUAL_ENV
ENV PATH="$VIRTUAL_ENV/bin:$PATH"

# Return to official Pillow wheels once their embedded Brotli is verified fixed.
# The requirements install bypasses pip's cache, including locally built wheels.
COPY ./.requirements /.requirements
RUN --mount=type=cache,target=/root/.cache/pip,sharing=locked \
    /usr/local/bin/python -m pip install --upgrade pip && \
    pip install --no-cache-dir --no-binary=Pillow -r ./.requirements/base.txt
RUN --mount=type=cache,target=/root/.cache/pip,sharing=locked \
    if [ "${MRMAP_PRODUCTION}" = "False" ] ; then pip install -r ./.requirements/dev.txt && pip install -r ./.requirements/docs.txt; fi

################################
# MrMap Image
################################    
FROM python:3.15.3-alpine3.24 AS runtime-image
ARG MRMAP_PRODUCTION
COPY --from=compile-image /opt/venv /opt/venv

# The bare upgrade below makes current package versions a matter of the build
# day; the floors in the apk add make Alpine's fixed versions a property of the
# image. #2349: the published digest shipped the base image's busybox at
# 1.37.0-r31 — CVE-2026-124747 and CVE-2026-38755 are fixed in 1.37.0-r35, and
# busybox-binsh and ssl_client pin busybox at its exact version, so all three
# are floored together — and a sqlite-libs below the FTS5 fix 3.54.1-r0
# (CVE-2026-119374). Same rule as the brotli-libs floor of #1971.
# vuln-expires: drop the four floors once the python:3.15.3-alpine3.24 base
# ships busybox >= 1.37.0-r35 and sqlite-libs >= 3.54.1-r0 on its own.
# TODO: gettext are only needed for dev environment
RUN addgroup -g 1000 mrmapgroup \
    && adduser -D -u 1000 -G mrmapgroup mrmapuser \
    && apk upgrade --no-cache \
    && apk add --no-cache font-dejavu libpq netcat-openbsd yaml gettext gdal geos libressl py3-psycopg postgresql-client \
        'brotli-libs>=1.2.1' freetype lcms2 libavif libjpeg-turbo libwebp libwebpdemux libwebpmux \
        libxcb openjpeg tiff zlib \
        'busybox>=1.37.0-r35' 'busybox-binsh>=1.37.0-r35' 'ssl_client>=1.37.0-r35' 'sqlite-libs>=3.54.1-r0' \
    && rm -rf /var/cache/apk/* \
    && mkdir -p /var/mrmap/backend/media \
    && mkdir -p /var/log/mrmap/backend \
    && mkdir -p /var/log/mrmap/celery-worker-default \
    && mkdir -p /var/log/mrmap/celery-worker-db-routines \
    && mkdir -p /var/log/mrmap/celery-worker-download \
    && mkdir -p /var/mrmap/import \
    && mkdir -p /var/www/mrmap/backend \ 
    && mkdir -p /var/run/celery \
    && chown -R mrmapuser:mrmapgroup \
    /opt/venv \
    /var/mrmap \
    /var/log/mrmap \
    /var/www/mrmap \
    /var/run/celery

USER mrmapuser

# set work directory
WORKDIR /opt/mrmap

# set environment variables
ENV PYTHONDONTWRITEBYTECODE 1
ENV PYTHONUNBUFFERED 1
ENV PATH="/opt/venv/bin:$PATH"

# The application itself. Until #1799 the code reached the container only
# through the ./backend bind mount of docker-compose.yml, so this image was a
# venv plus OS packages and no MrMap — harmless while nothing shipped an image,
# fatal once a release is published BY DIGEST, because the bytes a digest names
# are then all a deployment ever gets (the ENTRYPOINT below already names a path
# that only the mount provided). It is last so that a source-only change
# invalidates only this layer of the build cache. The dev flow is unaffected:
# its bind mount still lands on top of this, and dev_image_id.py deliberately
# keeps source out of the dev fingerprint, which stays correct for exactly that
# reason.
COPY --chown=mrmapuser:mrmapgroup . /opt/mrmap

ENTRYPOINT [ "/opt/mrmap/.bash_scripts/entrypoint.sh" ]

CMD ["./.bash_scripts/startup.sh" ]

EXPOSE 8001/tcp
