"""Validate the local mail packets for jobs, independently of the public scan."""
from hashlib import sha256
import json
from pathlib import Path
import re

from .review_config import BINDINGS
from .winter_review import public_link


MATERIALS = BINDINGS["materials_dir"]
RESUMES = BINDINGS["resumes_dir"]
MAIL_ID = re.compile(r"JOB\d+")
ADDRESS = re.compile(r"[A-Za-z0-9_+%-]+(?:\.[A-Za-z0-9_+%-]+)*@"
                     r"(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}")
MANIFEST = "岗位邮件材料.json"
ATTACHMENT_TYPES = {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".jpg", ".jpeg", ".png", ".zip"}


def prepare_packets(page, rows, roots=(MATERIALS, RESUMES)):
    path = page.with_name(MANIFEST)
    if not path.is_file():
        return {}, {}
    entries = json.loads(path.read_text("utf-8-sig"))
    if not isinstance(entries, dict):
        raise ValueError("岗位邮件材料应以 JOB 编号为键")
    by_id = {r["idx"]: r for r in rows}
    packets, issues = {}, {}
    for job, item in entries.items():
        row = by_id.get(job)
        if not row:
            continue
        try:
            packets[job] = verify_packet(row, item, roots)
        except (TypeError, ValueError, KeyError, OSError) as exc:
            issues[job] = str(exc) if type(exc) is ValueError else "附件路径或邮件清单无法读取"
    return packets, issues


def verify_packet(row, item, roots=(MATERIALS, RESUMES)):
    if not isinstance(item, dict) or item.get("verified") is not True:
        raise ValueError("邮件提交要求与收件人待核对")
    if item.get("key") != row["key"] or item.get("fp") != row["fp"]:
        raise ValueError("岗位版本已更新，请重新核对邮件材料")
    if MAIL_ID.fullmatch(row["idx"]) is None or not public_link(item.get("source", "")):
        raise ValueError("缺少可核对的官方邮件投递来源")
    to, cc = item.get("to", ""), item.get("cc", "")
    if (not ADDRESS.fullmatch(to) or (cc and not ADDRESS.fullmatch(cc))
            or cc.casefold() == to.casefold()):
        raise ValueError("收件或抄送地址待核对")
    subject, body = item["subject"], item["body"]
    if not isinstance(subject, str) or not subject.strip() or len(subject) > 200 or any(ord(c) < 32 for c in subject):
        raise ValueError("邮件主题缺失或格式不符")
    if not isinstance(body, str) or not body.strip() or len(body) > 30000:
        raise ValueError("完整邮件正文待准备")
    paths = item.get("attachments", [])
    if not isinstance(paths, list) or not all(isinstance(x, str) and Path(x).is_absolute() for x in paths):
        raise ValueError("附件请引用本机资料库的绝对路径")
    if not paths and item.get("attachments_required") is not False:
        raise ValueError("所需邮件附件待准备")
    allowed = [r.resolve() for r in roots]
    files = {}
    remaining = 15 * 1024 * 1024
    for name in paths:
        resolved = Path(name).resolve(strict=True)
        if not any(resolved.is_relative_to(root) for root in allowed):
            raise ValueError("附件不在指定招聘材料或简历目录")
        if not resolved.is_file() or resolved.suffix.lower() not in ATTACHMENT_TYPES or str(resolved) in files:
            raise ValueError("请核对附件格式、文件或重复路径")
        with resolved.open("rb") as handle:
            data = handle.read(remaining + 1)
        remaining -= len(data)
        if not data or remaining < 0:
            raise ValueError("附件为空或合计超过 15 MiB")
        if resolved.suffix.lower() == ".pdf" and not data.startswith(b"%PDF-"):
            raise ValueError("附件无法识别为 PDF")
        files[str(resolved)] = sha256(data).hexdigest()
    if files != item.get("digests", {}):
        raise ValueError("附件自备齐后有变动，需重新核对摘要")
    packet = dict(to=to, cc=cc, subject=subject, body=body, source=public_link(item["source"]),
                  files=[dict(path=name, name=Path(name).name, uri=Path(name).as_uri(), sha=digest)
                         for name, digest in files.items()], fp=row["fp"])
    packet["token"] = sha256(json.dumps(packet, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    return packet
