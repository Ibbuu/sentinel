FROM python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14 AS dependencies

ENV VIRTUAL_ENV=/opt/venv
ENV PATH="${VIRTUAL_ENV}/bin:${PATH}"
RUN python -m venv "${VIRTUAL_ENV}"
COPY requirements.txt /tmp/requirements.txt
RUN --mount=type=secret,id=pip_ca_bundle \
    if [ -f /run/secrets/pip_ca_bundle ]; then \
        export PIP_CERT=/run/secrets/pip_ca_bundle; \
    fi \
    && pip install --no-cache-dir -r /tmp/requirements.txt

FROM python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14 AS runtime

ENV VIRTUAL_ENV=/opt/venv
ENV PATH="${VIRTUAL_ENV}/bin:${PATH}"
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
WORKDIR /app
RUN groupadd --system --gid 10001 sentinel \
    && useradd --system --uid 10001 --gid sentinel --home-dir /nonexistent \
       --no-create-home --shell /usr/sbin/nologin sentinel
COPY --from=dependencies /opt/venv /opt/venv
COPY alembic.ini /app/alembic.ini
COPY sentinel /app/sentinel
USER 10001:10001
EXPOSE 8000
ENTRYPOINT ["python", "-m", "sentinel.api.main"]
