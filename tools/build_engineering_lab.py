"""Rebuild the local learning view from the maintained Markdown and disposable replay."""
from argparse import ArgumentParser
from base64 import b64encode
from datetime import date
from hashlib import sha256
from html import escape
import json
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile
from urllib.parse import unquote, urlsplit

from markdown_it import MarkdownIt

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE / "examples"))
from decision_lab import run  # noqa: E402
from study_probe import run as study_run  # noqa: E402

DOC = BASE / "docs" / "工程研习与产品设计.md"
NOTES = DOC.with_name("PSM源码学习笔记.md")
OUTPUT = DOC.with_name("PSM工程研习.html")
TEMPLATE = Path(__file__).with_name("engineering_lab.html.in")
MD = MarkdownIt("commonmark", {"html": False}).enable("table")


def figure(match):
    # Only checked-in, named diagrams. Images are never loaded over the network.
    path = DOC.parent / match[1]
    if path.is_symlink() or path.resolve().parent != DOC.parent / "figures":
        raise ValueError("请核实配图位置")
    data = b64encode(path.read_bytes()).decode("ascii")
    return (f'<figure><img src="data:image/svg+xml;base64,{data}" alt="{match[2]}">'
            f'<figcaption>{match[2]}</figcaption></figure>')


def excerpt(path, start, stop, title):
    lines = (BASE / path).read_text(encoding="utf8").splitlines()
    first, = [i for i, line in enumerate(lines) if line.strip().startswith(start)]
    last = next(i for i in range(first + 1, len(lines)) if lines[i].strip().startswith(stop))
    if last - first > 40:
        raise ValueError(f"源码已变动，请复核 {path}")
    body = "\n".join(f"{i+1:>3}  {lines[i]}" for i in range(first, last))
    return (f'<details class="source"><summary>{escape(title)} · {path} L{first+1}–{last}</summary>'
            f'<pre tabindex="0"><code>{escape(body)}</code></pre></details>')


SNIPPETS = {
    "N01": [("src/psm/__main__.py","def main(", 'if __name__', "命令入口与动态分派")],
    "N02": [("tools/retrieve.js","const ticket=await rpc({op:'begin'", "const cost=usage", "工具桥在哪个分支真的外呼"),
            ("src/psm/retrieval.py","def key_for(", "def retry_delay(", "规范参数与请求键")],
    "N03": [("src/psm/retrieval.py","def delta(", "def acquire(", "同一评论，两套游标"),
            ("src/psm/signals.py","def delivery(", "def suppress(", "谁能领取，怎样确认回执")],
    "N04": [("src/psm/review_changes.py","def finish(", "def run(", "提交时重新读取快照")],
    "N05": [("src/psm/retrieval.py",'if op == "credit":', 'if op == "status":', "如何登记独立线索")],
    "N07": [("examples/study_probe.py","def coarse(", "def kv_probe(", "最小注意力计算")],
}


def html(text):
    rendered = MD.render(text)
    for ref in re.findall('href="([^"]+)"', rendered):
        target = urlsplit(ref)
        if target.scheme == "https" and target.hostname:
            continue
        local = (DOC.parent / unquote(target.path)).resolve()
        if target.scheme or target.netloc or not local.is_relative_to(BASE) or not local.is_file():
            raise ValueError("未验证的链接 " + ref)
    images = r'<p><img src="(figures/psm-(?:map|facts|lease|kv)\.svg)" alt="([^"]*)"\s*/?></p>'
    if "<img " in re.sub(images, "", rendered):
        raise ValueError("离线页面不加载外部图片")
    rendered = re.sub(images, figure, rendered)
    return (rendered.replace('<a href=', '<a rel="noreferrer noopener" target="_blank" href=')
            .replace("<table>", '<div class="wide" tabindex="0"><table>').replace("</table>", "</table></div>"))


def parse(md):
    cards = {}
    for block in re.split(r"(?m)^## ", md)[1:]:
        top, meta, body = block.split("\n", 2)
        ident, title = top.split(None, 1)
        if ident in cards or not re.fullmatch(r"[EPRN]\d{2,}", ident):
            raise ValueError("重复或无效的编号 " + ident)
        stamp, stage, topic = meta.removeprefix("> ").split(" | ")
        date.fromisoformat(stamp)
        parts = re.split(r"(?m)^### (.+)\n", body)
        if parts[0].strip() or len(set(parts[1::2])) != len(parts[1::2]):
            raise ValueError("小节格式或标题重复 " + ident)
        sections = dict(zip(parts[1::2], parts[2::2]))
        scenario = sections.pop("场景").strip()
        checks = re.findall(r"(?m)^- (.+)$", sections.pop("自测"))
        if not checks or not scenario:
            raise ValueError("缺少场景或自测 " + ident)
        card = dict(id=ident, title=title, date=stamp, status=stage, topic=topic, scene=html(scenario),
                    checks=checks, revision=sha256(block.strip().encode()).hexdigest()[:12])
        if ident.startswith("E"):
            q, choices, answer = sections.pop("预测").strip().split("\n\n")
            options = re.findall(r"(?m)^- (.+)$", choices)
            if len(options) != 3 or not re.fullmatch(r"答案 [ABC]", answer):
                raise ValueError("请检查预测题 " + ident)
            card.update(question=q, options=options, answer="ABC".index(answer[-1]))
        card["sections"] = [[heading, html(content)] for heading, content in sections.items()]
        cards[ident] = card
    if not {"E01", "E02", "E05", "E07", "E08", "P01", "P05", "R01", "R04",
            *(f"N{i:02}" for i in range(1, 10))} <= set(cards):
        raise ValueError("交互实验缺少对应主题")
    return cards


def render():
    notes = NOTES.read_text(encoding="utf-8")
    cards = parse(DOC.read_text(encoding="utf-8").rstrip() + "\n\n## " + notes.split("\n## ", 1)[1])
    for ident, snippets in SNIPPETS.items():
        cards[ident]["sections"].append(["展开源码，沿分支核对",
                                          "".join(excerpt(*item) for item in snippets)])
    bindings = BASE / "config/engineering-threads.local.json"
    if bindings.is_file():
        links = []
        for label, thread in json.loads(bindings.read_text(encoding="utf8")).items():
            if not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", thread):
                raise ValueError("研习会话编号格式错误")
            links.append(f'<a href="codex://threads/{thread}">{escape(label)}</a>')
        for ident in ("E02", "E03", "E05"):
            related = [f'<button data-jump="{key}">{key} {escape(cards[key]["title"])}</button>'
                       for key in ("E02", "E03", "E05") if key != ident]
            cards[ident]["sections"].append(["关联练习与讨论", '<div class="row">' +
                                            " ".join(related) + '</div><p>' + " · ".join(links) + '</p>'])
    data = json.dumps(dict(cards=cards, lab=run(), probes=study_run()), ensure_ascii=False,
                      separators=(",", ":")).replace("<", "\\u003c")
    view = TEMPLATE.read_text(encoding="utf8")
    if view.count("%%LAB%%") != 1:
        raise ValueError("页面数据插槽缺失或重复")
    return view.replace("%%LAB%%", data).encode("utf8")


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    data = render()
    if OUTPUT.is_symlink():
        sys.exit("请检查输出路径")
    if OUTPUT.is_file() and OUTPUT.read_bytes() == data:
        print("OK, unchanged", OUTPUT)
    elif args.check:
        sys.exit("学习页与源文不同，请重新生成")
    else:
        with NamedTemporaryFile(dir=OUTPUT.parent, delete=False) as tmp:
            tmp.write(data)
        Path(tmp.name).replace(OUTPUT)
        print("Updated", OUTPUT)
