"""L5 v1 synthetic handoff only. No task bindings, storage access or executor."""
from datetime import datetime, timedelta
import re

VERSION = "v1"
MISSING = ("unknown", "unobserved", "na")
FIELDS = {
    "case_id": "opaque", "version": [VERSION], "as_of": "timestamp", "observed_at": "timestamp",
    "generation": "positive",
    "window": {"start":"timestamp", "end":"timestamp"},
    "host":{"online":"bool", "triggered":"bool", "coverage":["complete","partial","none"]},
    "executor":{"state":["idle","running","stopped"], "manual_stop":"bool"},
    "progress":{"waiting":"bool", "not_before":"timestamp", "last_progress_at":"timestamp"},
    "retrieval":{"admission":["granted","quota","denied"], "inflight":"count", "unresolved":"count",
                 "receipt":["success","failed","none"], "receipt_generation":"positive",
                 "match":["unique","conflict","none"], "duplicate":"bool"},
    "evidence":{"coverage":["complete","partial","missing"],"items":"count"},
    "business":{"ledger":["committed","pending","failed"],"page":["current","behind","failed"],
                "notification":["confirmed","pending","uncertain","silent","failed"]},
}
CODES = {
    "OK":"完整且符合闭环条件，包括确实无新增的静默轮",
    "MISSED":"有充分证据的漏触发", "OFFLINE":"有宿主离线证据",
    "STALE":"观察时间过旧，需重新观测", "UNKNOWN":"关键证据不足，不能判定",
    "IN_FLIGHT":"存在在途，观察原执行者", "MANUAL_STOP":"手动停止，保持停止",
    "QUOTA":"额度未准入", "WAIT":"等待未到期", "OBSERVE":"原执行者仍有进展",
    "RECONCILABLE":"唯一同代成功回执可交原执行者核对",
    "UNRESOLVED":"未决或回执不匹配，人工对账", "DUPLICATE":"重复事件，只核去重",
    "EVIDENCE_GAP":"证据不完整", "LEDGER_GAP":"业务入账尚未闭环",
    "PAGE_GAP":"页面与台账未同步", "NOTICE_GAP":"通知未确认",
}
def contract():
    return dict(version=VERSION, synthetic_only=True, timezone="+08:00", fields=FIELDS,
        missing={"unknown":"已观测但值未知","unobserved":"未观测","na":"不适用"},
        rules=[
            "每条记录独立。所有字段必传，除 case_id、version、as_of、window、generation 外的叶字段允许三种 missing 字符串。零与 false 是已知值。",
            "timestamp 为带 +08:00 的 ISO 8601 秒，窗口左闭右开，end 已含触发宽限。as_of 为判定时刻，observed_at 为该快照采集时刻，超过 300 秒为过旧。",
            "opaque 为 X 加 8 位小写十六进制；positive 和 count 分别为正整数与非负整数，bool 为 JSON 布尔。禁止自由文本、真实标识和任意扩展字段。",
            "人工停止优先。缺少关键观测、覆盖不足或过旧不作肯定性判断。仅覆盖完整且在线、到期未触发可认作漏触发。",
            "match 已核操作、对象、时间、接收方和唯一性，不包含代次。另核 receipt_generation 等于 generation。核对建议不构成销账或重发许可。",
            "已入账、页面同步、通知各自核对。silent 表示按规则无需通知。na 不作故障。不可执行任何操作。"],
        output=dict(file="diagnoses.jsonl", required={"case_id":"opaque","code":list(CODES),"execute":False},
                    optional=["version","reasons","confidence"], one_per_case=True, codes=CODES))

def validate(record):
    def visit(spec,x,path):
        if isinstance(spec,dict):
            if type(x)!=dict or x.keys()!=spec.keys():
                raise ValueError("invalid shape")
            for key,kind in spec.items():
                visit(kind,x[key],path+(key,))
            return
        if type(x)==str and x in MISSING and path[0] not in ("case_id","version","as_of","window","generation"):
            return
        if isinstance(spec,list):
            ok=type(x)==str and x in spec
        elif spec=="timestamp":
            ok=type(x)==str and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+08:00",x) and datetime.fromisoformat(x).utcoffset()==timedelta(hours=8)
        elif spec=="opaque":
            ok=type(x)==str and re.fullmatch(r"X[a-f0-9]{8}",x)
        elif spec=="bool":
            ok=type(x)==bool
        else:
            ok=type(x)==int and x>=(1 if spec=="positive" else 0)
        if not ok:
            raise ValueError("invalid synthetic field")
    visit(FIELDS,record,())
    if record["window"]["start"]>=record["window"]["end"]:
        raise ValueError("invalid window")
    return record
