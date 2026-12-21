"""Private page identifiers and attachment roots. No login data or network access."""
import json
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[2]


def load_bindings(project=PROJECT):
    config = project / "config/local.review.json"
    if not config.is_file():
        config = project / "config/review.example.json"
    data = json.loads(config.read_text(encoding="utf-8-sig"))
    keys = {"winter_batch", "phd_version", "materials_dir", "resumes_dir"}
    if not isinstance(data, dict) or set(data) != keys or not all(
        isinstance(v, str) and v.strip() for v in data.values()
    ):
        raise ValueError("请核对本机审核标识和材料目录配置")
    for name in ("materials_dir", "resumes_dir"):
        path = (project / data[name]).resolve()
        if path == Path(path.anchor) or path == project.resolve():
            raise ValueError("材料目录须限定到具体资料文件夹")
        data[name] = path
    return data


BINDINGS = load_bindings()
