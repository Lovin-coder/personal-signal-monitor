"""Private DPAPI store. The read operation is only used via an inherited pipe."""
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
from contextlib import closing

ROOT = Path(os.environ.get('LOCALAPPDATA', Path.home())) / 'CodexResearchMCP' / 'xhs-notes'
RETENTION = 7 * 86400  # Local retention ceiling, not a platform expiry.
SCHEMA = """
CREATE TABLE IF NOT EXISTS live(
 note TEXT PRIMARY KEY, version TEXT UNIQUE, cipher BLOB, obtained REAL, origin TEXT);
CREATE TABLE IF NOT EXISTS events(
 version TEXT, note TEXT, at REAL, age REAL, task TEXT, event TEXT, call_id TEXT,
 UNIQUE(version,event,call_id));
CREATE INDEX IF NOT EXISTS by_time ON events(at);
"""


def record(db, row, now, task, event, call):
    db.execute('INSERT OR IGNORE INTO events VALUES(?,?,?,?,?,?,?)',
               (row['version'], row['note'], now, max(0, now-row['obtained']), task, event, call))


def stats(db, now):
    rows = db.execute('SELECT event,count(*) FROM events GROUP BY event').fetchall()
    buckets = {}
    for lo, hi in [(0,600),(600,3600),(3600,21600),(21600,86400),(86400,604800)]:
        buckets[str(lo)] = dict(db.execute("""SELECT event,count(*) FROM events
          WHERE age>=? AND age<? AND event LIKE 'reuse_%' GROUP BY event""", (lo, hi)))
    # Proxy: count one complete read per prior search and consumer task
    # per hour. One search can locate multiple notes. This is not a counterfactual.
    groups = db.execute("""SELECT count(*) FROM (SELECT task,call_id,CAST(at/3600 AS INT)
      FROM events WHERE event='direct_group' GROUP BY 1,2,3)""").fetchone()[0]
    def iso(ts):
        return dt.datetime.fromtimestamp(ts,dt.timezone.utc).isoformat() if ts else None
    last={k:iso(v) for k,v in db.execute('SELECT event,max(at) FROM events GROUP BY event')}
    bounds=db.execute('''SELECT count(*),max(last_ok),min(first_invalid) FROM
        (SELECT version,max(CASE WHEN event='reuse_success' THEN age END) last_ok,
         min(CASE WHEN event='reuse_invalid' THEN age END) first_invalid FROM events GROUP BY version)
        WHERE first_invalid IS NOT NULL AND last_ok IS NOT NULL AND last_ok<=first_invalid''').fetchone()
    intervals=[dict(last_success_seconds=round(a),first_invalid_seconds=round(b))
               for a,b in db.execute('''SELECT max(CASE WHEN event='reuse_success' THEN age END) lo,
               min(CASE WHEN event='reuse_invalid' THEN age END) hi FROM events
               GROUP BY version HAVING lo IS NOT NULL AND hi IS NOT NULL AND lo<=hi
               ORDER BY max(at) DESC LIMIT 20''')]
    return dict(last_utc=last,recent_expiry_intervals=intervals, bounded_versions=bounds[0],
                max_confirmed_age_seconds=db.execute("SELECT max(age) FROM events WHERE event='reuse_success'").fetchone()[0],
                active=db.execute('SELECT count(*) FROM live').fetchone()[0],
                events={k:v for k,v in rows if k!='direct_group'},age_seconds_from=buckets,
                estimated_search_groups=groups)


def operate(req, root=ROOT, now=None):
    import win32crypt
    now = time.time() if now is None else now
    slot = req['instance']
    if slot not in ('A','B'):
        raise ValueError()
    root.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(root / (slot+'.sqlite3'),timeout=10)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA secure_delete=ON')
        db.executescript(SCHEMA)
        db.execute('BEGIN IMMEDIATE')
        task = req.get('task','local')
        if not re.fullmatch('[a-z0-9_]{1,64}',task):
            raise ValueError()
        for row in db.execute('SELECT * FROM live WHERE obtained<=?',(now-RETENTION,)).fetchall():
            record(db,row,now,task,'retired','age')
        db.execute('DELETE FROM live WHERE obtained<=?',(now-RETENTION,))
        db.execute('DELETE FROM events WHERE at<?',(now-90*86400,))
        op=req['op']
        if op=='stats':
            return stats(db,now)
        if op=='clear':
            for row in db.execute('SELECT * FROM live').fetchall():
                record(db,row,now,task,'cleared','local')
            db.execute('DELETE FROM live')
            return {'cleared':slot}
        binding=req['binding']
        if not re.fullmatch(r'http://127\.0\.0\.1:\d{1,5}/mcp/?',binding):
            raise ValueError()
        def entropy(note):
            return ('psm-xhs-v1|'+slot+'|'+binding+'|'+note).encode()
        def validate(note):
            if not re.fullmatch('[a-f0-9]{24}',note):
                raise ValueError()
        if op=='save':
            call=req['call']
            if not re.fullmatch('[a-f0-9]{32}',call):
                raise ValueError()
            count=0
            for note,token in req['items']:
                validate(note)
                if not isinstance(token,str) or not 1<=len(token)<=4096:
                    continue
                ctx=entropy(note)
                old=db.execute('SELECT * FROM live WHERE note=?',(note,)).fetchone()
                if old:
                    try:
                        same=win32crypt.CryptUnprotectData(old['cipher'],ctx,None,None,1)[1]==token.encode()
                    except Exception:
                        same=False
                    if same:
                        record(db,old,now,task,'seen_again',call)
                        continue
                    record(db,old,now,task,'replaced',call)
                blob=win32crypt.CryptProtectData(token.encode(),'PSM public note',ctx,None,None,1)
                version=hashlib.sha256((call+note).encode()).hexdigest()[:32]
                db.execute('INSERT OR REPLACE INTO live VALUES(?,?,?,?,?)',(note,version,blob,now,call))
                row=db.execute('SELECT * FROM live WHERE note=?',(note,)).fetchone()
                record(db,row,now,task,'obtained',call)
                count+=1
            return {'stored':count}
        note=req['note']
        validate(note)
        row=db.execute('SELECT * FROM live WHERE note=?',(note,)).fetchone()
        if not row:
            return {}
        if op=='lookup':
            return dict(version=row['version'],origin=row['origin'])
        if op=='read':
            if row['version']!=req.get('version'):
                return {}
            try:
                plain=win32crypt.CryptUnprotectData(row['cipher'],entropy(note),None,None,1)[1]
            except Exception:
                record(db,row,now,task,'unreadable','local')
                db.execute('DELETE FROM live WHERE note=?',(note,))
                return {}
            return dict(token=plain.decode(),version=row['version'],origin=row['origin'])
        if op!='result' or row['version']!=req['version']:
            return {}
        outcome=req['outcome']
        if outcome not in ('success','partial','invalid','unavailable','verification','restricted',
                           'login','timeout','unknown','error','quota'):
            raise ValueError()
        call=req['call']
        if not re.fullmatch('[a-f0-9]{32}',call):
            raise ValueError()
        record(db,row,now,task,'reuse_'+outcome,call)
        if outcome=='success' and req.get('direct'):
            record(db,row,now,task,'direct_group',row['origin']+'-'+task+'-'+str(int(now//3600)))
        if outcome in ('invalid','unavailable'):
            db.execute('DELETE FROM live WHERE version=?',(row['version'],))
        if outcome=='login':
            db.execute('DELETE FROM live')
        return {'recorded':True}


if __name__=='__main__':
    try:
        if sys.argv[1:]==['stats']:
            data={s:operate(dict(instance=s,op='stats')) for s in ('A','B')}
        elif len(sys.argv)==3 and sys.argv[1]=='clear':
            data=operate(dict(instance=sys.argv[2],op='clear'))
        elif sys.argv[1:]==['pipe'] and not sys.stdin.isatty() and not sys.stdout.isatty():
            data=operate(json.load(sys.stdin))
        else:
            raise ValueError()
        print(json.dumps(data))
    except Exception:
        sys.exit('Private note cache unavailable')
