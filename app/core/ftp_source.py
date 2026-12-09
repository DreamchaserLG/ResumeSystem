"""Windows FTP 目录及文件读取，兼容 MLSD 和 IIS 的 DOS 目录列表。"""
import codecs
import re
import ssl
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timezone
from ftplib import FTP, FTP_TLS, Error, error_perm
from io import BytesIO
from pathlib import PurePosixPath
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.core.config import get_settings

MOKA_DIRECT_FILENAME = re.compile(r"MokaDirect-(?:temp-)?\d+-[a-f0-9]{16}\.(?:pdf|doc|docx|png|jpe?g|webp)", re.I)
ROOT_MARKER = ".resume-catalog-v1"
JOB_MARKER = ".resume-job-"
PORTABLE_JOB_MARKER = ".resume-position-v2"
WINDOWS_NAMES = str.maketrans('/\\<>:"|?*', '／＼＜＞：＂｜？＊')
MAX_DEPTH = 20
MAX_FILE = 20 * 1024 * 1024
MIME = {
    ".pdf": "application/pdf", ".doc": "application/msword",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp",
}
# 显式隔离 Markdown：FTP 上的 .md/.markdown 一律不读取——不进目录投影、不建简历、不解析，
# 即使未来 MIME 放行也不生效（需求：所有 md 文档都不读取）。
SKIPPED_SUFFIXES = {".md", ".markdown"}
DOS_ENTRY = re.compile(r"^(\d{2}-\d{2}-\d{2,4})\s+(\d{1,2}:\d{2})\s*(AM|PM)\s+(<DIR>|\d+)\s+(.+)$", re.I)
UNIX_ENTRY = re.compile(r"^([d-])[rwxstST-]{9}\s+\d+\s+\S+\s+\S+\s+(\d+)\s+\S+\s+\S+\s+\S+\s+(.+)$")
MODIFIED = re.compile(r"\d{14}(?:\.\d+)?")
DEVICE = re.compile(r"(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\.|$)", re.I)


def dos_modified(date: str, clock: str, meridiem: str, zone: ZoneInfo) -> str:
    """把 IIS 本地目录时间转换到 MDTM 使用的 UTC。"""
    month, day, year = date.split("-")
    hour_text, minute = clock.split(":")
    year_value = int(year)
    if year_value < 100:
        year_value += 2000
    hour_value = int(hour_text) % 12
    if meridiem.upper() == "PM":
        hour_value += 12
    local = datetime(year_value, int(month), int(day), hour_value, int(minute), tzinfo=zone)
    return local.astimezone(timezone.utc).strftime("%Y%m%d%H%M%S")


def modified_minute(value: str | None) -> str:
    """时间戳比对统一截到分钟：库里的旧值是 MDTM 的精确秒，列表值是分钟，截断后才可比。"""
    return (value or "")[:12]



class CatalogError(Exception):
    """可安全返回给管理人员的目录错误。"""


@dataclass(frozen=True)
class Entry:
    name: str
    directory: bool
    size: int = 0
    modified: str = ""


def enabled(settings=None):
    return bool((settings or get_settings()).resume_ftp_host)


def valid_name(name):
    return bool(
        name and len(name.encode("utf-16-le")) <= 510 and name == name.strip()
        and not name.endswith(".") and name not in {".", ".."}
        and name.isprintable() and not any(char in name for char in '/\\<>:"|?*')
        and not DEVICE.match(name)
    )


def windows_name(name):
    return name.translate(WINDOWS_NAMES).strip().rstrip(".")


def join(parent, name):
    return f"{parent}/{name}" if parent else name


def matches_folder_prefix(path, prefixes):
    return any(path == prefix or path.startswith(prefix + "/") for prefix in prefixes)


def file_mime(name):
    suffix = PurePosixPath(name).suffix.lower()
    if suffix in SKIPPED_SUFFIXES:
        return None
    return MIME.get(suffix)


def check_root(entries):
    if not any(entry.name == ROOT_MARKER and not entry.directory for entry in entries):
        raise CatalogError("FTP 根目录标记缺失，请检查文件服务器配置")


def _connect_client(settings):
    """按配置建立并登录 FTP 连接（含 TLS 与 UTF8 握手），返回未关闭的 client。

    连接失败时 ftplib 会在 connect 内部关闭套接字；登录/切换目录失败则在此显式
    关闭，避免长批量同步里的半开连接堆积。
    """
    client = (
        FTP_TLS(context=ssl.create_default_context(cafile=settings.resume_ftp_ca_file or None),
                encoding=settings.resume_ftp_encoding)
        if settings.resume_ftp_tls else FTP(encoding=settings.resume_ftp_encoding)
    )
    try:
        client.connect(settings.resume_ftp_host, settings.resume_ftp_port, timeout=15)
        client.login(settings.resume_ftp_user, settings.resume_ftp_password.get_secret_value())
        if settings.resume_ftp_tls:
            client.prot_p()
        if codecs.lookup(settings.resume_ftp_encoding).name == "utf-8":
            try:
                client.sendcmd("OPTS UTF8 ON")
            except error_perm as error:
                if str(error)[:3] not in {"500", "501", "502", "504"}:
                    raise
        client.cwd(settings.resume_ftp_root or "/")
    except BaseException:
        with suppress(Exception):
            client.close()
        raise
    return client


class FtpSource:
    def __init__(self, client, zone=ZoneInfo("Asia/Shanghai"), settings=None):
        self.client = client
        self.zone = zone
        # 持有配置以支持长连接被服务器掐断后的透明重连；测试桩传 None 则不重连。
        self.settings = settings
        self.use_mlsd = True

    def _reconnect(self):
        """IIS 空闲超时会掐断长连接：重建连接（保留 TLS/编码握手）供重试使用。"""
        stale, self.client = self.client, _connect_client(self.settings)
        with suppress(Exception):
            stale.quit()

    def _attempt(self, action):
        """对网络中断（Error/OSError/EOFError）透明重试一次。

        重试语义是整操作重来：read 断在半途就整文件重下。error_perm 也是 Error
        子类，对不存在的路径多一次往返可接受；业务校验 CatalogError 不重试。
        """
        try:
            return action()
        except (Error, OSError, EOFError):
            if self.settings is None:
                raise
            self._reconnect()
            return action()

    def list(self, path):
        location = path or "."
        def scan():
            if self.use_mlsd:
                try:
                    entries = list(self.client.mlsd(location, facts=["type", "size", "modify"]))
                except error_perm as error:
                    if str(error)[:3] not in {"500", "501", "502", "504"}:
                        raise
                    self.use_mlsd = False
                else:
                    result = []
                    for name, facts in entries:
                        kind = facts.get("type", "").lower()
                        if kind in {"cdir", "pdir"} or "slink" in kind:
                            continue
                        if kind not in {"dir", "file"}:
                            raise CatalogError("FTP 返回了无法识别的目录项")
                        result.append(Entry(name, kind == "dir", int(facts.get("size", "0")), facts.get("modify", "")))
                    return self._validated(result)
            result = []
            lines = []
            self.client.retrlines(f"LIST {location}", lines.append)
            for line in lines:
                if re.fullmatch(r"total\s+\d+", line):
                    continue
                dos = DOS_ENTRY.fullmatch(line)
                unix = UNIX_ENTRY.fullmatch(line)
                if dos:
                    date, clock, meridiem, size, name = dos.groups()
                    directory = size.upper() == "<DIR>"
                    modified = dos_modified(date, clock, meridiem, self.zone)
                elif unix:
                    kind, size, name = unix.groups()
                    directory = kind == "d"
                    modified = ""
                elif line.startswith("l"):
                    continue
                else:
                    raise CatalogError("FTP 返回了无法识别的目录列表")
                result.append(Entry(name, directory, 0 if directory else int(size), modified))
            return self._validated(result)
        return self._attempt(scan)

    @staticmethod
    def _validated(entries):
        names = set()
        result = []
        for entry in entries:
            if entry.name in {".", ".."}:
                continue
            key = entry.name.casefold()
            if not valid_name(entry.name) or key in names:
                raise CatalogError("FTP 目录含不兼容或重复的名称")
            names.add(key)
            result.append(entry)
        return result

    def fingerprint(self, path, entry):
        modified = entry.modified
        if not MODIFIED.fullmatch(modified):
            modified = self.modified(path)
        return entry.size, modified

    def modified(self, path):
        def query():
            response = self.client.sendcmd(f"MDTM {path}")
            modified = response[4:]
            if not response.startswith("213 ") or not MODIFIED.fullmatch(modified):
                raise CatalogError("FTP 未返回有效的文件修改时间")
            return modified
        return self._attempt(query)

    def read(self, path, size, modified):
        def download():
            data = bytearray()

            def append(block):
                if len(data) + len(block) > size:
                    raise CatalogError("FTP 文件在同步期间发生变化，请稍后重试")
                data.extend(block)

            self.client.retrbinary(f"RETR {path}", append)
            if len(data) != size or modified_minute(self.modified(path)) != modified_minute(modified):
                raise CatalogError("FTP 文件在同步期间发生变化，请稍后重试")
            return bytes(data)
        return self._attempt(download)

    def delete(self, path):
        # 重试由调用者重新确认远端内容，避免连接中断后按旧路径再次删除。
        return self.client.delete(path)

    def mkdir(self, path):
        self.client.mkd(path)

    def marker(self, path):
        self.client.storbinary(f"STOR {path}", BytesIO())

    def upload(self, folder, name, data, *, existing=None, listed=False, replace=False):
        path = join(folder, name)
        if not listed:
            existing = next((entry for entry in self.list(folder) if entry.name.casefold() == name.casefold()), None)
        if existing is not None:
            if existing.directory:
                raise CatalogError("FTP 已有同名文件，请重新选择文件")
            path = join(folder, existing.name)
            if existing.size == len(data) and self.read(path, *self.fingerprint(path, existing)) == data:
                return
            if not replace:
                raise CatalogError("FTP 已有同名文件，请重新选择文件")
        temporary = join(folder, f".upload-{uuid4().hex}.tmp")
        backup = join(folder, f".backup-{uuid4().hex}.tmp") if existing else None
        try:
            self.client.storbinary(f"STOR {temporary}", BytesIO(data))
            if backup:
                self.client.rename(path, backup)
            self.client.rename(temporary, path)
        except Exception:
            if backup:
                with suppress(Error, OSError, EOFError):
                    self.client.rename(backup, path)
            with suppress(Error, OSError, EOFError):
                self.client.delete(temporary)
            raise
        if backup:
            with suppress(Error, OSError, EOFError):
                self.client.delete(backup)


@contextmanager
def open_source(settings=None):
    settings = settings or get_settings()
    if not enabled(settings) or not settings.resume_ftp_user or not settings.resume_ftp_password:
        raise CatalogError("FTP 服务尚未配置")
    if any(char in settings.resume_ftp_root for char in "\r\n"):
        raise CatalogError("FTP 根目录配置无效")
    try:
        zone = ZoneInfo(settings.resume_ftp_timezone)
    except (ZoneInfoNotFoundError, ValueError):
        raise CatalogError("FTP 服务器时区配置无效") from None
    source = FtpSource(_connect_client(settings), zone, settings)
    try:
        yield source
    finally:
        # 重连后 client 已更换，退出时关闭的是当前持有的连接
        with suppress(Exception):
            source.client.quit()
