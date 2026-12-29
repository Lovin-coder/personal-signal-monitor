"""XHS comment coverage, depth-aware cache selection and bounded RPC transport."""
import datetime as dt
import json
from . import research_policy as policy, note_watch
from .retrieval_safe import safe_payload
from .signals import require

DEPTH_KEYS = {"load_all_comments","limit","reply_limit","click_more_replies","scroll_speed"}


def normalize(req):
    """Resolve named levels on the server before computing the cache key."""
    args = req.get("params", {})
    level = req.get("comment_level")
    if level is None:
        return args
    require(req["tool"]=="get_feed_detail" and level in ("auto","standard","focused","deep"),
            "未知评论深度")
    if level == "auto":
        task = req["task"]
        level = ("deep" if policy.TASKS[task].mode=="manual" else
                 "focused" if task=="interview_inbox" else "standard")
    return dict(args, load_all_comments=True, click_more_replies=True,
                scroll_speed="normal", **policy.XHS["comments"][level])


def limits(args):
    if not args.get("load_all_comments"):
        return 0,0
    root = args.get("limit",20)
    reply = args.get("reply_limit",10) if args.get("click_more_replies") else 0
    require(type(root) is int and type(reply) is int and
            0 <= root <= 300 and 0 <= reply <= 300, "评论数量超出范围")
    return root,reply


def lifetime(tool, profile):
    if tool not in ("get_feed_detail","search_feeds"):
        return policy.READ_TOOLS["xhs"][tool]
    prefix = "" if profile=="standard" else profile+"_"
    return policy.CACHE[prefix+("search" if tool=="search_feeds" else "detail")]


def lookup(db, key, family, note, depth, tool, profile, now):
    """Do not serve an older revision or promote a truncated read to a deeper one."""
    exact = db.execute("SELECT * FROM cache WHERE key=?", (key,)).fetchone()
    if exact and note and not note_watch.current_cache(db,note,json.loads(exact["data"])):
        exact = None
    candidates = [exact] if exact else []
    if family:
        candidates.extend(db.execute("""SELECT c.* FROM cache c JOIN xhs_reads x ON c.origin=x.call_id
            JOIN calls a ON c.origin=a.id WHERE x.family=? AND c.key<>? AND a.status='success'
            AND x.depth_limit>=? AND x.reply_limit>=? AND x.depth_limit>0 AND c.valid>?
            AND a.note=? ORDER BY c.fetched DESC""",(family,key,*depth,now,note)))
    # A later refresh at another depth may have observed a new comment,
    # edit or count without changing the note's title/body revision.
    last_change = None
    if family:
        last_change = db.execute("""SELECT max(finished) FROM calls
            WHERE provider='xhs' AND note=? AND status IN ('success','partial')""",
            (note,)).fetchone()[0]
    good = []
    for item in candidates:
        if last_change and last_change>item["fetched"]:
            continue
        if item["valid"]<=now or dt.datetime.fromisoformat(item["fetched"]).timestamp()+lifetime(tool,profile)<=now:
            continue
        payload = json.loads(item["data"])
        if note and not note_watch.current_cache(db,note,payload):
            continue
        if item["key"] != key and (payload.get("partial") or
                not payload.get("coverage",{}).get("complete")):
            continue
        good.append((not payload.get("partial"),item["fetched"],item))
    if good:
        return max(good,key=lambda x:x[:2])[2],True
    return exact,False


def append(db, req, now):
    """Stage sanitized chunks under a live detail ticket, never source credentials."""
    row = db.execute("""SELECT id FROM calls WHERE id=? AND task=? AND provider='xhs'
        AND tool='get_feed_detail' AND status='running' AND expires>?""",
        (req["id"],req["task"],now)).fetchone()
    part = req["part"]
    require(row and type(part) is int and 0<=part<64 and isinstance(req["comments"],list)
            and len(req["comments"])<=300, "无效分段")
    projected = safe_payload({"comments":req["comments"]})
    db.execute("INSERT INTO xhs_comment_parts VALUES(?,?,?)",
               (req["id"],part,json.dumps(projected,ensure_ascii=False)))
    return {"part":part}


def complete(db, row, data, req):
    parts = db.execute("SELECT part,data FROM xhs_comment_parts WHERE call_id=? ORDER BY part",
                       (row["id"],)).fetchall()
    require(len(parts)==req.get("parts",0), "评论分段不完整")
    for i,(part,raw) in enumerate(parts):
        require(i==part,"评论分段缺失")
        chunk=json.loads(raw)
        data["partial"] |= chunk["partial"]
        data["comments"].extend(chunk["comments"])
    db.execute("DELETE FROM xhs_comment_parts WHERE call_id=?", (row["id"],))
    unique={}
    for x in data["comments"]:unique.setdefault(x["id"],x)
    comments=list(unique.values())[:300]
    roots={x["id"] for x in comments if not x["parent_id"]}
    # A provider-reported parent ID is a locator, not proof its comment was visible.
    # Preserve a visible reply for the existing review queue, never promote it to a root.
    unverified=sum(bool(x["parent_id"]) and x["parent_id"] not in roots for x in comments)
    reported = data["items"][0].get("comment_count") if data["items"] else None
    if len(comments)!=len(data["comments"]) or (reported is not None and reported>len(comments)):
        data["partial"] = True
    if unverified:
        data["partial"] = True
    replies = sum(bool(x["parent_id"]) for x in comments)
    roots = len(comments)-replies
    data["comments"] = comments
    data["coverage"] = dict(top_level=roots, replies=replies, total=len(comments),
                            reported=reported, complete=not data["partial"])
    if unverified:data["coverage"]["unverified_parents"]=unverified
    db.execute("UPDATE xhs_reads SET roots=?,replies=?,reported=? WHERE call_id=?",
               (roots,replies,reported,row["id"]))
