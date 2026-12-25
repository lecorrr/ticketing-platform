# Three images from one file:
#   program     every process of the system: `ticketing serve`, `worker`, `relay`, ...
#   simulators  the same with LiqPay, monobank and Checkbox for a machine without merchant accounts;
#               never shipped
#   web         Caddy with its configuration and the shop's pages

FROM python:3.13.18-slim-trixie AS build
# The same version the lock was written with.
RUN pip install --no-cache-dir --disable-pip-version-check --root-user-action=ignore uv==0.11.32
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/ticketing
WORKDIR /build
# The dependencies change rarely and the source often, so they are separate layers.
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-default-groups --no-install-project
COPY README.md LICENSE ./
COPY src src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-default-groups --no-editable


FROM python:3.13.18-slim-trixie AS program
RUN groupadd --gid 10001 ticketing \
    && useradd --uid 10001 --gid ticketing --no-create-home --shell /usr/sbin/nologin ticketing
# The base image comes without compiled files, and on a read-only disk nothing can keep them. Every
# start would compile the standard library again: half a second of CPU for each health check.
RUN python -m compileall -q -j 0 -x 'site-packages|idlelib|turtledemo|ensurepip' /usr/local/lib/python3.13
ENV PATH=/opt/ticketing/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /opt/ticketing
USER 10001:10001
COPY --from=build /opt/ticketing /opt/ticketing
ENTRYPOINT ["ticketing"]
CMD ["--help"]
ARG VERSION=dev
ARG REVISION=unknown
LABEL org.opencontainers.image.title="ticketing-platform" \
      org.opencontainers.image.version=$VERSION \
      org.opencontainers.image.revision=$REVISION


FROM program AS simulators
LABEL org.opencontainers.image.title="ticketing-simulators"
USER root
RUN install --directory --owner=10001 --group=10001 /data
USER 10001:10001
COPY simulators simulators
ENTRYPOINT ["python", "-m"]
CMD ["uvicorn", "--factory", "simulators.app:create_app", "--host", "0.0.0.0", "--port", "8090"]


FROM caddy:2.11.9-alpine AS web
ARG VERSION=dev
ARG REVISION=unknown
LABEL org.opencontainers.image.title="ticketing-web" \
      org.opencontainers.image.version=$VERSION \
      org.opencontainers.image.revision=$REVISION
COPY deploy/caddy/Caddyfile /etc/caddy/Caddyfile
COPY web /srv/web
USER 10001:10001


# `docker build .` without a target makes the last one.
FROM program
