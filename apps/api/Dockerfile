FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

RUN groupadd --system qcai && useradd --system --gid qcai --home-dir /app --no-create-home qcai
RUN mkdir -p /app/source-assets/update_data && chown -R qcai:qcai /app

# Phase 11 (supply chain): the runtime set comes from the hashed lock of apps/api/requirements.txt only (design E17c;
# OD-5 option (a), pip only, P2-12-D-11): every file must match its sha256 and nothing else is resolved, then pip
# check finds every dependency met.
COPY apps/api/requirements.lock ./requirements.lock
RUN pip install --no-cache-dir --require-hashes --no-deps -r requirements.lock
RUN pip check

COPY --chown=qcai:qcai apps/api/app ./app
COPY --chown=qcai:qcai corpus/public ./corpus/public
COPY --chown=qcai:qcai transcripts ./source-assets/transcripts
# The ranking's recommission set (golden-set-v1: public-corpus and synthetic queries only), read by the in-image
# `python -m app.workers.ranking commission|recommission` (Phase 9 spec 4.8); its sha256 is the package's.
COPY --chown=qcai:qcai docs/evaluation/phase7/golden_set_v1.json ./docs/evaluation/phase7/golden_set_v1.json
# The migrations ship with the image (Phase 11 design E21), so a pre-deploy or disaster-recovery job runs
# `alembic current` and `alembic upgrade <revision>` from the image it deploys: alembic.ini's script_location is
# %(here)s/alembic, and alembic/env.py imports the app from /app (infra/cloudrun/disaster-recovery.md).
COPY --chown=qcai:qcai apps/api/alembic ./alembic
COPY --chown=qcai:qcai apps/api/alembic.ini ./alembic.ini
# No source asset goes in the image: a governed build serves only what the manifest approves (Decision P1-D-07,
# D-31; AC-1-5: "neither served nor packaged"). Approved videos are served from the read-only media mount
# (ASSET_SOURCE=mount, SOURCE_MEDIA_ROOT; V-1, P2-12-D-15), never from the image.

# The commit this image was built from, reported by /health and /ready (AC-1-7). Last, so a new commit
# rebuilds only this layer. Cloud Build passes it (infra/cloudbuild/api-image.yaml).
ARG GIT_SHA=unknown
ENV GIT_SHA=$GIT_SHA

USER qcai

EXPOSE 8000

# --no-access-log (design E18): uvicorn's access line carries the raw path and query string, which can hold a learner
# identifier or search text; the API logs one http.request line per response (the startup probe's 503 left out) with the
# route template instead.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
