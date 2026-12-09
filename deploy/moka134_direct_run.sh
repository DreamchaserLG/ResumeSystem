#!/usr/bin/env bash
set -euo pipefail
umask 077
docker=/usr/local/bin/docker
source_credentials=/etc/resume-lan/moka134-direct.env
test -s "$source_credentials"
if [[ "$(stat -Lc '%a:%u' "$source_credentials")" != 600:0 ]]; then
    printf '134 连接配置应由 root 持有且权限为 600\n' >&2
    exit 1
fi

exec 9>/run/lock/resume-moka134-direct.lock
flock -n 9
env_file=$(mktemp)
services=(resume-indexer-local resume_lan-score-refresh-1)
old_cpus=()
cleanup() {
    for i in "${!old_cpus[@]}"; do
        "$docker" update --cpus "${old_cpus[$i]}" "${services[$i]}" >/dev/null || true
    done
    rm -f -- "$env_file"
}
trap cleanup EXIT
trap 'exit 130' INT TERM
"$docker" inspect --format '{{range .Config.Env}}{{println .}}{{end}}' resume_lan-ftp-worker-1 |
    awk '/^(DATABASE_URL|APP_DATABASE_URL|REDIS_URL|APP_ENV|RESUME_FTP_[A-Z_]+)=/' > "$env_file"
cat "$source_credentials" >> "$env_file"
printf '%s\n' STORAGE_ROOT=/data/storage PYTHONPATH=/srv:/opt/resume-cv >> "$env_file"

apply=false
for argument in "$@"; do
    if [[ "$argument" == --apply ]]; then apply=true; fi
done
if "$apply"; then
    mapfile -t old_cpus < <("$docker" inspect --format '{{.HostConfig.NanoCpus}}' "${services[@]}" | awk '{print $1/1000000000}')
    test "${#old_cpus[@]}" -eq 2
    budget=$(( $(nproc) / 2 ))
    test "$budget" -ge 6
    index_quota=$((budget - 4))
    "$docker" update --cpus "$index_quota" "${services[0]}" >/dev/null
    "$docker" update --cpus 2 "${services[1]}" >/dev/null
fi
started=$(date -u +%FT%TZ)
"$docker" run --rm --cpus 2 --network resume_lan_default --env-file "$env_file" \
    --mount type=bind,source=/opt/resume-lan/storage,target=/data/storage \
    --mount type=volume,source=resume_ocr_models,target=/home/resume/.paddlex \
    resume-moka134-sync:v1.0.0-moka134-direct python -B -u /srv/scripts/sync_moka134.py "$@"
if ! "$apply"; then exit 0; fi

"$docker" update --cpus "$((budget-2))" "${services[0]}" >/dev/null
for attempt in $(seq 1 90); do
    pending=$("$docker" exec -i resume_lan-pg-1 sh -c 'exec psql -X -qAt -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d resume -v since="$1"' sh "$started" <<'SQL'
BEGIN READ ONLY;
SET LOCAL statement_timeout='10s';
SELECT count(*) FROM application a JOIN resume_version v ON v.id=a.active_version_id
WHERE a.deleted_at IS NULL AND a.status<>'closed'
  AND v.parser_version IN ('moka134-direct-v1','moka134-original-v1')
  AND v.published_at>=CAST(:'since' AS timestamptz)
  AND NOT EXISTS (
      SELECT FROM workspace_job_score s JOIN search_state p USING(policy_version)
      WHERE s.application_id=a.id AND s.job_id=a.job_id AND s.version_id=v.id
        AND p.singleton AND s.score_version='evidence-v4-content-cap'
  );
ROLLBACK;
SQL
)
    printf '本轮待评分 %s\n' "$pending"
    if [[ "$pending" == 0 ]]; then exit 0; fi
    sleep 30
done
printf '评分继续由常规后台处理\n'
exit 2
