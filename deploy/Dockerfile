FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY requirements.txt requirements-api.txt ./
COPY bank-portal/requirements.txt ./bank-requirements.txt
RUN python -m pip install --upgrade pip && python -m pip install -r requirements-api.txt -r bank-requirements.txt
COPY api ./api
COPY core ./core
COPY assistant ./assistant
COPY artifacts ./artifacts
COPY policies ./policies
COPY bank-portal/backend ./bank-portal/backend
COPY scripts ./scripts
COPY deploy/audit_collector.py ./deploy/audit_collector.py
RUN useradd --uid 10001 --create-home runtime && chmod -R a-w /app/artifacts /app/policies
USER 10001
ENTRYPOINT ["/bin/sh", "-c", "umask 077; exec \"$@\"", "--"]
