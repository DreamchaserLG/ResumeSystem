"""把数据库中的当前岗位说明发布到 FTP 的部门/岗位目录。"""
import argparse

from app.core import ftp_catalog, ftp_job_description as description, ftp_source as ftp
from app.core.db import owner_engine


def publish(connection, source, *, apply=False):
    ftp.check_root(source.list(""))
    folders = {}
    paths = set()
    updates = []
    for job in description.load_jobs(connection):
        parent = job["department"]
        name = ftp.windows_name(job["title"])
        path = ftp.join(parent, name)
        if not ftp.valid_name(parent) or not ftp.valid_name(name) or path.casefold() in paths:
            raise ftp.CatalogError("岗位目录名称无效或存在重名")
        paths.add(path.casefold())
        if parent not in folders:
            folders[parent] = {entry.name for entry in source.list(parent) if entry.directory}
        if name not in folders[parent]:
            raise ftp.CatalogError("部分岗位缺少目录，需先建立对应的部门和岗位文件夹")
        entries = source.list(path)
        if any(entry.directory for entry in entries):
            raise ftp.CatalogError("岗位目录必须是叶子节点")
        current = next((entry for entry in entries if entry.name.casefold() == description.DESCRIPTION.casefold()), None)
        payload = description.render(job)
        if current:
            original = source.read(ftp.join(path, current.name), *source.fingerprint(ftp.join(path, current.name), current))
            if original != payload and not original.startswith(description.GENERATED_HEADER.encode("utf-8")):
                raise ftp.CatalogError("发现手写岗位说明，已保留原件")
        marker = not any(entry.name.casefold() == ftp.PORTABLE_JOB_MARKER for entry in entries)
        updates.append((path, current, payload, marker))
    if not updates:
        raise ftp.CatalogError("数据库中没有可发布的岗位")
    if apply:
        for path, current, payload, marker in updates:
            source.upload(path, description.DESCRIPTION, payload, existing=current, listed=True, replace=True)
            if marker:
                source.marker(ftp.join(path, ftp.PORTABLE_JOB_MARKER))
    return len(updates), sum(marker for _,_,_,marker in updates)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="写入岗位说明和可跨数据库识别的目录标记")
    args = parser.parse_args()
    try:
        with owner_engine.begin() as connection, ftp.open_source() as source:
            if not ftp_catalog.lock_catalog(connection):
                raise ftp.CatalogError("FTP 同步正在运行，请稍后重试")
            count, markers = publish(connection, source, apply=args.apply)
        print(f"已{'发布' if args.apply else '核对'} {count} 个岗位说明，新增目录标记 {markers} 个")
    except ftp.CatalogError as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
