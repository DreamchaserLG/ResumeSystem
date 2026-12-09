"""读取 134 的已完成批次，校验原件并发布结构化版本。"""
from argparse import ArgumentParser
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import json
import os
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
import time
from urllib.parse import unquote, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

import pymysql
from fastapi import HTTPException
from sqlalchemy import text

from app.api.uploads import validate_upload
from app.core import ftp_source, moka_direct_fields as fields
from app.core.db import owner_engine
from app.core.moka_direct_publish import (
    ReviewRequired, SHANGHAI, apply_snapshot, lookup_application, review_mark, route, utc_time,
)

MYSQL_HOST = "10.162.0.134"
BATCH_SUMMARY = """
    SELECT sync_batch_no, count(*) n, sum(sync_status<>'1' OR sync_status IS NULL) pending,
           max(coalesce(update_time,create_time)) AS changed
    FROM res_moka_resume_temp GROUP BY sync_batch_no
    HAVING max(coalesce(update_time,create_time))>= %s
        OR max(temp_id)=(SELECT max(temp_id) FROM res_moka_resume_temp)
    ORDER BY sync_batch_no
"""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("134 文件返回重定向")


def connect():
    return pymysql.connect(host=MYSQL_HOST, port=int(os.getenv("MOKA_MYSQL_PORT","13306")),
        user=os.environ["MOKA_MYSQL_USER"],password=os.environ["MOKA_MYSQL_PASSWORD"],
        database="resume_ai",charset="utf8mb4",autocommit=False,
        connect_timeout=8,read_timeout=30,cursorclass=pymysql.cursors.DictCursor)


def today():
    return datetime.now(SHANGHAI).date()


def batch_summary(cursor, day):
    cursor.execute(BATCH_SUMMARY,(day-timedelta(days=2),))
    return cursor.fetchall()


def probe(day):
    with connect() as connection, connection.cursor() as cursor:
        cursor.execute("START TRANSACTION READ ONLY")
        result=batch_summary(cursor,day)
        connection.rollback()
        return result


def ready_probe(batches, now, quiet):
    return bool(batches) and all(
        row["sync_batch_no"] and row["n"] and row["changed"]
        and now-utc_time(row["changed"])>=timedelta(seconds=quiet)
        for row in batches
    )


def await_source(day, quiet, wait):
    deadline=time.monotonic()+wait
    older=None
    while time.monotonic() < deadline:
        try:
            batches=probe(day)
            if ready_probe(batches,datetime.now(SHANGHAI),quiet):
                if batches==older:
                    inputs=profiles(day,batches)
                    if inputs is not None:
                        return batches,inputs
                older=batches
            else:
                older=None
        except (pymysql.MySQLError,OSError):
            older=None
        time.sleep(min(60,max(1,deadline-time.monotonic())))
    raise RuntimeError("到达等待上限，尚未证实 134 最近批次稳定")


def profiles(day=None, checked=None):
    with connect() as connection, connection.cursor() as cursor:
        cursor.execute("SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        cursor.execute("START TRANSACTION READ ONLY")
        if checked is not None and batch_summary(cursor,day)!=checked:
            return None
        cursor.execute("""
          SELECT coalesce(cast(r.resume_id AS char),concat('temp-',t.temp_id)) AS resume_id,
                 coalesce(t.parsed_name,r.name) AS name,r.gender,r.birth_date,
                 coalesce(t.parsed_phone,r.phone) AS phone,r.email,r.education,r.school,r.major,
                 r.work_years,r.expected_salary_min,r.expected_salary_max,r.expected_location,r.skills,
                 r.work_experience,r.education_experience,r.self_evaluation,r.labels,
                 coalesce(nullif(t.file_name,''),r.file_name) AS file_name,
                 coalesce(nullif(t.file_url,''),r.file_url) AS file_url,
                 t.moka_resume_id,r.moka_job_id,r.moka_dept_id,r.apply_department,t.create_time,
                 greatest(coalesce(r.update_time,r.create_time,t.create_time),coalesce(t.update_time,t.create_time)) AS update_time,
                 t.moka_application_id,t.raw_data,t.sync_status,t.sync_batch_no
          FROM res_moka_resume_temp t LEFT JOIN res_resume r ON r.moka_resume_id=t.moka_resume_id
          WHERE r.resume_id IS NULL OR r.del_flag=0
          ORDER BY update_time,t.temp_id
        """)
        result=[fields.snapshot(row) for row in cursor.fetchall()]
        connection.rollback()
    return result


def historical_routes(items):
    source_jobs={item["id"]:item["job_id"] for item in items if item["job_id"]}
    routes=defaultdict(set)
    with owner_engine.connect() as cn:
        cn.execute(text("SET TRANSACTION READ ONLY"))
        for sid,job in cn.execute(text("""
            SELECT f.source_resume_id,a.job_id
            FROM moka_verified_fields f JOIN resume_version v ON v.document_id=f.document_id
            JOIN application a ON a.active_version_id=v.id AND a.deleted_at IS NULL
            WHERE a.job_id IS NOT NULL
            UNION SELECT s.source_resume_id,a.job_id FROM resume_source_import s
            JOIN application a ON a.id=s.application_id AND a.deleted_at IS NULL
            WHERE s.source_system='moka134' AND a.job_id IS NOT NULL
        """)).tuples():
            if source_job:=source_jobs.get(sid):
                routes[source_job].add(job)
    return routes


def read_file(profile, historical):
    try:
        normalized=fields.stable_url(profile["file_url"])
        original=PurePosixPath(unquote(urlsplit(normalized).path))
        suffix=original.suffix.lower()
        mime=ftp_source.file_mime(original.name)
        if not mime:
            raise ReviewRequired("不支持的原件格式")
        with owner_engine.connect() as cn:
            cn.execute(text("SET TRANSACTION READ ONLY"))
            linked=lookup_application(cn,profile)
            route(cn,profile,linked,historical)
            saved=cn.execute(text("""
                SELECT i.source_payload_hash,i.source_updated_at,i.source_file_url,v.parser_version,
                    a.active_version_id=i.imported_version_id AS current,d.object_key,d.sha256
                FROM resume_source_import i JOIN application a ON a.id=i.application_id
                JOIN resume_version v ON v.id=i.imported_version_id JOIN resume_document d ON d.id=v.document_id
                WHERE i.source_system='moka134' AND i.source_resume_id=:sid AND a.deleted_at IS NULL
            """),{"sid":profile["id"]}).mappings().one_or_none()
        if (saved and saved["current"] and saved["source_updated_at"]==utc_time(profile["source_updated"])
            and saved["source_file_url"]==normalized and saved["source_payload_hash"]==fields.payload_hash(profile,saved["sha256"])):
            return profile, "unchanged", None
        # 每次发布都校验来自 134 的新原件字节，避免同路径下文件已被替换。
        opener=build_opener(ProxyHandler({}),NoRedirect())
        with opener.open(Request(normalized,headers={"Accept-Encoding":"identity"}),timeout=20) as response:
            payload=response.read(ftp_source.MAX_FILE+1)
            length=response.headers.get("Content-Length")
            if (not 0<len(payload)<=ftp_source.MAX_FILE or (length and int(length)!=len(payload))):
                raise ReviewRequired("原件长度超出导入范围")
        try:
            validate_upload(mime,payload)
        except HTTPException as exc:
            if not (exc.status_code==422 and mime in ("image/jpeg","image/png","image/webp")):
                raise ReviewRequired("源文件格式无法核验") from exc
            # 134 只保存超长图原件，跳过手动上传 OCR 的尺寸限制。
        return profile, payload, suffix
    except ReviewRequired as exc:
        return profile,str(exc),None
    except ValueError:
        return profile,"原件路径无法验证",None
    except OSError:
        return profile,"源原件暂时不可读取",None


def last_cutoff():
    with owner_engine.connect() as cn:
        cn.execute(text("SET TRANSACTION READ ONLY"))
        seen=cn.execute(text("SELECT max(run_date) FROM moka134_sync_batch")).scalar_one()
    return min((seen or today()),today())-timedelta(days=2)


def original_fallback(payload, suffix):
    from worker.tasks.parse import parse_resume_source

    try:
        with TemporaryDirectory() as directory:
            path=Path(directory,"source"+suffix)
            path.write_bytes(payload)
            parsed,_=parse_resume_source(str(path),ftp_source.file_mime(path.name))
    except (OSError,ValueError,RuntimeError) as exc:
        raise ReviewRequired("134 无结构化正文，原件暂未能解析") from exc
    if not any(span.raw_text and not span.is_sensitive and span.raw_text.strip("█ \t\r\n") for span in parsed.spans):
        raise ReviewRequired("134 无结构化正文，原件也未取得可用文字")
    return parsed


def main():
    ap=ArgumentParser(description=__doc__)
    ap.add_argument("--apply",action="store_true")
    ap.add_argument("--gate",action="store_true")
    ap.add_argument("--backfill",action="store_true")
    ap.add_argument("--limit",type=int,help="限制本次首批导入的条数")
    ap.add_argument("--ids",help="仅处理指定的逗号分隔来源编号")
    ap.add_argument("--quiet",type=int,default=300)
    ap.add_argument("--wait",type=int,default=5400)
    ap.add_argument("--downloads",type=int,choices=range(1,9),default=6)
    args=ap.parse_args()
    with owner_engine.connect() as cn:
        if not cn.execute(text("SELECT pg_try_advisory_lock(35134009)")).scalar_one():
            raise RuntimeError("已有一批 134 同步正在执行")
        cn.commit()
        day=today()
        # 用完整的来源岗位映射范围消歧，日常只发布近期改变的条目。
        batches,source=await_source(day,args.quiet,args.wait) if args.gate else ([],profiles())
        historical=historical_routes(source)
        if args.ids:
            chosen={value.strip() for value in args.ids.split(",")}
            source=[item for item in source if item["id"] in chosen]
        elif not args.backfill:
            cutoff=last_cutoff()
            source=[item for item in source if utc_time(item["source_updated"])
                    and utc_time(item["source_updated"]).astimezone(SHANGHAI).date()>=cutoff]
        if args.limit:
            if args.limit<1:
                ap.error("--limit 必须为正数")
            with owner_engine.connect() as selected:
                selected.execute(text("SET TRANSACTION READ ONLY"))
                remaining=[]
                for item in source:
                    if args.backfill and not args.ids:
                        accepted=selected.execute(text("""
                            SELECT 1 FROM resume_source_import i
                            JOIN application a ON a.id=i.application_id AND a.deleted_at IS NULL
                            JOIN resume_version v ON v.id=a.active_version_id
                            WHERE i.source_system='moka134' AND i.source_resume_id=:sid
                              AND i.source_payload_hash IS NOT NULL AND v.parser_version IN ('moka134-direct-v1','moka134-original-v1')
                              AND i.imported_version_id=v.id
                        """),{"sid":item["id"]}).first()
                        if accepted:
                            continue
                        try:
                            route(selected,item,lookup_application(selected,item),historical)
                        except ReviewRequired:
                            continue
                    remaining.append(item)
                    if len(remaining)>=args.limit:
                        break
                source=remaining
        if not args.apply:
            result=Counter()
            with owner_engine.connect() as probe_db:
                probe_db.execute(text("SET TRANSACTION READ ONLY"))
                for item in source:
                    try:
                        route(probe_db,item,lookup_application(probe_db,item),historical)
                    except ReviewRequired:
                        result["review"]+=1
                    else:
                        result["matched"]+=1
            print(json.dumps(dict(result),ensure_ascii=False))
            return
        outcomes=Counter(source_pending=sum(item["source_pending"] for item in source))
        with ThreadPoolExecutor(max_workers=args.downloads) as pool, ftp_source.open_source() as ftp:
            ftp_source.check_root(ftp.list(""))
            for index in range(0,len(source),args.downloads*2):
                for item,data,suffix in pool.map(lambda entry:read_file(entry,historical),
                                                source[index:index+args.downloads*2]):
                    if suffix:
                        try:
                            item["file_url"]=fields.stable_url(item["file_url"])
                            parsed=original_fallback(data,suffix) if fields.needs_original(item) else None
                            outcome=apply_snapshot(item,data,suffix,ftp,historical,parsed)
                        except ReviewRequired as error:
                            outcome="review"
                            with owner_engine.begin() as target:
                                review_mark(target,item,str(error))
                    elif data=="unchanged":
                        outcome="unchanged"
                    else:
                        outcome="review"
                        with owner_engine.begin() as target:
                            review_mark(target,item,data)
                    outcomes[outcome]+=1
                if index%(args.downloads*20)==0:
                    print(json.dumps(dict(outcomes),ensure_ascii=False),flush=True)
        if args.gate and not args.ids:
            with owner_engine.begin() as target:
                target.execute(text("""
                    INSERT INTO moka134_sync_batch(run_date,batches,outcome)
                    VALUES(:day,CAST(:batches AS jsonb),CAST(:outcome AS jsonb))
                    ON CONFLICT (run_date) DO UPDATE SET batches=excluded.batches,
                        outcome=excluded.outcome, completed_at=now()
                """),{"day":day,"batches":json.dumps(batches,default=str),"outcome":json.dumps(outcomes)})
        print(json.dumps(dict(outcomes),ensure_ascii=False),flush=True)


if __name__=="__main__":
    main()
