"""Offline comparison with one synthetic XHS read per mode. No project DB or account."""
import json
import sys
import tempfile
import time
import subprocess
from pathlib import Path
from statistics import median

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"src"))
from psm import phd_lane
from psm.context_manager import ContextManager
from psm.evidence_store import EvidenceStore, encoded


JS = """
const fs=require("node:fs"),{spawnSync}=require("node:child_process");
const [python,db,mode]=process.argv.slice(1);
const factory=eval(fs.readFileSync("tools/retrieve.js","utf8"));
const id="12".repeat(12);
const comments=Array.from({length:28},(_,i)=>({id:"c"+i,content:"背景".repeat(170),
 subComments:[{id:"s"+i,content:"回复".repeat(170)+(i===27?"关注尾部":"其他")}]}));
const raw={structuredContent:{data:{note:{noteId:id,title:"公开合成样本",desc:"正文".repeat(4500)+"中段条件"+"正文".repeat(4500)+"尾部条件",
   interactInfo:{commentCount:56}},comments:{list:comments}}}};
let upstream=0;
function gate(request){
 const r=spawnSync(python,["-B","-X","utf8","tools/compare_phd.py","--rpc",db],{
   input:JSON.stringify(request),encoding:"utf8",maxBuffer:8000000});
 if(r.status!==0)throw Error("fixture rpc failed");
 return JSON.parse(r.stdout);
}
if(mode==="new")gate.capture=(ticket,info,detail,tool_bytes)=>gate({op:"capture",id:ticket.id,
   items:info.items,comments:info.comments,kind:"detail",partial:!!info.partial,tool_bytes});
const client=factory("phd_admissions",{mcp__xiaohongshu_b__get_feed_detail:async()=>{
 upstream++;return raw}},'',gate,null,q=>q.op==="lookup"?{version:1}:q.op==="read"?{token:"SYNTHETIC"}:{});
(async()=>{
 const r=await client.detail(id,"deep",{wait:false,noRetry:true});
 const s=JSON.stringify(r);
 if(r.status!=="success"||upstream!==1)throw Error("fixture did not execute");
 console.log(JSON.stringify({id:r.id,bytes:Buffer.byteLength(s),raw_bytes:Buffer.byteLength(JSON.stringify(raw)),
   tail:s.includes("尾部条件"),middle:s.includes("中段条件"),comments:r.payload.comments.length,upstream}));
})().catch(()=>process.exitCode=1);
"""


def bench():
    output={}
    with tempfile.TemporaryDirectory() as tmp:
        for mode in ("legacy","new"):
            elapsed=[]
            for repeat in range(3):
                path=Path(tmp)/f"{mode}-{repeat}.db"
                start=time.perf_counter()
                run=subprocess.run(["node","-e",JS,sys.executable,str(path),mode],cwd=ROOT,
                                   capture_output=True,check=True,encoding="utf8",timeout=40)
                result=json.loads(run.stdout)
                if mode=="new":
                    cm=ContextManager(EvidenceStore(path,phd_lane.TASK))
                    out=phd_lane.view(path,dict(id=result["id"],status="success",
                                       legacy_bytes=result["bytes"]),hint="关注尾部")
                    view=out["evidence"][0]
                    assert "关注尾部" in cm.verify(view)["quote"]
                    result["bytes"]=len(encoded(out).encode())
                    full=cm.read(view["evidence_id"],full=True)
                    result["tail"]=full["text"].endswith("尾部条件")
                    result["comments"]=len(full["comments"])
                    middle=cm.read(view["evidence_id"],start=9000,end=9004)
                    result["middle"]=cm.verify(middle)["quote"]=="中段条件"
                    result["second_read_bytes"]=len(encoded(middle).encode())
                    assert result["tail"] and result["middle"] and result["comments"]==56
                elapsed.append(round((time.perf_counter()-start)*1000))
                result.pop("id")
                output[mode]=dict(result,median_ms=median(elapsed),db_bytes=path.stat().st_size)
    output["model_usage"]={"cumulative_input":None,"cached_input":None,"calls":None}
    return output


if __name__=="__main__":
    if len(sys.argv)==3 and sys.argv[1]=="--rpc":
        path=Path(sys.argv[2]).resolve()
        if path.parent.parent!=Path(tempfile.gettempdir()).resolve() or path.suffix!=".db":
            raise ValueError("only disposable fixture databases")
        print(encoded(phd_lane.gateway(path,json.load(sys.stdin))))
    elif len(sys.argv)==1:
        print(encoded(bench()))
    else:
        raise SystemExit("no live mode")
