"""按部门重排已同步的 FTP 岗位目录，迁移索引并保留岗位及申请。"""
import argparse
from contextlib import suppress

from sqlalchemy import text

from app.core import ftp_catalog as catalog
from app.core import ftp_source as ftp
from app.core.db import owner_engine

WRAPPER = "招聘简历"
YEAR = "2026入职"
UNASSIGNED = "待归类"
WINDOWS_NAMES = str.maketrans('/\\<>:"|?*', '／＼＜＞：＂｜？＊')


def target_name(title):
    name = title.translate(WINDOWS_NAMES).strip().rstrip(".")
    if not ftp.valid_name(name) or name.startswith("."):
        raise ftp.CatalogError("岗位名称无法安全映射到 Windows 目录")
    return name


def plan(connection, source):
    rows = connection.execute(text("""
        SELECT j.id,j.title,j.department_id,d.name AS department,f.path
        FROM job j JOIN department d ON d.id=j.department_id AND d.status='active'
        LEFT JOIN ftp_catalog_folder f ON f.job_id=j.id AND f.present
        WHERE NOT j.hidden ORDER BY d.name,j.id
    """)).mappings().all()
    root = {item.name: item for item in source.list("")}
    ftp.check_root(root.values())
    if YEAR in root and (not root[YEAR].directory or source.list(YEAR)):
        raise ftp.CatalogError("入职目录含有现有数据，请人工检查")
    targets = set()
    directory_names = set()
    plans = []
    listed = {}
    for row in rows:
        department = target_name(row["department"])
        if department != row["department"]:
            raise ftp.CatalogError("部门名称与 Windows 目录规则冲突")
        path = ftp.join(department, target_name(row["title"]))
        if path.casefold() in targets:
            raise ftp.CatalogError("目标路径重名")
        targets.add(path.casefold())
        directory_names.add(department)
        old = row["path"]
        if department in root:
            if not root[department].directory:
                raise ftp.CatalogError("部门名称已被 FTP 文件使用")
            if department not in listed:
                listed[department] = {e.name.casefold() for e in source.list(department)}
            if old != path and path.rsplit("/", 1)[1].casefold() in listed[department]:
                raise ftp.CatalogError("目标岗位目录已存在")
        if old:
            entries = source.list(old)
            markers = {item.name for item in entries if item.name.startswith(ftp.JOB_MARKER)}
            marker = f"{ftp.JOB_MARKER}{row['department_id']}"
            if markers and markers != {marker}:
                raise ftp.CatalogError("现有岗位部门标记需要核对")
        plans.append((row, path))
    loose = None
    if WRAPPER in root and any(e.name == UNASSIGNED and e.directory for e in source.list(WRAPPER)):
        if UNASSIGNED in root:
            raise ftp.CatalogError("待归类目录已存在")
        loose = ftp.join(WRAPPER, UNASSIGNED)
    return root, plans, sorted(directory_names), loose


def move_index(connection, old, path, department):
    params = {"old": old, "new": path, "department": department}
    connection.execute(text("""
        UPDATE ftp_catalog_file SET path=:new||substring(path FROM length(:old)+1)
        WHERE folder_path=:old
    """), params)
    connection.execute(text("""
        UPDATE ftp_catalog_folder SET path=:new,department_id=:department WHERE path=:old
    """), params)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    with ftp.open_source() as source:
        undo = []
        try:
            with owner_engine.begin() as connection:
                if not catalog.lock_catalog(connection):
                    raise ftp.CatalogError("同步正在运行，请重试")
                root, plans, names, loose = plan(connection, source)
                print("已有关联目录移动",sum(row["path"] not in {None,path} for row,path in plans),
                      "挂接空岗位目录",sum(row["path"] is None for row,_ in plans),flush=True)
                if not args.apply:
                    return
                for name in [*names,YEAR]:
                    if name not in root:
                        source.mkdir(name)
                        undo.append(lambda name=name: source.client.rmd(name))
                for row,path in plans:
                    old, department = row["path"],row["department_id"]
                    marker = ftp.join(path,f"{ftp.JOB_MARKER}{department}")
                    if old and old != path:
                        source.client.rename(old,path)
                        undo.append(lambda path=path,old=old: source.client.rename(path,old))
                        move_index(connection,old,path,department)
                    if old is None:
                        source.mkdir(path)
                        undo.append(lambda path=path: source.client.rmd(path))
                        connection.execute(text("""
                            INSERT INTO ftp_catalog_folder(path,department_id,job_id,managed_job)
                            VALUES (:path,:department,:job,false)
                        """), {"path":path,"department":department,"job":row["id"]})
                    if not any(e.name == marker.rsplit("/",1)[1] for e in source.list(path)):
                        source.marker(marker)
                        undo.append(lambda marker=marker: source.client.delete(marker))
                if loose:
                    source.client.rename(loose,UNASSIGNED)
                    undo.append(lambda: source.client.rename(UNASSIGNED,loose))
        except Exception:
            for reverse in reversed(undo):
                with suppress(Exception):
                    reverse()
            raise
        if WRAPPER in root:
            for entry in source.list(WRAPPER):
                child=ftp.join(WRAPPER,entry.name)
                if entry.directory and not source.list(child):
                    source.client.rmd(child)
            if not source.list(WRAPPER):
                source.client.rmd(WRAPPER)
        print("部门目录调整完成。")


if __name__ == "__main__":
    try:
        main()
    except ftp.CatalogError as error:
        raise SystemExit(str(error)) from None
