FROM public.ecr.aws/docker/library/python:3.12-slim AS base
# 内网服务器直连 files.pythonhosted.org 下载大 wheel 易超时（imagesize 元数据解析报 versions: none），
# 换用国内镜像源保证依赖安装稳定。
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1 \
    PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
WORKDIR /srv
COPY requirements.txt .
RUN sed '/^# M3/,$d' requirements.txt >/tmp/requirements-api.txt \
    && pip install -r /tmp/requirements-api.txt \
    && useradd --uid 1000 --create-home resume \
    && install -d -o resume -g resume /data/storage
FROM base AS api
COPY app/ app/
COPY worker/ worker/
COPY migrations/ migrations/
COPY scripts/showcase_dataset.py scripts/init_lan_admin.py scripts/
RUN python -c "import app.main"
USER resume
EXPOSE 8000
CMD ["uvicorn","app.main:app","--host","0.0.0.0","--port","8000"]

FROM base AS worker
RUN apt-get update && apt-get install -y --no-install-recommends \
    libreoffice-writer libseccomp2 libgomp1 fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/* \
    && pip install -r requirements.txt \
    && pip install --no-deps --target /opt/resume-cv opencv-contrib-python-headless==4.10.0.84 \
    && install -d -o resume -g resume /home/resume/.paddlex
# PaddleX installs the GUI wheel transitively. Prefer the matching headless wheel in the worker.
ENV PYTHONPATH=/opt/resume-cv
COPY app/ app/
COPY worker/ worker/
RUN python -c 'from worker.celery_app import celery_app; assert {"worker.process_resume","worker.sync_ftp_job_catalog"}.issubset(celery_app.tasks)'
USER resume
CMD ["celery","-A","worker.celery_app","worker","-Q","celery,resume_user,resume_bulk","-l","info","--concurrency","1","--prefetch-multiplier=1"]
