"""通过已核验的 134 字段发布业务版本。"""
from collections import defaultdict
from contextlib import suppress
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import re
from time import sleep
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import text

from app.core import ftp_catalog, ftp_source
from app.core.db import owner_engine
from app.core.extraction import norm
from app.core.moka_direct_fields import payload_hash
from app.core.resume_pipeline import insert, prepare_extraction, publish, write_extraction
from app.core.storage import open_file, save_original
from app.core.workflow import audit

SYSTEM = "moka134"
VERSION = "moka134-direct-v1"
ORIGINAL_VERSION = "moka134-original-v1"
SHANGHAI = ZoneInfo("Asia/Shanghai")


class ReviewRequired(ValueError):
    pass


def utc_time(value):
    if isinstance(value,str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if not isinstance(value,datetime):
        return None
    return value if value.tzinfo else value.replace(tzinfo=SHANGHAI)


def lookup_application(cn, profile):
    return cn.execute(text("""
        SELECT DISTINCT a.id,a.candidate_id,a.job_id FROM application a
        WHERE a.id IN (
            SELECT i.application_id FROM resume_source_import i
            WHERE i.source_system IN ('moka134','moka')
              AND (i.source_resume_id=:sid OR (:external<>'' AND i.moka_application_id=:external))
            UNION
            SELECT a2.id FROM moka_verified_fields f
            JOIN resume_version v ON v.document_id=f.document_id
            JOIN application a2 ON a2.active_version_id=v.id
            WHERE f.source_resume_id=:sid AND a2.deleted_at IS NULL
        )
    """),{"sid":profile["id"],"external":profile["moka_application_id"]}).mappings().all()


def identity(cn, profile, linked):
    keys={"source":profile["candidate_key"],"phone":profile["contacts"].get("phone")}
    linked_ids={r["candidate_id"] for r in linked}
    stable=set(cn.execute(text("""
        SELECT DISTINCT a.candidate_id FROM resume_source_import s JOIN application a ON a.id=s.application_id
        WHERE s.source_system='moka134' AND :source<>'' AND s.moka_candidate_id=:source
    """),keys).scalars())
    contacts=cn.execute(text("""
        SELECT DISTINCT a.candidate_id, p.name FROM application a
        JOIN resume_profile p ON p.version_id=a.active_version_id
        JOIN resume_contact c ON c.version_id=a.active_version_id
        WHERE c.type='phone' AND regexp_replace(c.value,'[^0-9]','','g') IN (:phone,'86'||:phone)
    """),keys).mappings().all() if keys["phone"] else []
    name_ids={r["candidate_id"] for r in contacts if profile["name"] and norm(r["name"] or "")==norm(profile["name"])}
    if len(linked_ids | stable | name_ids)>1:
        raise ReviewRequired("身份来源互相冲突")
    verified=linked_ids | stable | name_ids
    contact_ids={r["candidate_id"] for r in contacts}
    if contact_ids - verified and not (linked_ids or stable):
        raise ReviewRequired("联系方式存在冲突，待验明同一人")
    return next(iter(verified),None)


def route(cn, profile, linked, historical):
    links={r["job_id"] for r in linked if r["job_id"]}
    mapped=set(cn.execute(text("""
        SELECT job_id FROM job_source_mapping
        WHERE source_system IN ('moka134','moka') AND source_job_id=:job
    """),{"job":profile["job_id"]}).scalars())
    possible=links or mapped or historical.get(profile["job_id"],set())
    targets=cn.execute(text("""
        SELECT j.id,j.title,f.path,f.department_id FROM ftp_catalog_folder f JOIN job j ON j.id=f.job_id
        WHERE f.present AND NOT j.hidden AND f.department_id=j.department_id
    """)).mappings().all()
    normalized=norm(profile["role"] or "")
    selected=[r for r in targets if r["id"] in possible] if possible else [
        r for r in targets if normalized and any(normalized==norm(value) for value in (r["title"],r["path"].rsplit("/",1)[-1]))]
    if len(selected)!=1:
        raise ReviewRequired("岗位未确认或存在多个 FTP 对应")
    return selected[0]


def existing_application(cn, candidate, job):
    rows=cn.execute(text("""
        SELECT id,status,active_version_id,pending_version_id,deleted_at,recruitment_stage
        FROM application WHERE candidate_id=:candidate AND job_id=:job
        ORDER BY (deleted_at IS NULL) DESC,id DESC FOR UPDATE
    """),{"candidate":candidate,"job":job}).mappings().all()
    rejected=any(row["recruitment_stage"]=="rejected" for row in rows)
    return next((r for r in rows if r["deleted_at"] is None),None),rejected


def review_mark(cn, profile, reason):
    cn.execute(text("""
        INSERT INTO resume_source_import(source_system,source_resume_id,moka_job_id,source_job_id,
                                        moka_application_id,moka_candidate_id,direct_review_reason)
        VALUES('moka134',:sid,:job,:job,:external,:candidate,:reason)
        ON CONFLICT(source_system,source_resume_id) DO UPDATE
        SET direct_review_reason=excluded.direct_review_reason,
            moka_candidate_id=coalesce(resume_source_import.moka_candidate_id,excluded.moka_candidate_id)
    """),{"sid":profile["id"],"job":profile["job_id"],"external":profile["moka_application_id"],
          "candidate":profile["candidate_key"] or None,"reason":reason})


def file_target(source, directory, profile, suffix, data, digest):
    name=f"MokaDirect-{profile['id']}-{digest[:16]}{suffix}"
    if not ftp_source.MOKA_DIRECT_FILENAME.fullmatch(name):
        raise ReviewRequired("文件类型或来源编号不支持")
    path=ftp_source.join(directory,name)
    source.upload(directory,name,data)
    hint=ftp_source.Entry(name,False,len(data),source.modified(path))
    size,modified=source.fingerprint(path,hint)
    if sha256(source.read(path,size,modified)).hexdigest()!=digest:
        raise IOError("FTP 上传校验失败")
    return path,size,modified


def build_records(cn, ctx, profile, role):
    rows = defaultdict(list)
    version=ctx["v"]
    span=0
    number=0
    defined=set(cn.execute(text("SELECT field_key FROM field_definition WHERE status='active'")).scalars())

    def add_record(kind, table, columns, evidence, path):
        nonlocal number,span
        number+=1
        anchor=sha256(f"{profile['id']}:{kind}:{path}".encode()).hexdigest()
        keys=list(evidence)
        rows["resume_record"].append({"version_id":version,"record_no":number,"kind":kind,
                                     "review_anchor":anchor,"moka_source_id":profile["id"],"moka_source_fields":keys})
        if table:
            rows[table].append({"version_id":version,"record_no":number,**columns})
        for part,(key,val) in enumerate(evidence.items(),1):
            if key not in defined or not isinstance(val,str) or not val.strip() or key.startswith("contact."):
                continue
            span+=1
            loc=json.dumps({"json_path":path,"field_key":key,"source_id":profile["id"]},ensure_ascii=False)
            rows["resume_source_span"].append({"version_id":version,"span_no":span,"span_kind":"text",
                "raw_text":val,"locator":loc,"extraction_method":"moka_field","is_sensitive":False,"reading_order":span})
            link={"version_id":version,"record_no":number,"field_key":key,"span_no":span,"start_offset":0,"end_offset":len(val)}
            rows["resume_record_source"].append({**link,"part_no":part})
            rows["resume_evidence_link"].append(link)

    add_record("profile","resume_profile",{"name":profile["name"],"target_role":role,"photo_present":False,
               "declared_work_years":min(profile["work_years"],999) if profile["work_years"] is not None else None,
               "expected_work_location":profile["location"]},
               {"profile.name":profile["name"],"profile.target_role":role},"/basicInfo")
    for kind,value in profile["contacts"].items():
        add_record("contact","resume_contact",{"type":kind,"value":value},{f"contact.{kind}":value},f"/basicInfo/{kind}")
    if profile["summary"]:
        add_record("summary",None,{},{"profile.summary":profile["summary"]},"/res_resume/self_evaluation")

    schemas={
        "work":("company","title","employment_type","start_date","end_date","start_period_raw","end_period_raw",
               "is_current","description","source_department","reporting_to","direct_report_count","reason_for_leaving"),
        "education":("school_id","school_raw","degree_level","major","start_date","end_date","start_period_raw","end_period_raw"),
        "project":("project_name","role","start_date","end_date","start_period_raw","end_period_raw","is_current","description"),
    }
    for kind,contents,path in profile["records"]:
        if kind in ("work","project"):
            contents={**contents,"is_current":bool(contents.get("is_current"))}
        if kind=="education":
            school=norm(contents["school_raw"])
            options=cn.execute(text("""SELECT id FROM school WHERE lower(canonical_name)=:school
                           UNION SELECT school_id FROM school_alias WHERE alias_normalized=:school LIMIT 2"""),{"school":school}).scalars().all()
            contents={**contents,"school_id":options[0] if len(options)==1 else None}
        evidence={
            f"{kind}.{field}":contents[field] for field in schemas[kind]
            if contents.get(field) is not None and field in {
                "school_raw","degree_level","major","company","title","description","project_name","role"}
        }
        if contents.get("start_period_raw") or contents.get("end_period_raw"):
            evidence[f"{kind}.period"]=" — ".join(contents[k] for k in ("start_period_raw","end_period_raw") if contents.get(k))
        add_record(kind,f"resume_{kind}",{k:contents.get(k) for k in schemas[kind]},evidence,path)
    if profile["skills"]:
        add_record("skill",None,{},{"skill.description":profile["skills"]},"/basicInfo/skill")
        labels={norm(label):label for label in re.split(r"[,，、;；\n]+",profile["skills"]) if label.strip()}
        matched=cn.execute(text("""
          SELECT lower(name) AS normalized,id FROM skill WHERE lower(name)=ANY(:labels)
          UNION SELECT alias_normalized,skill_id FROM skill_alias WHERE alias_normalized=ANY(:labels)
        """),{"labels":list(labels)}).all()
        seen=set()
        for name,skill in matched:
            if skill not in seen:
                seen.add(skill)
                add_record("skill","resume_skill",{"skill_id":skill,"parent_record_no":None,"language_priority":None},
                           {"skill.name":labels[name]},"/basicInfo/skill")
    for table in ("resume_record","resume_source_span","resume_profile","resume_contact","resume_work",
                  "resume_education","resume_project","resume_skill","resume_record_source","resume_evidence_link"):
        insert(cn,table,rows[table])
    if profile["gender"] or profile["birth_date"] or profile["birth_year"]:
        cn.execute(text("""
            INSERT INTO resume_card_private(version_id,gender,birth_date,birth_year)
            VALUES(:v,:gender,:birth,:year)
        """),{"v":version,"gender":profile["gender"],"birth":profile["birth_date"],"year":profile["birth_year"]})


def publish_snapshot(profile, target, candidate, data, suffix, source, cn, created, parsed=None):
    digest=sha256(data).hexdigest()
    identity_hash=payload_hash(profile,digest)
    keys={"sid":profile["id"],"sha":digest,"hash":identity_hash,"job":target["id"],"folder":target["path"],
          "dept":target["department_id"]}
    previous=cn.execute(text("""
        SELECT source_payload_hash,source_updated_at,application_id,imported_version_id
        FROM resume_source_import WHERE source_system='moka134' AND source_resume_id=:sid
    """),keys).mappings().one_or_none()
    updated=utc_time(profile["source_updated"])
    if previous and previous["source_updated_at"] and updated and updated<previous["source_updated_at"]:
        return "older",None
    current=None
    rejected=False
    if candidate:
        current,rejected=existing_application(cn,candidate,target["id"])
    if current:
        if (previous and previous["source_payload_hash"]==identity_hash
                and previous["imported_version_id"]==current["active_version_id"]):
            return "unchanged",None
        recent=cn.execute(text("""
            SELECT max(source_updated_at) FROM resume_source_import
            WHERE source_system='moka134' AND application_id=:aid AND imported_version_id=:v
        """),{"aid":current["id"],"v":current["active_version_id"]}).scalar_one()
        if recent and (not updated or updated<recent):
            return "older",None

    if current and current["pending_version_id"] and current["pending_version_id"]!=(
          previous["imported_version_id"] if previous else None):
        raise ReviewRequired("该申请存在其他待处理版本")
    if candidate is None:
        candidate=cn.execute(text("INSERT INTO candidate DEFAULT VALUES RETURNING id")).scalar_one()
    old_version=current["active_version_id"] if current else None
    keys.update(candidate=candidate,old=old_version,aid=current["id"] if current else None,
                rule=ORIGINAL_VERSION if parsed is not None else VERSION)
    old_file=cn.execute(text("""
        SELECT f.path,f.sha256,f.file_size,f.modified,v.document_id
        FROM ftp_catalog_file f JOIN resume_version v ON v.id=f.version_id
        WHERE f.application_id=:aid AND f.present ORDER BY (f.version_id=:old) DESC,f.path
        LIMIT 1
    """),keys).mappings().one_or_none()
    doc=cn.execute(text("SELECT id FROM resume_document WHERE candidate_id=:candidate AND sha256=:sha"),keys).scalar_one_or_none()
    if doc is None:
        filename=profile["filename"] if profile["filename"] and PurePosixPath(profile["filename"]).suffix.lower()==suffix else f"Moka134_{profile['id']}{suffix}"
        key,_=save_original(uuid4().hex,filename,data)
        created.append(key)
        doc=cn.execute(text("""
          INSERT INTO resume_document(candidate_id,object_key,original_filename,mime_type,sha256,file_size)
          VALUES(:candidate,:object_key,:filename,:mime,:sha,:size) RETURNING id
        """),{**keys,"object_key":key,"filename":filename,"mime":ftp_source.file_mime("resume"+suffix),"size":len(data)}).scalar_one()
    if old_file and old_file["sha256"]==digest and old_file["path"].startswith(target["path"]+"/"):
        path,size,modified=old_file["path"],old_file["file_size"],old_file["modified"]
    else:
        path,size,modified=file_target(source,target["path"],profile,suffix,data,digest)
    keys.update(doc=doc, path=path, size=size, modified=modified)
    cn.execute(text("SELECT id FROM resume_document WHERE id=:doc FOR UPDATE"),keys)
    version=cn.execute(text("""
        INSERT INTO resume_version(document_id,version_no,parser_version,status)
        SELECT :doc,coalesce(max(version_no),0)+1,:rule,'parsed' FROM resume_version WHERE document_id=:doc RETURNING id
    """),keys).scalar_one()
    keys.update(v=version,ingested=utc_time(profile["applied_at"]) or utc_time(profile["ingested_at"]))
    if current:
        cn.execute(text("""
          UPDATE application SET pending_version_id=:v,
            recruitment_stage=CASE WHEN :rejected THEN 'rejected' ELSE recruitment_stage END,
            status=CASE WHEN :rejected THEN 'closed' ELSE status END
          WHERE id=:aid
        """),{**keys,"rejected":rejected})
    else:
        keys["aid"]=cn.execute(text("""
          INSERT INTO application(candidate_id, job_id,submitted_job_id, submitted_department_id,handling_department_id,
            submitted_version_id,submitted_at,status,recruitment_stage)
          VALUES (:candidate,:job,:job,:dept,:dept,:v,coalesce(:ingested,now()),:state,:stage) RETURNING id
        """),{**keys,"state":"closed" if rejected else "pending","stage":"rejected" if rejected else "review"}).scalar_one()
    if parsed is None:
        build_records(cn,keys,profile,profile["role"] or target["title"])
    else:
        from app.parsing.pipeline import emit_spans

        emit_spans(parsed,version,cn)
        write_extraction(cn,version,prepare_extraction(cn,parsed))
    if old_version and old_file and old_file["sha256"]==digest:
        cn.execute(text("""
            INSERT INTO resume_preview_page(version_id,page_no,object_key,photo_object_key,full_object_key)
            SELECT :v,page_no,object_key,photo_object_key,full_object_key FROM resume_preview_page WHERE version_id=:old
        """),keys)
        cn.execute(text("""
            UPDATE resume_version v SET avatar_key=old.avatar_key FROM resume_version old
            WHERE v.id=:v AND old.id=:old
        """),keys)
    assembled={
        "name":profile["name"],"work":[x[1] for x in profile["records"] if x[0]=="work"],
        "education":[x[1] for x in profile["records"] if x[0]=="education"],
        "project":[x[1] for x in profile["records"] if x[0]=="project"],
        "skills":profile["skills"],"summary":profile["summary"],"labels":profile["labels"],
    }
    cn.execute(text("""
        INSERT INTO moka_verified_fields(document_id,sha256,source_resume_id,fields)
        VALUES (:doc,:sha,:sid,CAST(:fields AS jsonb))
        ON CONFLICT(document_id) DO UPDATE SET fields=excluded.fields,source_resume_id=excluded.source_resume_id,verified_at=now()
    """),{**keys,"fields":json.dumps(assembled,default=str,ensure_ascii=False)})
    cn.execute(text("""
        INSERT INTO ftp_catalog_file(path,folder_path,file_size,modified,sha256,application_id,version_id,managed_application,parse_queued_at)
        VALUES(:path,:folder,:size,:modified,:sha,:aid,:v,true,now())
        ON CONFLICT(path) DO UPDATE SET file_size=excluded.file_size,modified=excluded.modified,sha256=excluded.sha256,
            application_id=excluded.application_id,version_id=excluded.version_id,present=true,removed_at=NULL
        WHERE ftp_catalog_file.application_id=excluded.application_id
    """),keys)
    if not cn.execute(text("""
        SELECT 1 FROM ftp_catalog_file WHERE path=:path AND application_id=:aid AND version_id=:v AND sha256=:sha
    """),keys).first():
        raise ReviewRequired("FTP 文件名与其他归属冲突")

    old_paths=cn.execute(text("""
        UPDATE ftp_catalog_file SET present=false
        WHERE application_id=:aid AND present AND path<>:path
        RETURNING path, file_size, modified, sha256
    """),keys).mappings().all()
    publish(cn,version)
    cn.execute(text("UPDATE resume_version SET extractor_version=:rule,moka_sync_batch_no=:batch WHERE id=:v"),
               {**keys,"batch":profile["batch_no"] or None})
    cn.execute(text("""
        INSERT INTO resume_source_import(source_system,source_resume_id,source_job_id,moka_resume_id,moka_application_id,
            moka_job_id,moka_department_id,moka_candidate_id,source_payload_hash,application_id,imported_version_id,
            source_updated_at,source_file_name,source_file_url,file_check_status,file_checked_at,
            declared_work_years,expected_work_location,expected_salary_min,expected_salary_max,expected_salary_period,
            expected_salary_currency,source_salary_text,source_labels)
        VALUES('moka134',:sid,:moka_job,:moka_resume,:moka_application,:moka_job,:moka_dept,:moka_candidate,:hash,
            :aid,:v,:updated,:filename,:url,'reachable',now(),:years,:location,:salary_min,:salary_max,:salary_period,
            :salary_currency,:salary_text,CAST(:labels AS jsonb))
        ON CONFLICT(source_system,source_resume_id) DO UPDATE SET
            source_payload_hash=excluded.source_payload_hash,application_id=excluded.application_id,
            imported_version_id=excluded.imported_version_id,source_updated_at=excluded.source_updated_at,
            source_file_name=excluded.source_file_name,source_file_url=excluded.source_file_url,
            moka_candidate_id=excluded.moka_candidate_id,moka_application_id=excluded.moka_application_id,
            file_check_status='reachable',file_checked_at=now(),declared_work_years=excluded.declared_work_years,
            expected_work_location=excluded.expected_work_location,expected_salary_min=excluded.expected_salary_min,
            expected_salary_max=excluded.expected_salary_max,expected_salary_period=excluded.expected_salary_period,
            expected_salary_currency=excluded.expected_salary_currency,source_salary_text=excluded.source_salary_text,
            source_labels=excluded.source_labels,direct_review_reason=NULL
    """),{**keys,"moka_job":profile["job_id"],"moka_dept":profile["department_id"],"moka_resume":profile["moka_resume_id"],
          "moka_application":profile["moka_application_id"],"moka_candidate":profile["candidate_key"] or None,
          "updated":updated,"filename":profile["filename"],"url":profile["file_url"],
          "years":min(profile["work_years"],999) if profile["work_years"] is not None else None,
          "location":profile["location"],"salary_min":profile["salary_min"],"salary_max":profile["salary_max"],
          "salary_period":profile["salary_period"],"salary_currency":"CNY" if profile["salary_period"] else None,
          "salary_text":profile["salary_text"],"labels":json.dumps(profile["labels"],ensure_ascii=False)})
    if old_version:
        cn.execute(text("""
          UPDATE resume_version SET status='superseded' WHERE id=:old AND status='published'
          AND NOT EXISTS (SELECT FROM application WHERE active_version_id=:old AND deleted_at IS NULL)
        """),keys)
        cn.execute(text("""
            UPDATE talent SET active_version_id=:v,updated_at=now()
            WHERE candidate_id=:candidate AND source_application_id=:aid AND active_version_id=:old
        """),keys)
    audit(cn,None,"moka134_direct_publish",keys["aid"],
          {"source_id":profile["id"],"version":version,"previous_version":old_version,"rejected":rejected})
    return ("published" if parsed is None else "published_fallback"),old_paths


def apply_snapshot(profile, data, suffix, source, historical, parsed=None):
    for _ in range(60):
        created=[]
        try:
            with owner_engine.begin() as cn:
                if ftp_catalog.lock_catalog(cn):
                    linked=lookup_application(cn,profile)
                    target=route(cn,profile,linked,historical)
                    candidate=identity(cn,profile,linked)
                    result,old=publish_snapshot(profile,target,candidate,data,suffix,source,cn,created,parsed)
                    break
        except Exception:
            for key in created:
                with suppress(OSError):
                    Path(open_file(key)).unlink()
            raise
        sleep(.5)
    else:
        raise RuntimeError("FTP 目录处理繁忙")
    # 线上的活动引用已提交，旧原件移到同目录的隐藏历史文件。
    for prior in old or []:
        try:
            original=source.read(prior["path"],prior["file_size"],prior["modified"])
            if sha256(original).hexdigest()!=prior["sha256"]:
                continue
            parent=PurePosixPath(prior["path"]).parent.as_posix()
            retired=ftp_source.join(parent,".moka134-history-"+sha256(prior["path"].encode()).hexdigest()[:24])
            source.client.rename(prior["path"],retired)
        except (OSError,EOFError,ftp_source.Error,ftp_source.CatalogError):
            # 旧路径仍有版本归属记录，普通扫描不会启动 OCR，后续可核查并归档。
            continue
    return result
