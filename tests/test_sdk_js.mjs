// JS SDK 冒烟测试：node --test 不需要，直接 node tests/test_sdk_js.mjs
import http from 'node:http';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const { PCBridge, PCBridgeError } = require('../sdk/js/pcbridge.js');

let pass = 0;
const fails = [];

function ok(name, cond, extra = '') {
  if (cond) {
    pass += 1;
    console.log(`ok   ${name}`);
  } else {
    fails.push(name + (extra ? ' :: ' + extra : ''));
    console.log(`FAIL ${name} ${extra}`);
  }
}

function send(res, code, obj) {
  const body = JSON.stringify(obj);
  res.writeHead(code, { 'Content-Type': 'application/json', 'Content-Length': Buffer.byteLength(body) });
  res.end(body);
}

function listen(server) {
  return new Promise((resolve) => server.listen(0, '127.0.0.1', () => resolve(server.address().port)));
}

const execSeen = [];
const agentSeen = [];

const agent = http.createServer((req, res) => {
  let body = '';
  req.on('data', (c) => { body += c; });
  req.on('end', () => {
    agentSeen.push({ url: req.url, method: req.method, token: req.headers['x-device-token'] });
    if (req.url === '/health') return send(res, 200, { ok: true, agent: 'pcbridge-js-test', version: '2.0.0' });
    if (req.headers['x-device-token'] !== 'devtok') return send(res, 401, { ok: false, error: 'bad token' });
    if (req.url === '/info') return send(res, 200, { device: 'testbox', addresses: [{ ip: '127.0.0.1', kind: 'lan' }] });
    if (req.url === '/exec' && req.method === 'POST') {
      execSeen.push(body);
      let cmd = '';
      try { cmd = JSON.parse(body).cmd || ''; } catch (e) { cmd = ''; }
      return send(res, 200, { stdout: cmd + ' ok', ms: 1, exit: 0 });
    }
    return send(res, 404, { ok: false, error: 'not found' });
  });
});

let candidatesFor = () => [];
let resolveSeen = [];

const registry = http.createServer((req, res) => {
  resolveSeen.push({ url: req.url, token: req.headers['x-registry-token'] });
  if (req.headers['x-registry-token'] !== 'regtok') return send(res, 401, { ok: false, error: 'bad registry token' });
  if (req.url && req.url.startsWith('/resolve/')) {
    const name = decodeURIComponent(req.url.slice('/resolve/'.length));
    if (name !== 'testbox') return send(res, 404, { ok: false, error: 'unknown device' });
    const cands = candidatesFor();
    return send(res, 200, { device: 'testbox', candidates: cands, best: cands.length ? cands[0].url : null });
  }
  return send(res, 404, { ok: false });
});

async function main() {
  const agentPort = await listen(agent);
  const regPort = await listen(registry);
  const agentBase = `http://127.0.0.1:${agentPort}`;
  const regBase = `http://127.0.0.1:${regPort}`;

  // 拿一个已经关掉的端口当死候选
  const deadProbe = http.createServer();
  const deadPort = await listen(deadProbe);
  await new Promise((r) => deadProbe.close(r));

  // 1 直连 info
  const direct = new PCBridge({ base: agentBase, deviceToken: 'devtok' });
  const info = await direct.info();
  ok('base 直连 info', info.device === 'testbox');

  // 2 exec body
  const r = await direct.exec('echo hi', 5);
  ok('exec 结果', r.stdout === 'echo hi ok');
  ok('exec body 带 cmd 与 timeout', execSeen.length === 1 && JSON.parse(execSeen[0]).timeout === 5);

  // 3 错令牌 401 直接抛
  const bad = new PCBridge({ base: agentBase, deviceToken: 'wrong' });
  let e3 = null;
  try { await bad.info(); } catch (e) { e3 = e; }
  ok('错令牌抛 401', e3 instanceof PCBridgeError && e3.status === 401);

  // 4 登记表候选与令牌
  candidatesFor = () => [{ url: agentBase, kind: 'lan' }];
  const viaReg = new PCBridge({
    device: 'testbox', registry: regBase,
    deviceToken: 'devtok', registryToken: 'regtok',
  });
  const cands = await viaReg.candidates();
  ok('candidates 走 /resolve', cands.length === 1 && cands[0] === agentBase);
  ok('resolve 带 regtok 且路径正确', resolveSeen.some((x) => x.url === '/resolve/testbox' && x.token === 'regtok'));

  // 5 首候选死掉自动换下一个
  candidatesFor = () => [
    { url: `http://127.0.0.1:${deadPort}`, kind: 'lan' },
    { url: agentBase, kind: 'relay' },
  ];
  const fallback = new PCBridge({
    device: 'testbox', registry: regBase,
    deviceToken: 'devtok', registryToken: 'regtok', timeout: 1500,
  });
  const fb = await fallback.info();
  ok('首候选不通换下一个', fb.device === 'testbox');

  // 6 未知设备 404
  const unknown = new PCBridge({
    device: 'nope', registry: regBase,
    deviceToken: 'devtok', registryToken: 'regtok', timeout: 1500,
  });
  let e6 = null;
  try { await unknown.info(); } catch (e) { e6 = e; }
  ok('未知设备抛 404', e6 instanceof PCBridgeError && e6.status === 404);

  // 7 参数缺失
  let e7 = null;
  try { new PCBridge({ deviceToken: 'x' }); } catch (e) { e7 = e; }
  ok('缺 base/device 抛错', e7 instanceof Error && /base/.test(e7.message));

  // 8 health 不带令牌
  const h = await direct.health(3000);
  ok('health 免鉴权', h.ok === true && h.version === '2.0.0');

  // 9 令牌文件
  const tf = path.join(os.tmpdir(), `pcb-tok-${process.pid}`);
  fs.writeFileSync(tf, 'filetok\r\n', 'utf8');
  const fromFile = new PCBridge({ base: agentBase, deviceTokenFile: tf });
  ok('令牌文件去空白', fromFile.deviceToken() === 'filetok');
  fs.unlinkSync(tf);

  // 10 超时归类为连接错误（status null）
  const slow = http.createServer((req, res) => { setTimeout(() => send(res, 200, { ok: true }), 2000); });
  const slowPort = await listen(slow);
  const slowClient = new PCBridge({ base: `http://127.0.0.1:${slowPort}`, deviceToken: 'devtok', timeout: 300 });
  let e10 = null;
  try { await slowClient.info(); } catch (e) { e10 = e; }
  ok('超时 status 为 null', e10 instanceof PCBridgeError && e10.status === null);
  slow.closeAllConnections && slow.closeAllConnections();
  await new Promise((r) => slow.close(r));

  agent.closeAllConnections && agent.closeAllConnections();
  registry.closeAllConnections && registry.closeAllConnections();
  await new Promise((r) => agent.close(r));
  await new Promise((r) => registry.close(r));

  console.log(`\n通过 ${pass} 项，失败 ${fails.length} 项`);
  if (fails.length) {
    for (const f of fails) console.log('  - ' + f);
    process.exit(1);
  }
}

main().catch((e) => {
  console.error('测试崩了:', e);
  process.exit(1);
});