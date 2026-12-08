"""岗位管理、筛选和 JSON 快照共用的已同步 FTP 目录。"""
from fcntl import LOCK_EX, flock
import json
from pathlib import Path
from tempfile import NamedTemporaryFile

from sqlalchemy import text

from app.core.db import owner_engine
from app.core.ftp_catalog import roster_directory
from app.core.storage import storage_root


def read_catalog_folders(connection):
    snapshot = connection.execute(text("""
        SELECT (SELECT synced_at FROM ftp_catalog_state WHERE singleton) AS synced_at,
               coalesce(jsonb_agg(to_jsonb(folder) ORDER BY folder.path), '[]') AS folders
        FROM (
            SELECT f.path,f.parent_path,f.depth,f.kind,f.department_id,f.job_id
            FROM ftp_catalog_folder f LEFT JOIN job j ON j.id=f.job_id
            WHERE f.present AND (j.id IS NULL OR NOT j.hidden)
        ) folder
    """)).mappings().one()
    return snapshot["synced_at"], snapshot["folders"]


def recruiting_structure(synced_at, folders):
    recruitment = [folder for folder in folders if not roster_directory(folder["path"].split("/", 1)[0])]
    departments = {}
    for folder in recruitment:
        if folder["kind"] == "department" and folder["department_id"] is not None:
            departments.setdefault(folder["department_id"], {
                "id": folder["department_id"],
                "name": folder["path"].rsplit("/", 1)[-1],
                "path": folder["path"],
            })
    return {
        "schema_version": 1,
        "source": "ftp_catalog",
        "synced_at": synced_at.isoformat() if synced_at else None,
        "departments": sorted(departments.values(), key=lambda item: item["id"]),
        "folders": recruitment,
    }


def refresh_recruiting_structure():
    root = Path(storage_root()) / "catalog"
    root.mkdir(exist_ok=True)
    destination = root / "ftp-recruitment-tree.json"
    with (root / ".ftp-recruitment-tree.lock").open("a") as lock:
        flock(lock, LOCK_EX)
        with owner_engine.connect() as connection:
            structure = recruiting_structure(*read_catalog_folders(connection))
        encoded = (json.dumps(structure, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        if not destination.exists() or destination.read_bytes() != encoded:
            with NamedTemporaryFile(dir=root, prefix=".ftp-recruitment-", delete=False) as target:
                temporary = Path(target.name)
                try:
                    target.write(encoded)
                    target.close()
                    temporary.replace(destination)
                finally:
                    temporary.unlink(missing_ok=True)
        return structure
