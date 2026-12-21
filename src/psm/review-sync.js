(config => {
  'use strict';
  const {page, name, port, token} = config;
  const endpoint = 'http://127.0.0.1:' + port + '/' + page;
  const equal = (a,b) => JSON.stringify(a) === JSON.stringify(b);
  const index = data => new Map((data?.reviews || data?.review || []).map(row => [row.id,row]));

  async function request(value, keepalive = false) {
    const response = await fetch(endpoint, {
      method:'POST', headers:{'Content-Type':'application/json','X-Review-Key':token},
      body:JSON.stringify(value), credentials:'omit', redirect:'error', keepalive,
      signal:AbortSignal.timeout(5000)
    });
    if (!response.ok) throw new Error(String(response.status));
    return response.json();
  }

  window.bindLocalReviews = ({snapshot, restore, report, storageKey, pristine, receipts}) => {
    const key = storageKey + '-file-baseline-v1';
    let base = null, revision = null;
    try { base = JSON.parse(localStorage.getItem(key) || 'null'); }
    catch { report('浏览器同步记录不可用，请检查存储设置。', true); return; }
    let timer, busy = false, queued = false, paused = false;
    let first = true, dirty = false, checking = false, generation = 0, synced = null;
    function schedule(delay = 350) {
      clearTimeout(timer);
      timer = setTimeout(flush, delay);
    }
    function changed() {
      dirty = true;
      generation++;
      if (paused) return;
      report('正在保存到 ' + name);
      schedule();
    }
    async function refresh() {
      if (!revision || !synced || paused || dirty || busy || checking) return;
      const turn = generation;
      checking = true;
      try {
        const result = await request({progress:true,revision});
        if (turn !== generation) return;
        if (revision !== result.revision || !Array.isArray(result.progress?.pending))
          throw new Error('progress');
        receipts(result.progress,synced);
      } catch (err) {
        if (turn !== generation) return;
        if (err.message === '409') {
          report('正在核对本机更新');
          schedule(50);
        } else if (['503','progress'].includes(err.message)) {
          report('本机文件已同步，处理回执暂不可用。',true,'receipts');
        } else {
          report('本机连接异常，稍后自动重试。',true);
          schedule(10000);
        }
      } finally {
        checking = false;
        if (turn !== generation && !busy && !dirty && !paused && synced) schedule(100);
      }
    }
    async function flush() {
      if (busy) { queued = true; return; }
      clearTimeout(timer);
      generation++;
      synced = null;
      busy = true;
      paused = false;
      try {
        const remote = await request({});
        const local = snapshot();
        const field = page === 'phd' ? 'review' : 'reviews';
        const disk = index(remote.data);
        const current = index(local);
        const baseline = index(base);
        const initialRestore = first && !dirty && !base && pristine() && disk.size > 0;
        const merged = new Map(disk);
        const conflicts = [];
        for (const id of new Set([...current.keys(), ...baseline.keys()])) {
          if (initialRestore) break;
          const row = current.get(id), before = baseline.get(id), other = disk.get(id);
          if (equal(row, before) || equal(row, other)) continue;
          if (!equal(before, other)) conflicts.push(id);
          if (row) merged.set(id,row);
          else merged.delete(id);
        }
        const next = {...remote.data, ...local, [field]:[...merged.values()]};
        if (initialRestore) Object.assign(next, remote.data);
        if (page === 'phd' && !initialRestore) {
          for (const prop of ['params','compare']) {
            if (equal(local[prop],base?.[prop]) && remote.data[prop] !== undefined)
              next[prop] = remote.data[prop];
            else if (base && !equal(remote.data[prop],base[prop]) &&
                     !equal(local[prop],remote.data[prop])) conflicts.push(prop);
          }
        }
        if (conflicts.length && !confirm('以下审核项在本页和本机文件中均有变化：' +
            conflicts.join('、') + '。确定采用本页版本？取消将暂停写入并保留两份记录。')) {
          paused = true;
          report('存在冲突，已暂停同步。核对后点击重试。', true);
          return;
        }
        const comparable = data => {
          const {updated, created, ...rest} = data;
          return rest;
        };
        revision = remote.revision;
        if (!equal(comparable(next),comparable(remote.data)))
          revision = (await request({revision,data:next})).revision;
        first = false;
        // Keep edits made during the request for the following write.
        if (!equal(comparable(local),comparable(snapshot()))) {
          base = local;
          queued = true;
          return;
        }
        const changedRows = local[field].length !== merged.size ||
          local[field].some(row => !equal(row,merged.get(row.id)));
        if (changedRows || !equal(local.params,next.params) || !equal(local.compare,next.compare))
          restore(next,initialRestore);
        base = snapshot();
        localStorage.setItem(key,JSON.stringify(base));
        synced = next;
        dirty = false;
        report('已同步 · ' + name, false, 'saved');
      } catch (err) {
        if (err.message === '409') queued = true;
        else if (err.message === '422' || err.message === '413') {
          paused = true;
          report('同步文件异常，已暂停写入。请核对文件后重试。', true);
        } else {
          report('本机同步暂不可用，稍后自动重试。', true);
          schedule(10000);
        }
      } finally {
        busy = false;
        if (queued && !paused) { queued = false; schedule(50); }
        else if (synced) await refresh();
      }
    }
    window.addEventListener('focus', () => { if (!paused) schedule(100); });
    window.addEventListener('pagehide', () => {
      if (dirty && revision && !paused) request({revision,data:snapshot()},true).catch(()=>{});
    });
    document.addEventListener('visibilitychange', () => {
      if (document.hidden && !paused) flush();
      else if (!paused) schedule(100);
    });
    setInterval(() => document.hidden ? undefined : refresh(), 15000);
    schedule(0);
    return {changed, flush, refresh};
  };
})(/*CONFIG*/);
