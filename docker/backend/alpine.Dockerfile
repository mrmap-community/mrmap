################################
# Base build Image
################################  
FROM python:3.15.3-alpine3.24 AS compile-image
ARG MRMAP_PRODUCTION
# See the runtime stage for why the refresh token has to be named in the RUN.
ARG MRMAP_ALPINE_REFRESH=""

RUN echo "alpine os refresh: ${MRMAP_ALPINE_REFRESH:-none}" && \
    apk upgrade --no-cache && \
    apk add --no-cache build-base gdal libressl-dev

ENV VIRTUAL_ENV=/opt/venv
RUN python3 -m venv $VIRTUAL_ENV
ENV PATH="$VIRTUAL_ENV/bin:$PATH"

# build python dependencies    
COPY ./.requirements /.requirements
RUN --mount=type=cache,target=/root/.cache/pip,sharing=locked \
    /usr/local/bin/python -m pip install --upgrade pip && \
    pip install -r ./.requirements/base.txt
RUN --mount=type=cache,target=/root/.cache/pip,sharing=locked \
    if [ "${MRMAP_PRODUCTION}" = "False" ] ; then pip install -r ./.requirements/dev.txt && pip install -r ./.requirements/docs.txt; fi

################################
# MrMap Image
################################    
FROM python:3.15.3-alpine3.24 AS runtime-image
ARG MRMAP_PRODUCTION
# The published image is the OS package set of the base image plus what is
# added below, so a CVE fixed in the community repository only reaches a
# deployment once the base image is refreshed AND the installed packages are
# upgraded to it. The token is named in the RUN so that passing it is what
# busts this layer's cache: a security rebuild passes a new value together with
# a fresh base image pull, an ordinary build keeps the cached layer.
ARG MRMAP_ALPINE_REFRESH=""
COPY --from=compile-image /opt/venv /opt/venv

# TODO: gettext are only needed for dev environment
RUN addgroup -g 1000 mrmapgroup \
    && adduser -D -u 1000 -G mrmapgroup mrmapuser \
    && echo "alpine os refresh: ${MRMAP_ALPINE_REFRESH:-none}" \
    && apk upgrade --no-cache \
    && apk add --no-cache font-dejavu libpq netcat-openbsd yaml gettext gdal geos libressl py3-psycopg postgresql-client\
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
