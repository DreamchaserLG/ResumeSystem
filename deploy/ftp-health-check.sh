#!/bin/bash
# CentOS 定时巡检：容器健康、解析→向量化→评分暂存流水线的阶段推进与进度上报。
# stdout 由服务器计划任务（/etc/cron.d/resume-ftp-monitor）写入 /opt/resume-lan/monitor/ftp-health.log。
set -euo pipefail
trap 'logger -t resume-ftp-monitor "简历服务巡检失败，查看巡检日志"' ERR
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
date -Is
git rev-parse --short HEAD
# 基础服务：必须常驻健康。retrieval-indexer 有阶段语义（解析完成后才启动），由下方推进逻辑管理。
for service in pg redis api frontend worker ftp-worker ftp-scheduler score-refresh; do
  container="resume_lan-${service}-1"
  status=$(docker inspect -f '{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{end}}' "$container" 2>/dev/null || echo 'missing')
  printf '%s %s\n' "$service" "$status"
  case "$status" in
    'running healthy'|'running ') ;;
    *) unhealthy=true ;;
  esac
done
indexer_state=$(docker inspect -f '{{.State.Status}}' resume_lan-retrieval-indexer-1 2>/dev/null || echo missing)
printf 'retrieval-indexer %s\n' "$indexer_state"
docker exec resume_lan-api-1 python -c 'import json; from urllib.request import urlopen; result = json.load(urlopen("http://127.0.0.1:8000/api/v1/healthz", timeout=10)); print(json.dumps(result, ensure_ascii=False)); raise SystemExit(not result["ok"])'
queue=$(docker exec resume_lan-redis-1 redis-cli -n 1 LLEN celery)
printf '待消费解析任务 %s\n' "$queue"
read -r published parsing failed_current < <(docker exec resume_lan-pg-1 psql -U resume -d resume -t -A -F ' ' -c "
  SELECT count(*) FILTER (WHERE v.status='published'), count(*) FILTER (WHERE v.status='parsing'),
         count(*) FILTER (WHERE v.status='failed')
  FROM application a JOIN resume_version v
    ON v.id=coalesce(a.pending_version_id,a.active_version_id,a.submitted_version_id)
  WHERE a.deleted_at IS NULL")
printf '解析进度 published=%s parsing=%s failed_current=%s\n' "${published:-?}" "${parsing:-?}" "${failed_current:-?}"
if [[ ${parsing:-1} -eq 0 && ${queue:-1} -eq 0 ]]; then
  # 解析收口：启动向量化索引（幂等），随后对失败件做一次按批重试（日锁防重复）。
  if [[ $indexer_state != running ]]; then
    # 容器仍在（含手动 stop 的 Exited）用 docker start；容器被移除则按 up.sh 同款文件列表重建（profiles 激活 pipeline）。
    docker start resume_lan-retrieval-indexer-1 >/dev/null 2>&1 || \
      docker compose -p resume_lan --profile pipeline -f app/docker-compose.yml -f app/docker-compose.ftp.yml \
        -f ../compose-lan.yml -f app/docker-compose.embedding.yml -f ../compose-isolation.yml \
        up -d --no-build retrieval-indexer >/dev/null
    indexer_state=running
    logger -t resume-ftp-monitor '解析全部完成，启动向量化索引'
    echo '解析全部完成，启动向量化索引'
  fi
  if [[ ${failed_current:-0} -gt 0 ]] && \
     docker exec resume_lan-redis-1 redis-cli -n 0 SET rs:patrol-retry-failed 1 NX EX 86400 | grep -q OK; then
    echo '自动重试本批失败件:'
    docker exec resume_lan-ftp-worker-1 python - --enqueue 1000 --retry-failed < scripts/ftp_parse_batch.py
  fi
fi
indexed=$(docker exec resume_lan-pg-1 psql -U resume -d resume -t -A -c "SELECT count(DISTINCT version_id) FROM resume_retrieval_index")
scored=$(docker exec resume_lan-pg-1 psql -U resume -d resume -t -A -c "SELECT count(*) FROM workspace_job_score")
printf '流水线 已索引版本=%s/%s 评分暂存=%s\n' "${indexed:-?}" "${published:-?}" "${scored:-?}"
# 速率与剩余时间估算：对比上次巡检的 published 快照。
now=$(date +%s)
last=$(cat ../monitor/pipeline-state.json 2>/dev/null || true)
if [[ -n ${last:-} ]]; then
  prev_published=${last%% *}
  prev_ts=${last##* }
  if [[ $now -gt $prev_ts && ${published:-0} -ge $prev_published ]]; then
    rate=$(( (published - prev_published) * 3600 / (now - prev_ts) ))
    printf '近两次巡检发布速率约 %s 份/小时\n' "$rate"
    if [[ ${parsing:-0} -gt 0 && $rate -gt 0 ]]; then
      printf '按当前速率剩余解析约 %s 小时\n' "$(( (parsing + rate - 1) / rate ))"
    elif [[ ${parsing:-0} -gt 0 && $rate -eq 0 ]]; then
      logger -t resume-ftp-monitor "解析速率归零但仍有 ${parsing} 份在途，请人工核查 worker 日志"
    fi
  fi
fi
echo "${published:-0} $now" > ../monitor/pipeline-state.json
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
