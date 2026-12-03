#!/bin/bash
# CentOS 定时巡检。stdout 由服务器计划任务写入本地日志。
set -euo pipefail
trap 'logger -t resume-ftp-monitor "简历服务巡检失败，查看巡检日志"' ERR
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
date -Is
git rev-parse --short HEAD
for service in pg redis api frontend worker ftp-worker ftp-scheduler retrieval-indexer; do
  container="resume_lan-${service}-1"
  status=$(docker inspect -f '{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{end}}' "$container")
  printf '%s %s\n' "$service" "$status"
  case "$status" in
    'running healthy'|'running ') ;;
    *) unhealthy=true ;;
  esac
done
docker exec resume_lan-api-1 python -c 'import json; from urllib.request import urlopen; result = json.load(urlopen("http://127.0.0.1:8000/api/v1/healthz", timeout=10)); print(json.dumps(result, ensure_ascii=False)); raise SystemExit(not result["ok"])'
printf '待消费解析任务 '
docker exec resume_lan-redis-1 redis-cli -n 1 LLEN celery
docker exec -i resume_lan-ftp-worker-1 python - < scripts/ftp_parse_batch.py
tree_file=$(mktemp ../monitor/.ftp-tree.XXXXXX)
if docker exec -i resume_lan-ftp-worker-1 python - < scripts/ftp_tree_snapshot.py > "$tree_file"; then
  mv -- "$tree_file" ../monitor/ftp-tree.json
else
  rm -f -- "$tree_file"
  logger -t resume-ftp-monitor 'FTP 目录快照刷新失败'
  unhealthy=true
fi
df -h /opt/resume-lan | tail -1
if [[ ${unhealthy:-false} == true ]]; then
  logger -t resume-ftp-monitor '检测到简历服务容器异常'
  exit 1
fi
