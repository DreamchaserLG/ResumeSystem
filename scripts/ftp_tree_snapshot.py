"""从 FTP 导出不含候选人姓名、文件名及凭据的目录结构。"""
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import PurePosixPath

from sqlalchemy import text

from app.core import ftp_catalog, ftp_source
from app.core.config import get_settings
from app.core.db import owner_engine


class DirectoryReader:
    def __init__(self, source):
        self.source = source
        self.entries = {}

    def list(self, path):
        entries = self.source.list(path)
        self.entries[path] = entries
        return entries


def describe_ftp_structure():
    with owner_engine.connect() as connection:
        departments = ftp_catalog.departments(connection)
        folders = {row["path"]: row for row in connection.execute(text("SELECT * FROM ftp_catalog_folder")).mappings()}
        registered = dict(connection.execute(text("""
            SELECT folder_path,count(*) FROM ftp_catalog_file WHERE present GROUP BY folder_path
        """)).all())
    with ftp_source.open_source() as source:
        reader = DirectoryReader(source)
        projection = {folder.path: folder for folder in ftp_catalog.snapshot(reader, departments, folders, keep_unassigned=True)}
    directories = []
    for path, entries in sorted(reader.entries.items()):
        parent, _, name = path.rpartition("/")
        depth = path.count("/") + 1 if path else 0
        children = sum(entry.directory and not entry.name.startswith(".") for entry in entries)
        files = [entry for entry in entries if not entry.directory and not entry.name.startswith(".")]
        formats = Counter(PurePosixPath(entry.name).suffix.lower() or "(无扩展名)" for entry in files)
        resumes = [entry for entry in files if ftp_source.file_mime(entry.name)]
        folder = projection.get(path)
        kind = "root" if not path else "folder"
        if folder and (folder.job or folder.explicit_job or depth >= 2 and resumes):
            kind = "job"
        elif folder and depth == 1 and folder.department is not None:
            kind = "department"
        directory = {"path": path or "/", "parent_path": (parent or "/") if path else None, "depth": depth,
                     "name": name or "/", "kind": kind, "direct_resume_count": len(resumes),
                     "direct_resume_bytes": sum(entry.size for entry in resumes), "direct_file_types": dict(sorted(formats.items())),
                     "children_count": children, "current_sync_scope": len(folder.files) if folder and folder.job else 0,
                     "current_catalog_count": registered.get(path, 0)}
        if folder and folder.department is not None:
            directory["current_department"] = departments[folder.department]
        directories.append(directory)
    totals = {"directory_count": len(directories)-1, "job_directory_count": sum(d["kind"] == "job" for d in directories),
              "resume_count": sum(d["direct_resume_count"] for d in directories),
              "resume_bytes": sum(d["direct_resume_bytes"] for d in directories),
              "markdown_count": sum(d["direct_file_types"].get(".md", 0) for d in directories),
              "current_sync_scope": sum(d["current_sync_scope"] for d in directories),
              "current_catalog_count": sum(d["current_catalog_count"] for d in directories)}
    totals["outside_current_sync_scope"] = totals["resume_count"] - totals["current_sync_scope"]
    return {"schema_version": 1, "source": "ftp", "root": get_settings().resume_ftp_root,
            "captured_at": datetime.now(timezone.utc).isoformat(), "totals": totals, "directories": directories}


if __name__ == "__main__":
    print(json.dumps(describe_ftp_structure(), ensure_ascii=False, indent=2))
