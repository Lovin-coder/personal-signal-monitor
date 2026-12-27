// Drive the checked-in JS factory. Only the transport is replaced, never execute a shell command.
'use strict';
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const {createInterface} = require('node:readline');
const factory = eval(readFileSync(join(__dirname, '../tools/retrieve.js'), 'utf8'));
const input = createInterface({input:process.stdin, crlfDelay:Infinity})[Symbol.asyncIterator]();
const send = data => process.stdout.write(JSON.stringify(data)+'\n');
async function exchange(kind, data) {
  send({kind, data});
  const reply = JSON.parse((await input.next()).value);
  if (reply.error) throw Error(reply.error);
  return reply.data;
}
const io = {
  async exec_command({cmd}) {
    if (!cmd.endsWith('personal-signal-monitor/tools/research.py')) throw Error('offline only');
    const packet = cmd.match(/FromBase64String\('([A-Za-z0-9+/=]+)'\)/);
    const req = JSON.parse(Buffer.from(packet[1], 'base64').toString('utf8'));
    return {exit_code:0, output:JSON.stringify(await exchange('research', req))};
  },
  mcp__baidu_search__baidu_web_search: args => exchange('search', args),
  mcp__baidu_search__baidu_web_fetch: args => exchange('fetch', args)
};
async function invoke({task, scope, request}) {
  const m = factory(task, io, '', req => exchange('gateway', req));
  if (scope) return m.researchFor(scope.run, scope.subject)(request);
  const {op, value} = request;
  if (!['find','open'].includes(op)) throw Error('unexpected legacy request');
  const find = op === 'find';
  let live;
  const result = await m.call('baidu', find ? 'baidu_web_search' : 'baidu_web_fetch',
    find ? {query:value} : {url:value}, {onLive: r => {live = r.structuredContent}});
  // The original workflow inspects the live public body, never a truncated cache as fresh text.
  return {...result, live};
}
(async () => {
  for await (const line of input) {
    try {send({kind:'result', data:await invoke(JSON.parse(line))})}
    catch (e) {send({kind:'error', data:e.message})}
  }
})().catch(e => {console.error(e); process.exitCode=1});
