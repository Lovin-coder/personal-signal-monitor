"""Offline contact packets. No credentials, network calls, mailbox access or sending.

Run from the project root with src on PYTHONPATH. 'demo' creates a synthetic
manifest. 'build FILE' accepts the same JSON array with paths relative to FILE.
The input is a locally curated manifest. Only a human should set verified=true.
"""

import argparse
from collections import Counter
from hashlib import sha256
from html import escape
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit


PAGE = "先打开_逐封审核.html"
KINDS = {"internship": "实习", "phd": "申博", "campus": "秋招"}
CHANNELS = {"email": "邮件联系", "dm": "私信联系", "portal": "仅网申"}
CHOICES = {"pending": "待审核", "select": "已选", "hold": "暂缓"}
MAX_SIZE = 15 * 1024 * 1024


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n"


def _digest(value):
    return sha256(_json(value).encode()).hexdigest()


def _write(path, content):
    data = content.encode() if isinstance(content, str) else content
    if path.exists() and path.read_bytes() == data:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        tmp = Path(temp.name)
        temp.write(data)
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _public(url):
    if not url:
        return ""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None:
        raise ValueError("来源与入口请填公开 http(s) 链接")
    if parts.hostname == "xiaohongshu.com" or parts.hostname.endswith(".xiaohongshu.com"):
        return parts._replace(query="", fragment="").geturl()
    if re.search(r"(?:token|signature|api_key|password)=", url, re.I):
        raise ValueError("请先移除链接中的访问凭证")
    return url


def _files(names, folder):
    if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
        raise ValueError("attachments 应为 PDF 路径数组")
    result = {}
    remaining = MAX_SIZE
    for name in names:
        if name.replace("\\", "/").startswith("//") or "://" in name:
            raise ValueError("只接受本机 PDF")
        path = (folder / name).resolve(strict=True)
        if path.suffix.lower() != ".pdf" or not path.is_file() or str(path) in result:
            raise ValueError("请检查 PDF 文件或重复附件")
        remaining -= path.stat().st_size
        if remaining < 0:
            raise ValueError("单封附件合计超过 15 MiB")
        data = path.read_bytes()
        if not data.startswith(b"%PDF-"):
            raise ValueError("附件没有 PDF 文件头")
        result[str(path)] = sha256(data).hexdigest()
    return result


def _items(manifest):
    rows = _read(manifest)
    if not isinstance(rows, list):
        raise ValueError("清单应为 JSON 数组")
    items = {}
    for row in rows:
        required = ("id", "kind", "organization", "role", "source", "channel")
        if not isinstance(row, dict) or any(not isinstance(row.get(k), str) or not row[k].strip() for k in required):
            raise ValueError("缺少必填字段 " + ", ".join(required))
        key, channel = row["id"], row["channel"]
        if not re.fullmatch(r"[\w][\w.-]{0,95}", key) or key in items:
            raise ValueError("id 应唯一且只能使用文字、数字、下划线、点、连字符")
        if channel not in CHANNELS or row["kind"] not in KINDS:
            raise ValueError(f"{key} 的 kind 或 channel 不支持")
        values = {k: row.get(k, "") for k in ("to", "subject", "body", "apply_url")}
        if not all(isinstance(s, str) for s in values.values()) or type(row.get("verified", False)) is not bool:
            raise ValueError(f"{key} 请检查文字与 verified 布尔值")
        to, subject, body = values["to"].strip(), values["subject"], values["body"]
        if any(c in to + subject for c in "\r\n\x00"):
            raise ValueError(f"{key} 收件人与主题必须单行")
        apply_url = _public(values["apply_url"])
        if channel == "portal" and not apply_url:
            raise ValueError(f"{key} 仅网申时请提供 apply_url")
        if channel in ("email", "dm") and not body.strip():
            raise ValueError(f"{key} 缺少邮件正文或私信")
        if channel == "email" and not subject.strip():
            raise ValueError(f"{key} 缺少邮件主题")
        files = _files(row.get("attachments", []), manifest.parent)
        address_ok = bool(re.fullmatch(r"[\w.+%-]+@[\w-]+(?:\.[\w-]+)+", to))
        payload = dict(channel=channel, to=to, subject=subject, body=body, files=files)
        item = dict(payload, kind=row["kind"], organization=row["organization"],
                    role=row["role"], source=_public(row["source"]), apply_url=apply_url,
                    verified=row.get("verified", False) and (address_ok if channel == "email" else bool(to)))
        # A new target or a change in verification cannot inherit an earlier review.
        items[key] = dict(item, fingerprint=_digest([
            payload, list(files), item["kind"], item["organization"], item["role"], item["verified"]
        ]))
    return items


def _page(items, reviews, out):
    receivers = Counter(r["to"].casefold() for r in items.values() if r["channel"] == "email" and r["to"])
    html = ["""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="referrer" content="no-referrer"><title>联系包 · 逐封审核</title>
<style>body{max-width:860px;margin:3em auto;padding:0 1rem;background:#f3f6fa;color:#14283b;font:16px/1.7 sans-serif}
article{border:1px solid #ccd8de;border-radius:12px;padding:1.3em;margin:1.5em 0;background:white;overflow-wrap:anywhere}
pre{white-space:pre-wrap;background:#f4f6fa;padding:1em;font:inherit}strong{color:#a13719}a{color:#07596a}
select,input,button{font:inherit;padding:.3em}button{background:#07596a;color:white;border:0;border-radius:6px}
input{width:64%}small{color:#4a6075}</style><body><h1>逐封审核</h1>
<p>这里只记录本机选择，不授权发送，也不代表已投递。请核对岗位、邮箱、来源与 PDF。
选择后下载变更并导入，才会保存。修改收件人、正文、主题或附件后，请重建并复核。</p>"""]
    html.append(f"<p>本批 {len(items)} 项 · 已选 {sum(reviews[k]['status']=='select' for k in items)} 项</p>")
    for key, r in items.items():
        decision = reviews[key]
        h = {k: escape(v) for k, v in r.items() if isinstance(v, str)}
        html.append(f'<article data-id="{key}" data-base="{_digest(decision)}">'
                    f'<small>{key} · {KINDS[r["kind"]]} · {CHANNELS[r["channel"]]}</small>'
                    f'<h2>{h["organization"]} · {h["role"]}</h2><a href="{h["source"]}" target="_blank" rel="noreferrer">查看来源</a>')
        if h["apply_url"]:
            html.append(f' · <a href="{h["apply_url"]}" target="_blank" rel="noreferrer">另行网申</a>（由本人提交）')
        if r["channel"] != "portal":
            html.append(f'<p>联系对象　{h["to"] or "未提供"}　')
            html.append("已标注核验" if r["verified"] else "<strong>联系方式待核验，暂不导出</strong>")
            if r["channel"] == "email" and r["to"] and receivers[r["to"].casefold()] > 1:
                html.append("　<strong>同一邮箱涉及多个岗位，请核对有无重复联系</strong>")
            if r["channel"] == "email" and not r["files"]:
                html.append("　<strong>无附件，请核对是否需要简历</strong>")
            html.append(f'</p><b>{h["subject"]}</b><pre>{h["body"]}</pre>')
        for path, digest in r["files"].items():
            html.append(f'<p><a href="{escape(Path(path).as_uri())}" target="_blank" rel="noreferrer">{escape(Path(path).name)}</a>'
                        f'<br><small>SHA-256　{digest}</small></p>')
        if decision["changed"]:
            html.append("<p><strong>内容已变更，旧选择失效，请重新审核。</strong></p>")
        html.append("<label>选择 <select>")
        for status, label in CHOICES.items():
            selected = " selected" if decision["status"] == status else ""
            html.append(f'<option value="{status}"{selected}>{label}</option>')
        html.append(f'</select></label> <label>备注 <input value="{escape(decision["note"])}"></label></article>')
    html.append(f'<button id="save">下载本次审核变更</button><pre>python run_psm.py outreach import-reviews "下载的文件路径" --out "{escape(str(out))}"</pre>')
    html.append("""<script>
document.querySelector('#save').onclick=()=>{
  const updates=[];
  for (const card of document.querySelectorAll('article')){
    const pick=card.querySelector('select'), note=card.querySelector('input');
    if(!pick.selectedOptions[0].defaultSelected || note.value!==note.defaultValue)
      updates.push({...card.dataset,status:pick.value,note:note.value});
  }
  if(!updates.length){alert('没有新变更');return;}
  const a=document.createElement('a');
  a.href=URL.createObjectURL(new Blob([JSON.stringify(updates)],{type:'application/json'}));
  a.download='reviews.json';a.click();
};</script></body></html>""")
    return "\n".join(html)


def _demo(out):
    manifest = out / "targets.json"
    if manifest.exists():
        return manifest
    sample = out / "sample.pdf"
    if sample.exists():
        raise ValueError("示例附件名已占用，请换用空目录")
    content = b"BT /F1 15 Tf 30 120 Td (DEMO ONLY - NO REAL RESUME) Tj ET\n"
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 400 200] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
               b"<< /Length %d >>\nstream\n" % len(content) + content + b"endstream"]
    pdf, xref = b"%PDF-1.4\n", b"xref\n0 6\n0000000000 65535 f \n"
    for n, obj in enumerate(objects, 1):
        xref += b"%010d 00000 n \n" % len(pdf)
        pdf += b"%d 0 obj\n" % n + obj + b"\nendobj\n"
    _write(sample, pdf + xref + b"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % len(pdf))
    common = dict(kind="internship", channel="email", organization="示例研究院",
                  source="https://example.org/jobs", attachments=["sample.pdf"], to="jobs@example.org")
    _write(manifest, _json([
        dict(common, id="intern-1", role="研发实习", subject="研发实习申请｜示例同学", verified=True,
             body="您好！我是示例同学，想申请研发实习。请问目前还在招吗？\n简历见附件，感谢查阅！"),
        dict(common, id="intern-2", role="测试实习", subject="测试实习申请｜示例同学",
             body="您好！请问测试实习岗位是否还开放申请？简历见附件。"),
        dict(common, id="phd-1", kind="phd", role="博士招生咨询", to="advisor@example.org",
             subject="博士招生咨询｜示例同学", body="老师您好！请问您下一年度是否招收博士生？简历随信附上。"),
        dict(common, id="dm-1", role="算法实习", channel="dm", to="示例招聘方",
             body="您好！请问算法实习目前还开放吗？方便告知正式申请入口吗？", attachments=[]),
        dict(common, id="campus-1", kind="campus", channel="portal", role="软件开发", to="",
             apply_url="https://example.org/apply"),
    ]))
    return manifest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="command", required=True)
    for name in ("demo", "build", "review", "import-reviews", "export"):
        sub = subs.add_parser(name)
        sub.add_argument("--out", type=Path, default=Path("runtime") / ("outreach-demo" if name == "demo" else "outreach"))
        if name in ("build", "import-reviews"):
            sub.add_argument("file", type=Path)
        elif name == "review":
            sub.add_argument("id")
            sub.add_argument("status", choices=CHOICES)
            sub.add_argument("--note")
    args = parser.parse_args(argv)
    out = args.out.resolve()
    statefile = out / "state.json"
    exportfile = out / "draft-params.json"
    try:
        state = _read(statefile) if statefile.exists() else {"reviews": {}}
        if args.command == "demo":
            if "manifest" in state and state["manifest"] != str(out / "targets.json"):
                raise ValueError("演示与其他批次请分开保存")
            manifest = _demo(out)
        elif args.command == "build":
            manifest = args.file.resolve()
        else:
            if "manifest" not in state:
                raise ValueError("请先 build 清单，或指定正确的 --out 目录")
            manifest = Path(state["manifest"])
        if manifest in (statefile, exportfile, out / PAGE):
            raise ValueError("输入文件与生成文件冲突")
        items = _items(manifest)
        reviews = state["reviews"]
        stale = set()
        for key, row in items.items():
            old = reviews.get(key, {})
            if old.get("fingerprint") != row["fingerprint"]:
                stale.add(key)
                reviews[key] = dict(status="pending", note=old.get("note", ""),
                                    fingerprint=row["fingerprint"], changed=bool(old))
        updates = []
        if args.command == "review":
            if args.id not in items or args.id in stale:
                raise ValueError("条目不存在或内容已改变，请重新 build 后审核")
            prior = reviews[args.id]
            updates = [dict(id=args.id, status=args.status, base=_digest(prior),
                            note=args.note if args.note is not None else prior["note"])]
        elif args.command == "import-reviews":
            updates = _read(args.file)
            if not isinstance(updates, list):
                raise ValueError("审核文件格式错误")
        for update in updates:
            if not isinstance(update, dict) or not isinstance(update.get("id"), str):
                raise ValueError("审核条目格式错误")
            key = update["id"]
            if key not in items or update.get("base") != _digest(reviews[key]) or key in stale:
                raise ValueError("审核页已过期，请重新 build 后审核")
            if update.get("status") not in CHOICES or not isinstance(update.get("note"), str):
                raise ValueError("审核选择或备注格式错误")
            reviews[key].update(status=update["status"], note=update["note"], changed=False)
        page = _page(items, reviews, out)
        drafts = {key: dict(to=r["to"], subject=r["subject"], body=r["body"],
                            attachments=list(r["files"]), save_to_mailbox=False)
                  for key, r in items.items() if r["channel"] == "email" and r["verified"]
                  and reviews[key]["status"] == "select"}
        # Keep unrelated exports intact. A fresh selection requires explicit export.
        if exportfile.exists() and args.command != "export":
            previous = _read(exportfile)
            if not isinstance(previous, dict):
                raise ValueError("已有导出文件格式错误，请核对目录")
            _write(exportfile, _json({k: v for k, v in drafts.items() if previous.get(k) == v}))
        _write(statefile, _json(dict(manifest=str(manifest), reviews=reviews)))
        _write(out / PAGE, page)
        if args.command == "export":
            _write(exportfile, _json(drafts))
            print(f"{len(drafts)} 封本机草稿参数，未创建草稿或发送。使用前请重核附件摘要与地址。{exportfile}")
        else:
            print(out / PAGE)
        return 0
    except (ValueError, OSError, KeyError, TypeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
