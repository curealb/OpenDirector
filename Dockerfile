FROM node:24-bookworm-slim AS node
FROM python:3.12-slim-bookworm AS build
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/npm
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm
WORKDIR /src
COPY apps/desktop/package*.json apps/desktop/
RUN --mount=type=cache,target=/root/.npm npm ci --prefix apps/desktop --ignore-scripts --no-audit
COPY . .
RUN --mount=type=cache,target=/root/.npm --mount=type=cache,target=/root/.cache/pip \
    OPENDIRECTOR_DESKTOP_WHEEL=1 pip install --prefix=/install .

FROM python:3.12-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg git \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 10001 --home-dir /data --no-create-home director \
    && install -d -m 0700 -o director -g director /data /var/lib/opendirector
COPY --from=build /install/ /usr/local/
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/LICENSE /usr/local/share/doc/node/LICENSE
ENV OPENDIRECTOR_PI_NODE=/usr/local/bin/node HOME=/data OPENDIRECTOR_ROOT=/data PYTHONDONTWRITEBYTECODE=1
WORKDIR /data
USER director
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --start-period=30s CMD ["python","-c","import urllib.request as u; u.urlopen(u.Request('http://127.0.0.1:8000/api/health',headers={'X-OpenDirector-Request':'1'}),timeout=3)"]
CMD ["python","-m","opendirector_api.server","--container"]
