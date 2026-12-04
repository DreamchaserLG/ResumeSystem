#!/bin/bash
# CentOS 在初始化、白天与夜间之间切换后台计算额度。
set -euo pipefail
export PATH=/usr/local/bin:/usr/bin:/bin
export TZ=Asia/Shanghai

indexer=${RESUME_INDEXER_CONTAINER:-resume_lan-retrieval-indexer-1}
bulk=${RESUME_BULK_CONTAINER:-resume_lan-worker-bulk-1}
gate=${RESUME_INIT_COMPLETION:-/opt/resume-lan/monitor/glm-acceptance-20261204/completed.json}
state=${RESUME_CAPACITY_STATE:-/run/resume-import-capacity.state}
mode=${1:-auto}
if [[ $mode == auto ]]; then
  mode=day
  if [[ -n $gate && ! -f $gate ]]; then
    mode=init
  else
    hour=$((10#$(date +%H)))
    nightly_start=${RESUME_CAPACITY_NIGHT_START:-2}
    nightly_end=${RESUME_CAPACITY_NIGHT_END:-6}
    if (( 10#$nightly_start <= 10#$nightly_end )); then
      if (( hour >= 10#$nightly_start && hour < 10#$nightly_end )); then
        mode=night
      fi
    elif (( hour >= 10#$nightly_start || hour < 10#$nightly_end )); then
      mode=night
    fi
  fi
fi

case "$mode" in
  init) bulk_cpus=${RESUME_BULK_INIT_CPUS:-12}; max_workers=${RESUME_BULK_INIT_WORKERS:-5}; index_cpus=0 ;;
  night) bulk_cpus=${RESUME_BULK_NIGHT_CPUS:-12}; max_workers=${RESUME_BULK_NIGHT_WORKERS:-5}; index_cpus=${RESUME_NORMAL_INDEX_CPUS:-6} ;;
  day) bulk_cpus=${RESUME_BULK_DAY_CPUS:-2}; max_workers=1; index_cpus=${RESUME_NORMAL_INDEX_CPUS:-6} ;;
  *) echo '容量模式必须为 init、day、night 或 auto' >&2; exit 64 ;;
esac

set_quota() {
  local container=$1 cpus=$2 recorded
  recorded=$(docker inspect -f '{{.HostConfig.NanoCpus}}' "$container")
  if [[ $recorded != "$((cpus * 1000000000))" ]]; then
    docker update --cpus "$cpus" "$container" >/dev/null
  fi
}

exec 9>"$state.lock"
flock -n 9 || exit 0
set_quota "$bulk" "$bulk_cpus"
if docker inspect "$indexer" >/dev/null 2>&1; then
  if [[ $mode != init && ${RESUME_RESTORE_DAILY_INDEXER:-0} == 1 ]] &&
     [[ $(docker inspect -f '{{index .Config.Cmd 1}}' "$indexer") == /index/bulk_encoder.py ]]; then
    (
      cd /opt/resume-lan
      exec 8>/run/resume-ftp-pipeline.lock
      flock -w 45 8
      docker compose -p resume_lan --profile pipeline -f app/docker-compose.yml -f app/docker-compose.ftp.yml \
        -f compose-lan.yml -f app/docker-compose.embedding.yml -f compose-isolation.yml \
        -f compose-import-runtime.yml up -d --no-deps --no-build retrieval-indexer
    )
  fi
  set_quota "$indexer" "$index_cpus"
fi
bulk_id=$(docker inspect -f '{{.Id}} {{.State.StartedAt}}' "$bulk")
desired="$mode $bulk_cpus $max_workers $index_cpus $bulk_id"
if [[ ! -r $state || $(cat "$state") != "$desired" ]]; then
  worker_host=$(docker exec "$bulk" hostname)
  docker exec "$bulk" celery -A worker.celery_app control --timeout=8 \
    --destination "resume-bulk@$worker_host" autoscale "$max_workers" 1
  printf '%s\n' "$desired" > "$state.tmp"
  mv -f -- "$state.tmp" "$state"
  printf '%s mode=%s bulk_cpus=%s bulk_workers=%s index_cpus=%s\n' "$(date -Is)" \
    "$mode" "$bulk_cpus" "$max_workers" "$index_cpus"
fi
