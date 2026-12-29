# Official Python 3.13.18, Alpine 3.25, linux/amd64.
ARG PYTHON_BASE=python:3.13-alpine@sha256:8f4d8ec8d5b2dfa4e337d6d8daf296a1f71203635ba2a1986873e3f617ec8391
FROM ${PYTHON_BASE}
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 EDEN_DB=/state/eden.sqlite3 EDEN_READ_ONLY=1
WORKDIR /app
RUN apk add --no-cache --upgrade busybox=1.38.0-r13 busybox-binsh=1.38.0-r13 ssl_client=1.38.0-r13 sqlite-libs=3.54.1-r1 && \
    python3 -m pip uninstall --yes pip && \
    mkdir /state && chown 10001:10001 /state && chmod 0700 /state
COPY --chmod=0444 coordinator/__init__.py coordinator/__main__.py coordinator/runtime.py coordinator/schema.sql /app/coordinator/
COPY --chmod=0444 verifier/__init__.py verifier/evidence.py /app/verifier/
COPY --chmod=0444 policies/example.json /app/policies/
COPY --chmod=0444 deploy/__init__.py deploy/ops.py /app/deploy/
RUN chmod 0555 /app/coordinator /app/verifier /app/policies /app/deploy
USER 10001:10001
CMD ["python3", "-m", "coordinator", "serve"]
