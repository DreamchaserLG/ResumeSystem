"""将绑定到原件的 134 结构化字段用于版本发布。"""
from datetime import date
import hashlib
import re

from sqlalchemy import text

from app.core.extraction import CONTACT, UNKNOWN_NAMES, degree_value, masked, norm
from app.parsing.watermark import has_export_watermark

EMPTY = {"", "-", "null", "none", "unknown", "无", "暂无", "未填写", "未知"}


def usable(value):
    if not isinstance(value, str):
        return None
    value = value.strip()
    if norm(value) in EMPTY or len(value) > 240 or "\n" in value or has_export_watermark(value):
        return None
    return value


def usable_name(value):
    name = usable(value)
    if not name or len(name) > 120 or norm(name) in UNKNOWN_NAMES or masked(name) != name:
        return None
    return None if re.search(r"先生$|女士$|同学$|待确认|求职者|[\d*＊\r]", name) else name


def period(value):
    if not isinstance(value, str):
        return None
    match = re.fullmatch(r"(\d{4})[-./年](\d{1,2})(?:[-./月]\d{1,2}日?)?月?", value.strip())
    if match:
        try:
            return date(int(match[1]), int(match[2]), 1)
        except ValueError:
            return None
    return None


def fingerprint(value):
    return re.sub(r"[\s（）()·.,，、_-]", "", norm(value))


def dates(row):
    start, end = period(row.get("startDate")), period(row.get("endDate"))
    if start and end and start > end:
        return {}
    result = {}
    if start:
        result.update(start_date=start, start_period_raw=start.strftime("%Y-%m"))
    if end:
        result.update(end_date=end, end_period_raw=end.strftime("%Y-%m"))
    return result


def clear_evidence(connection, version, record, keys):
    params = {"v": version, "r": record, "keys": keys}
    for table in ("resume_evidence_link", "resume_record_source", "resume_field_issue"):
        connection.execute(text(f"""
            DELETE FROM {table} WHERE version_id=:v AND record_no=:r AND field_key=ANY(:keys)
        """), params)


def apply_verified_fields(connection, version):
    source = connection.execute(text("""
        SELECT m.fields,m.source_resume_id
        FROM resume_version v JOIN resume_document d ON d.id=v.document_id
        JOIN moka_verified_fields m ON m.document_id=d.id AND m.sha256=d.sha256
        WHERE v.id=:version
    """), {"version": version}).one_or_none()
    if source is None:
        return
    params = {"v": version, "source": source.source_resume_id}
    next_record = connection.execute(text(
        "SELECT coalesce(max(record_no),0) FROM resume_record WHERE version_id=:v"
    ), params).scalar_one()

    def write(kind, record, values, keys, identity):
        nonlocal next_record
        table = f"resume_{kind}"
        if record is None:
            next_record += 1
            record = next_record
            anchor = hashlib.sha256(f"moka:{source.source_resume_id}:{kind}:{identity}".encode()).hexdigest()
            connection.execute(text("""
                INSERT INTO resume_record(version_id,record_no,kind,review_anchor)
                VALUES(:v,:r,:kind,:anchor)
            """), {**params, "r": record, "kind": kind, "anchor": anchor})
            connection.execute(text(
                f"INSERT INTO {table}(version_id,record_no,{','.join(values)}) "
                f"VALUES(:v,:r,{','.join(':'+key for key in values)})"
            ), {**params, **values, "r": record})
        else:
            update = ",".join(f"{key}=:{key}" for key in values)
            connection.execute(text(f"UPDATE {table} SET {update} WHERE version_id=:v AND record_no=:r"),
                               {**params, **values, "r": record})
        connection.execute(text("""
            UPDATE resume_record SET moka_source_id=:source,moka_source_fields=:keys
            WHERE version_id=:v AND record_no=:r
        """), {**params, "r": record, "keys": keys})
        clear_evidence(connection, version, record, keys)

    fields = source.fields
    if name := usable_name(fields.get("name")):
        record = connection.execute(text("SELECT record_no FROM resume_profile WHERE version_id=:v"), params).scalar_one_or_none()
        write("profile", record, {"name": name}, ["profile.name"], "name")
    for key in ("phone", "email"):
        value = usable(fields.get(key))
        if key == "phone" and value:
            value = re.sub(r"[^0-9]", "", value).removeprefix("86") if len(re.sub(r"[^0-9]", "", value)) == 13 else value
        if not value or not CONTACT[key].fullmatch(value):
            continue
        records = connection.execute(text(
            "SELECT record_no FROM resume_contact WHERE version_id=:v AND type=:kind ORDER BY record_no"
        ), {**params, "kind": key}).scalars().all()
        if len(records) <= 1:
            write("contact", records[0] if records else None, {"type": key, "value": value}, [f"contact.{key}"], key)

    for kind, identity, rawkey in (("education", "school_raw", "school"), ("work", "company", "company")):
        originals = connection.execute(text(
            f"SELECT * FROM resume_{kind} WHERE version_id=:v ORDER BY record_no"
        ), params).mappings().all()
        candidates = fields.get(kind, [])
        used, seen = set(), set()
        for item in candidates:
            label = usable(item.get(rawkey))
            if not label:
                continue
            provided = dates(item)
            signature = (fingerprint(label), provided.get("start_date"), provided.get("end_date"))
            if signature in seen:
                continue
            seen.add(signature)
            matches = [r for r in originals if fingerprint(r[identity]) == signature[0] and r["record_no"] not in used]
            same_period = [
                r for r in matches if any(r[k] and provided.get(k) and r[k].strftime("%Y-%m") == provided[k].strftime("%Y-%m")
                                          for k in ("start_date", "end_date"))
            ]
            if same_period:
                matches = same_period
            elif provided:
                matches = [r for r in matches if not any(r[k] and provided.get(k) for k in ("start_date", "end_date"))]
            if len(matches) > 1:
                continue
            original = matches[0] if matches else None
            record = original["record_no"] if original else None
            values = {identity: label}
            if kind == "education":
                degree = degree_value(usable(item.get("degree")) or "")
                major = usable(item.get("major"))
                if degree:
                    values["degree_level"] = degree
                if major:
                    values["major"] = major
                if not original:
                    values["school_id"] = connection.execute(text("""
                        SELECT id FROM school WHERE lower(canonical_name)=:label
                        UNION SELECT school_id FROM school_alias WHERE alias_normalized=:label
                        LIMIT 2
                    """), {"label": norm(label)}).scalars().all()
                    values["school_id"] = values["school_id"][0] if len(values["school_id"]) == 1 else None
            else:
                if title := usable(item.get("position")):
                    values["title"] = title
                if "end_date" in provided:
                    values["is_current"] = False
                elif isinstance(item.get("endDate"), str) and norm(item["endDate"]) in {"至今", "present", "current"}:
                    provided.update(end_date=None, end_period_raw="至今")
                    values["is_current"] = True
            start = provided.get("start_date", original["start_date"] if original else None)
            end = provided.get("end_date", original["end_date"] if original else None)
            if start and end and start > end:
                provided = {}
                values.pop("is_current", None)
            keys = [f"{kind}.{key}" for key in values if key not in {"school_id", "is_current"}]
            if provided:
                keys.append(f"{kind}.period")
            write(kind, record, {**values, **provided}, keys, signature)
            if record:
                used.add(record)
