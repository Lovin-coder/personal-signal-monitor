"""Open the installed 163 confirmation for a prepared job mail packet."""
import ctypes
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "runtime/岗位投递审核.html"
RECEIPTS = PAGE.with_name("job-mail-receipts.js")
RECEIPT_PREFIX = "readPsmJobMailReceipts("
URI = re.compile(r"psm-job-mail163://send/(JOB\d+)/([a-f0-9]{64})/?")
MAIL_APP = Path(os.environ["LOCALAPPDATA"]) / "CodexMail163"


def packet(url, page=PAGE, roots=None):
    from psm.job_mail import MANIFEST, verify_packet
    from psm.job_review import START

    match = URI.fullmatch(url)
    if not match:
        raise ValueError("未识别这条岗位确认入口。")
    job, token = match.groups()
    html = page.read_text("utf-8")
    jobs = json.loads(html.split(START, 1)[1].split("</script>", 1)[0])
    row = next((r for r in jobs if r["idx"] == job), None)
    if not row or row["revision"] == "recruitment_closed":
        raise ValueError("该岗位已无当前邮件投递入口。")
    if row["due"] and datetime.fromisoformat(row["due"]) <= datetime.now(timezone.utc):
        raise ValueError("该岗位已过记录截止，请核对最新公告。")
    local = json.loads(page.with_name(MANIFEST).read_text("utf-8-sig"))
    prepared = verify_packet(row, local[job], **({"roots":roots} if roots else {}))
    marker = '<script type="application/json" id="job-mail">'
    rendered = json.loads(html.split(marker, 1)[1].split("</script>", 1)[0])
    if prepared["token"] != token or rendered["packets"].get(job) != prepared:
        raise ValueError("邮件版本或附件有变动，请重新生成页面并核对。")
    return job, prepared


def read_receipts():
    if not RECEIPTS.exists():
        return {}
    payload = RECEIPTS.read_text("ascii").strip()
    if not payload.startswith(RECEIPT_PREFIX) or not payload.endswith(");"):
        raise ValueError("岗位本机回执文件格式不符。")
    data = json.loads(payload[len(RECEIPT_PREFIX):-2])
    if not isinstance(data, dict):
        raise ValueError("岗位本机回执文件格式不符。")
    return data


def save_receipts(records):
    text = RECEIPT_PREFIX + json.dumps(records, separators=(",", ":")) + ");\n"
    with NamedTemporaryFile(dir=RECEIPTS.parent, delete=False) as f:
        temporary = Path(f.name)
        f.write(text.encode("ascii"))
    try:
        temporary.replace(RECEIPTS)
    finally:
        temporary.unlink(missing_ok=True)


def reconcile(outbound, account, records, job, recipient):
    pending = records.get(job)
    if not pending or pending.get("sentAt"):
        return
    history = outbound.history.get_history(account, recipient=recipient, limit=100)
    entry = next((r for r in history if r["draft_id"] == pending["draft"]), None)
    if not entry:
        return
    status = entry["status"]
    if status == "sent":
        at = datetime.fromisoformat(entry["sent_at"].replace("Z","+00:00"))
        pending["sentAt"] = at.astimezone(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")
        save_receipts(records)
    if status in ("unknown","sending","reserved"):
        raise ValueError("上次发送结果待核，请先查看本机 163 发信记录。")


def notify(text):
    ctypes.windll.user32.MessageBoxW(None, text, "岗位审核 · 163 邮箱", 0x40000)


def run(url):
    sys.path.insert(0, str(ROOT / "src"))
    sys.path.insert(0, str(MAIL_APP))
    from credentials import load_credentials
    import outbound

    job, draft = packet(url)
    account = load_credentials()
    if account is None or not account.allow_send:
        raise ValueError("本机 163 发信尚未启用。")
    records = read_receipts()
    reconcile(outbound, account, records, job, draft["to"])
    if records.get(job, {}).get("sentAt"):
        raise ValueError("此岗位已有成功回执。")
    request = outbound.Outgoing(to=draft["to"], cc=draft["cc"], subject=draft["subject"],
                                body=draft["body"], attachments=[p["path"] for p in draft["files"]])
    item, = outbound.prepare(account, [request], outbound.settings())
    if any(a["sha256"] != b["sha"] for a, b in zip(item["attachments"], draft["files"], strict=True)):
        raise ValueError("文件发生变化，请重新核对附件。")
    draft_id = outbound.history.save_draft(account, [item])
    records[job] = {"draft": draft_id}
    save_receipts(records)
    result = outbound.dispatch(account, [], draft_id=draft_id, confirm_send=True)
    if result["status"] == "sent" and result["sent_count"] == 1:
        try:
            reconcile(outbound, account, records, job, draft["to"])
            if not records[job].get("sentAt"):
                raise ValueError("no receipt")
        except Exception:
            notify(f"{job} 已由 163 接受，请查看本机发送记录。")
            return
        notify(f"{job} 已由 163 接受，审核页将显示发送时间。")
        return
    detail = (result.get("results") or [{}])[0]
    if detail.get("status") != "unknown":
        records.pop(job, None)
        save_receipts(records)
    if result["status"] == "cancelled":
        return
    raise ValueError(detail.get("error") or result.get("error") or "发送未完成，请核对本机发送记录。")


def main(args):
    import win32event

    if len(args) != 1:
        return 1
    mutex = win32event.CreateMutex(None, False, r"Local\PSMJobMail163")
    try:
        if win32event.WaitForSingleObject(mutex, 0) not in (
                win32event.WAIT_OBJECT_0, win32event.WAIT_ABANDONED):
            return 1
        try:
            run(args[0])
        finally:
            win32event.ReleaseMutex(mutex)
    except Exception as exc:
        mail_error = getattr(sys.modules.get("mailbox163"), "MailError", ValueError)
        notify(str(exc) if type(exc) in (ValueError, mail_error) else
               "无法完成本次操作。若已确认，请先核对本机 163 发信记录。")
        return 1
    finally:
        mutex.Close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
