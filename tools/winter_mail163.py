"""Open a confirmation for an existing winter-internship email draft."""
import ctypes
from datetime import datetime, timedelta, timezone
from email import policy
from email.parser import BytesParser
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile
from urllib.parse import unquote, urlsplit
import webbrowser


PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "src"))
from psm.review_config import BINDINGS

RESUMES = BINDINGS["resumes_dir"]


def configured_page(project=PROJECT):
    path = project / "config/local.winter.json"
    if not path.is_file():
        path = project / "config/winter.example.json"
    page = project / json.loads(path.read_text(encoding="utf-8-sig"))["page"]
    if page.suffix.lower() != ".html":
        raise ValueError("请核对实习审核页路径")
    return page.resolve()


PAGE = configured_page()
MAIL_APP = Path(os.environ["LOCALAPPDATA"]) / "CodexMail163"
MAILBOX = "https://mail.163.com/"
JOB_ID = r"(?:PSMWIN[1-9]\d{0,9}|JOB-(?:0[1-9]|[1-9]\d{1,9}))"
URI = re.compile(rf"psm-mail163://(send|draft)/({JOB_ID})/([a-f0-9]{{24}}|[a-f0-9]{{64}})/?")
NO_MAIL = re.compile(r"已(?:暂停收件|停止收件|停止招聘|截止)")
BEIJING = timezone(timedelta(hours=8))
RECEIPT_FILE = "winter-mail-receipts.js"
RECEIPT_PREFIX = "psmWinterMailReceipts("


def page_data(html, data_id):
    return json.loads(html.split(f'<script type="application/json" id="{data_id}">', 1)[1]
                      .split("</script>", 1)[0])


def load_packet(url):
    match = URI.fullmatch(url)
    if not match:
        raise ValueError("无效的审核页邮件入口。")
    action, job_id, fingerprint = match.groups()
    html = PAGE.read_text(encoding="utf-8")
    if job_id.startswith("JOB-"):
        number = int(job_id.split("-")[1])
        row = next((r for r in page_data(html, "payload") if r["idx"] == number), None)
        sent = json.loads(re.search(r"^const sentLog=(\{[^\n]*?\}),reviewLog=", html, re.M)[1])
        if (not row or row["rev"] != fingerprint or not row.get("to") or row.get("manualChannel")
                or str(number) in sent or NO_MAIL.search(row.get("jd", {}).get("status") or "")):
            raise ValueError("岗位已发送、暂停收件或草稿已变化。请刷新后核对。")
        return action, job_id, row

    packets = json.loads(re.search(r"^const applicationPacks=(.*);$", html, re.M)[1])
    row = next((r for r in page_data(html, "winter-psm") if r["idx"] == job_id), None)
    packet = packets.get(job_id)
    if (not row or not packet or not packet.get("to") or not packet.get("eml")
            or row["channel"] != "email" or row["closed"] or row["fp"] != fingerprint
            or packet["fp"] != fingerprint or packet["key"] != row["key"]):
        raise ValueError("岗位或草稿已变化。请刷新审核页并重新核对。")
    if row["due"] and datetime.fromisoformat(row["due"]) <= datetime.now().astimezone():
        raise ValueError("岗位已到所列截止时间。草稿仅供留档。")
    return action, job_id, packet


def build_item(packet, job_id, account, outbound, config):
    name, eml = packet["filename"], packet["eml"]
    if (not re.fullmatch(r'[^/\\:*?"<>|\x00-\x1f]+\.pdf', name, re.I)
            or not re.fullmatch(job_id.removeprefix("JOB-") + r'_[^/\\:*?"<>|\x00-\x1f]+\.eml', eml)):
        raise ValueError("草稿或附件名与本机投递包不符。")
    aliases = re.search(r"^const resumeAliases=(\{.*?\});$", PAGE.read_text(encoding="utf-8"), re.M | re.S)
    link = json.loads(aliases[1]).get(name) if aliases else None
    pdf = RESUMES / name
    if link:
        uri = urlsplit(link)
        if uri.scheme != "file" or uri.netloc or uri.query or uri.fragment:
            raise ValueError("简历附件必须来自本机简历库。")
        pdf = Path(unquote(uri.path).lstrip("/"))
    if pdf.name != name or not pdf.resolve().is_relative_to(RESUMES.resolve()):
        raise ValueError("简历附件必须来自本机简历库。")
    item, = outbound.prepare(account, [outbound.Outgoing(to=packet["to"],
        subject=packet["subject"], body=packet["body"], attachments=[str(pdf)])], config)
    path = PAGE.parent / "邮件草稿" / eml
    if path.is_symlink() or path.stat().st_size > 24 * 1024 * 1024:
        raise ValueError("本机邮件草稿无法核验。")
    msg = BytesParser(policy=policy.default).parsebytes(path.read_bytes())
    parts = list(msg.iter_attachments())
    body = msg.get_body(preferencelist=("plain",))
    expected = packet["sha"]
    if (len(msg.get_all("To", [])) != 1 or str(msg["To"]) != packet["to"]
            or len(msg.get_all("Subject", [])) != 1 or str(msg["Subject"]) != packet["subject"]
            or any(key in msg for key in ("Cc", "Bcc", "Resent-To", "Resent-Cc", "Resent-Bcc"))
            or body is None or body.get_content().replace("\r\n", "\n").removesuffix("\n") != item["body"]
            or len(parts) != 1 or parts[0].get_filename() != name
            or parts[0].get_content_type() != "application/pdf"
            or hashlib.sha256(parts[0].get_payload(decode=True)).hexdigest() != expected
            or item["attachments"][0]["sha256"] != expected):
        raise ValueError("页面、邮件草稿和简历附件内容不一致，请重新核对。")
    return item


def read_receipts():
    path = PAGE.with_name(RECEIPT_FILE)
    if not path.exists():
        return {}
    text = path.read_text(encoding="ascii").strip()
    if not text.startswith(RECEIPT_PREFIX) or not text.endswith(");"):
        raise ValueError("本机回执文件无法核验。")
    records = json.loads(text[len(RECEIPT_PREFIX):-2])
    if not isinstance(records, dict) or any(not re.fullmatch(JOB_ID, key)
            or not isinstance(row, dict) or not re.fullmatch(r"[a-f0-9]{32}", row.get("draft", ""))
            or not isinstance(row.get("since"), str) for key, row in records.items()):
        raise ValueError("本机回执文件格式有误。")
    return records


def write_receipts(records):
    path = PAGE.with_name(RECEIPT_FILE)
    text = RECEIPT_PREFIX + json.dumps(records, sort_keys=True, separators=(",", ":")) + ");\n"
    with NamedTemporaryFile(dir=PAGE.parent, prefix=".winter-mail-", delete=False) as tmp:
        temp_path = Path(tmp.name)
    try:
        temp_path.write_text(text, encoding="ascii")
        os.replace(temp_path, path)
    finally:
        temp_path.unlink(missing_ok=True)


def reconcile_receipts(history, account, records):
    pending = {r["draft"]: key for key, r in records.items() if not r.get("sentAt")}
    if not pending:
        return {}
    since = min(records[key]["since"] for key in pending.values())
    deliveries = {r["draft_id"]: r for r in history.get_history(account, since=since, limit=2000)
                  if r["draft_id"] in pending}
    changed = False
    for draft, received in deliveries.items():
        key = pending[draft]
        if received["status"] == "sent":
            sent_at = datetime.fromisoformat(received["sent_at"]).astimezone(BEIJING)
            records[key]["sentAt"] = sent_at.strftime("%Y-%m-%d %H:%M:%S")
            changed = True
        elif received["status"] in ("failed", "cancelled"):
            del records[key]
            changed = True
    if changed:
        write_receipts(records)
    return {pending[draft]: r["status"] for draft, r in deliveries.items()}


def notify(message):
    ctypes.windll.user32.MessageBoxW(None, message, "逐封审核 · 163 邮箱", 0x40000)


def run(url, check):
    # Reuse the installed mail app, including its confirmation and delivery ledger.
    sys.path.insert(0, str(MAIL_APP))
    from credentials import Credentials, load_credentials
    import outbound

    action, job_id, packet = load_packet(url)
    config = outbound.settings()
    account = Credentials("preview@163.com", "test", allow_send=action == "send") if check else load_credentials()
    if account is None:
        raise ValueError("请先在本机配置 163 邮箱。也可下载原邮件草稿。")
    item = build_item(packet, job_id, account, outbound, config)
    if check:
        msg = outbound.materialize(account, item, draft=action == "draft")
        assert str(msg["To"]) == packet["to"] and str(msg["Subject"]) == packet["subject"]
        attachments = list(msg.iter_attachments())
        assert len(attachments) == 1 and attachments[0].get_filename() == packet["filename"]
        assert hashlib.sha256(attachments[0].get_payload(decode=True)).hexdigest() == packet["sha"]
        print(f"{job_id}: recipient, subject, body and PDF verified. No mailbox operation.")
        return

    if action == "send":
        if not account.allow_send:
            raise ValueError("163 邮箱发信已关闭。原邮件草稿仍可下载。")
        records = read_receipts()
        statuses = reconcile_receipts(outbound.history, account, records)
        if records.get(job_id, {}).get("sentAt"):
            raise ValueError("此岗位已有成功回执。请回审核页查看发送时间。")
        if statuses.get(job_id) in ("reserved", "sending", "unknown"):
            raise ValueError("此岗位有待核实的发送记录。请核对本机记录和 163 邮箱。")
        draft_id = outbound.history.save_draft(account, [item])
        records[job_id] = {"draft": draft_id, "since": datetime.now(BEIJING).isoformat(timespec="seconds")}
        write_receipts(records)
        result = outbound.dispatch(account, [], draft_id=draft_id, confirm_send=True)
        if result["status"] == "cancelled":
            del records[job_id]
            write_receipts(records)
            return
        if result["status"] == "sent" and result["sent_count"] == 1:
            try:
                reconcile_receipts(outbound.history, account, records)
                if not records[job_id].get("sentAt"):
                    raise ValueError("missing receipt")
            except Exception:
                notify(f"{job_id} 已由 163 接收，本机已记发信记录。审核页回填待同步，请勿重复发送。")
                return
            notify(f"{job_id} 已由 163 接收。审核页会显示「已发送」和发送时间。")
            return
        delivery, = result.get("results") or [{}]
        if delivery.get("status") == "unknown":
            raise ValueError("发送结果尚未确认。请先核对本机发信记录和 163 邮箱，勿重复发送。")
        del records[job_id]
        write_receipts(records)
        raise ValueError(delivery.get("error") or result.get("error") or "邮件发送未完成，请查看本机发信记录。")

    # Links in an older, already-open page still only save a mailbox draft.
    if not outbound.confirm_locally(account, [item], config, action="upload_draft"):
        return
    if load_packet(url) != (action, job_id, packet):
        raise ValueError("核对时草稿发生了变化。请刷新后重新核对。")
    outbound.ensure_current(account, config)
    outbound.upload_draft(account, item)
    notify("草稿已保存到 163 邮箱。请到草稿箱按主题打开，核对后由你点击发送。")
    webbrowser.open(MAILBOX, new=2)


def sync_receipts():
    sys.path.insert(0, str(MAIL_APP))
    from credentials import load_credentials
    import history

    account = load_credentials()
    if account is None:
        raise ValueError("请先在本机配置 163 邮箱。")
    records = read_receipts()
    reconcile_receipts(history, account, records)
    if not PAGE.with_name(RECEIPT_FILE).exists():
        write_receipts(records)
    print(f"{sum(bool(r.get('sentAt')) for r in records.values())} confirmed receipts")


def main(args):
    check = len(args) == 2 and args[0] == "--check"
    try:
        if check:
            run(args[1], True)
        elif len(args) == 1:
            # Prevent two confirmation windows from overlapping on a double click.
            import win32event

            mutex = win32event.CreateMutex(None, False, r"Local\PSMWinterMail163")
            result = win32event.WaitForSingleObject(mutex, 0)
            try:
                if result in (win32event.WAIT_OBJECT_0, win32event.WAIT_ABANDONED):
                    try:
                        if args[0] == "--sync-receipts":
                            sync_receipts()
                        else:
                            run(args[0], False)
                    finally:
                        win32event.ReleaseMutex(mutex)
            finally:
                mutex.Close()
        else:
            raise ValueError("无效的审核页入口。")
    except ValueError as exc:
        if check:
            print(str(exc))
        else:
            notify(str(exc))
        return 1
    except Exception:
        message = "流程未完成。若已在弹窗确认，请先核对本机记录和 163 邮箱，勿重复操作。"
        if check:
            print(message)
        else:
            notify(message)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
