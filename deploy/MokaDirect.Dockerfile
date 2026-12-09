ARG BASE_API=resume-api:v1.0.0-test-cleanup
ARG BASE_FTP=resume-candidate-snapshot-ftp-worker:20261208
ARG BASE_PARSE=resume-candidate-snapshot-worker:20261208
ARG BASE_FRONTEND=resume-frontend:v1.0.0-test-cleanup

FROM ${BASE_API} AS api
COPY app/core/ftp_catalog.py app/core/ftp_source.py app/core/moka_direct_fields.py app/core/moka_direct_publish.py app/core/screening.py app/core/resume_pipeline.py app/core/workflow.py /srv/app/core/
COPY app/api/hr.py /srv/app/api/hr.py
COPY worker/tasks/ftp_catalog.py /srv/worker/tasks/ftp_catalog.py

FROM ${BASE_FTP} AS ftp
COPY app/core/ftp_catalog.py app/core/ftp_source.py app/core/moka_direct_fields.py app/core/moka_direct_publish.py app/core/resume_pipeline.py app/core/workflow.py /srv/app/core/
COPY worker/tasks/ftp_catalog.py /srv/worker/tasks/ftp_catalog.py

FROM ${BASE_PARSE} AS sync
COPY app/core/ftp_catalog.py app/core/ftp_source.py app/core/moka_direct_fields.py app/core/moka_direct_publish.py app/core/resume_pipeline.py app/core/workflow.py /srv/app/core/
COPY scripts/sync_moka134.py /srv/scripts/sync_moka134.py

FROM ${BASE_FRONTEND} AS frontend
COPY frontend/release-version.json /usr/share/nginx/html/release.json
