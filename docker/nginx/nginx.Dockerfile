##############################################################
# Base build Image for Frontend
##############################################################
FROM node:26-alpine3.24 AS frontend-compile-image

# The three args below are the *optional* override for a deployment whose api
# is on another origin than the page. The shipped stack passes none of them
# (#1873): the bundle asks the origin the browser opened it under, which is the
# origin the nginx of this image proxies /api, /ws and /mrmap-proxy from, so
# EXTERNAL_BASE_URL / EXTERNAL_PORT / EXTERNAL_SCHEME decide only which name the
# edge answers - never which name the bundle calls. An address baked in here is
# what made the app unreachable under every other hostname: CSP connect-src
# 'self' of docker/nginx/mrmap.conf is evaluated against the URL in the
# browser's address bar, so the absolute schema URL of a page opened as
# localhost on a stack baked for 127.0.0.1 died before it left the browser.
# Nothing reads them except vite, which takes them from this RUN's environment;
# naming them in the echo is what keeps them in the cache key of the build
# instruction below (#1027), so an operator who does pass one still gets the
# bundle built against it. frontend/.env.development is the other caller, for
# the vite dev server of `npm run dev`.
ARG VITE_API_BASE_URL
ARG VITE_API_PORT
ARG VITE_API_SCHEMA
# The exact revision of this bundle, stamped by the builder from .env; empty
# keeps the build a "dev revision" in the About display (#1579).
ARG MRMAP_BUILD_REVISION=""

WORKDIR /app

COPY ./frontend/ .

# The canonical application version (#1579): vite.config.mjs reads it at
# ../VERSION, i.e. exactly this /VERSION for this /app. The COPY is also the
# cache key: a version bump rebuilds the bundle, the same mechanism #1027
# learned for the API address args below.
COPY ./VERSION /VERSION

# The VITE_API_* args are optional (#1873): with none passed - what
# docker-compose.yml and .github/workflows/release-images.yml do - the bundle
# takes its api from the origin of the page. Echoing them in the command is not
# decoration: a build ARG is only guaranteed to be part of the cache key of the
# instruction that references it, so naming them here is what makes an operator
# who does pass one re-run the bundle build on every builder (#1027). Before
# #922 removed the frontend-static volume no rebuild reached the browser at
# all; that the volume is gone is guarded by scripts/static_mounts_smoke.py.
RUN API_ORIGIN="${VITE_API_SCHEMA:+${VITE_API_SCHEMA}://${VITE_API_BASE_URL}:${VITE_API_PORT}}" && \
  echo "building the SPA against ${API_ORIGIN:-the origin of the page} (version $(tr -d '[:space:]' < /VERSION), revision ${MRMAP_BUILD_REVISION:-dev})" && \
  npm install

# The build is its own instruction so that a version or revision change busts
# the bundle cache without redoing the dependency install.
RUN MRMAP_BUILD_REVISION="${MRMAP_BUILD_REVISION}" npm run build


##############################################################
# Base build Image for Backend
##############################################################

FROM python:3.15.3-alpine3.24 AS backend-compile-image
ARG MRMAP_PRODUCTION
# See the production stage for why the refresh token has to be named in the RUN.
ARG MRMAP_ALPINE_REFRESH=""

RUN echo "alpine os refresh: ${MRMAP_ALPINE_REFRESH:-none}" && \
  apk upgrade --no-cache && \
  apk add --no-cache build-base gdal libressl-dev

ENV VIRTUAL_ENV=/opt/venv
RUN python3 -m venv $VIRTUAL_ENV
ENV PATH="$VIRTUAL_ENV/bin:$PATH"

COPY ./backend ./

RUN /usr/local/bin/python -m pip install --upgrade pip && \
  pip install -r requirements.txt && \
  python manage.py collectstatic 

##############################################################
# Final Image
##############################################################  
FROM nginx:1.31.10-alpine-slim AS production-image

# This stage ships the OS package set of the nginx base image, so a CVE fixed in
# the Alpine community repository only reaches a deployment once the base image
# is refreshed AND the installed packages are upgraded to it. Upgrading before
# the COPYs keeps the content layers below independent of the package refresh.
# The token is named in the RUN so that passing it is what busts this layer's
# cache: a security rebuild passes a new value together with a fresh base image
# pull, an ordinary build keeps the cached layer.
ARG MRMAP_ALPINE_REFRESH=""
RUN echo "alpine os refresh: ${MRMAP_ALPINE_REFRESH:-none}" && \
  apk upgrade --no-cache

COPY --from=frontend-compile-image /app/dist /var/www/mrmap/frontend/
COPY --from=backend-compile-image ./static /var/www/mrmap/backend/

# report browser side errors into the central log stack; the script is plain
# JS, not app code, and is injected *before* the app bundle so that it also
# catches the bundle and its chunks failing to load. Its own src is absolute
# (as are the built app references since the vite base fix for #941), so on any
# route the beacon still loads and reports what failed.
COPY docker/nginx/error-beacon.js /var/www/mrmap/frontend/error-beacon.js
RUN sed -i 's|<script type="module"|<script src="/error-beacon.js"></script><script type="module"|' /var/www/mrmap/frontend/index.html && \
  grep -q 'src="/error-beacon.js"' /var/www/mrmap/frontend/index.html

# the mrmap_frontend_error log of mrmap.conf is a file of its own, ship it to
# stdout exactly like the access.log of this image
RUN ln -s /dev/stdout /var/log/nginx/frontend-error.log

EXPOSE 80/tcp
EXPOSE 443/tcp