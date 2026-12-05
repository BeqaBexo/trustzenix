# One image for every Python service (control-plane, merchants, mock-tbc); compose picks the command.
FROM python:3.11-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app
COPY requirements.lock .
RUN pip install -r requirements.lock

COPY control_plane ./control_plane
COPY merchants ./merchants
COPY mock_tbc ./mock_tbc
COPY scripts ./scripts
COPY tests/fixtures ./tests/fixtures
COPY web/src/locales ./web/src/locales
COPY alembic.ini pyproject.toml ./

RUN useradd --create-home --uid 10001 app && mkdir -p /keys && chown app /keys
USER app

EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=3s --retries=5 CMD python -c "import urllib.request,os;urllib.request.urlopen(os.environ.get('HEALTH_URL','http://127.0.0.1:8000/healthz'),timeout=2)"
CMD ["uvicorn", "control_plane.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
