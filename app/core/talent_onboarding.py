"""仅将入职归档原件登记到人才库。"""
import hashlib
from uuid import uuid4

from sqlalchemy import text

from app.core.storage import save_original
from app.core.workflow import audit


def register_archive_resume(connection, path, filename, mime, data, month, actor_id, created_objects):
    connection.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:lock,0))"),
                       {"lock":f"ftp-archive-upload:{path.casefold()}"})
    digest = hashlib.sha256(data).hexdigest()
    prior = connection.execute(text("""
        SELECT t.id,t.candidate_id,t.active_version_id,d.sha256
        FROM talent t JOIN resume_version v ON v.id=t.active_version_id
        JOIN resume_document d ON d.id=v.document_id
        WHERE t.onboarding_source_path=:path FOR UPDATE OF t
    """), {"path":path}).mappings().one_or_none()
    if prior and prior["sha256"] == digest:
        return prior["id"],prior["active_version_id"],False

    candidate = prior["candidate_id"] if prior else connection.execute(
        text("INSERT INTO candidate DEFAULT VALUES RETURNING id")
    ).scalar_one()
    document = connection.execute(text("""
        SELECT id FROM resume_document WHERE candidate_id=:candidate AND sha256=:sha
    """), {"candidate":candidate,"sha":digest}).scalar_one_or_none()
    if document is None:
        key, _ = save_original(uuid4().hex,filename,data)
        created_objects.append(key)
        document = connection.execute(text("""
            INSERT INTO resume_document(candidate_id,object_key,original_filename,mime_type,sha256,file_size)
            VALUES (:candidate,:key,:name,:mime,:sha,:size) RETURNING id
        """), {"candidate":candidate,"key":key,"name":filename,"mime":mime,"sha":digest,"size":len(data)}).scalar_one()
    version = connection.execute(text("""
        INSERT INTO resume_version(document_id,version_no,parser_version,status,published_at)
        SELECT :document,coalesce(max(version_no),0)+1,'onboarding-archive','published',now()
        FROM resume_version WHERE document_id=:document
        RETURNING id
    """), {"document":document}).scalar_one()
    params = {"candidate":candidate,"version":version,"path":path,"month":month,"actor":actor_id,
              "folders":path.rpartition("/")[0].split("/")}
    if prior:
        talent = prior["id"]
        connection.execute(text("UPDATE talent SET active_version_id=:version,updated_at=now() WHERE id=:id"),
                           {"version":version,"id":talent})
    else:
        talent = connection.execute(text("""
            INSERT INTO talent(candidate_id,active_version_id,status,entered_by,onboarded_month,
                               onboarding_folders,onboarding_source_path)
            VALUES (:candidate,:version,'hired',:actor,:month,CAST(:folders AS text[]),:path)
            RETURNING id
        """),params).scalar_one()
    audit(connection,actor_id,"ftp_archive_resume_uploaded",talent,
          {"onboarded_month":month.strftime("%Y-%m")},target_type="talent")
    return talent,version,True
