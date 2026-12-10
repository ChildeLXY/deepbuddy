// 豆包扫码登录助手：开一个独立 Edge，扫码后把 Cookie 通过 CDP 取回来。
// 用法：node plugins/login_doubao.js    （最多等 10 分钟）
const { spawn } = require('child_process');
const fs = require('fs');
const path = require('path');

const STATE = path.join(__dirname, 'state');
const PROFILE = path.join(STATE, 'edge_doubao');
const OUT = path.join(STATE, 'doubao_cookies.json');
const EDGE = ['C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
              'C:/Program Files/Microsoft/Edge/Application/msedge.exe'].find(p => fs.existsSync(p));
const PORT = 9337;
const REQUIRED = ['sessionid', 'sessionid_ss', 'sid_tt', 'uid_tt', 'sid_guard', 'ttwid', 'odin_tt', 'passport_csrf_token', 's_v_web_id'];

if (!EDGE) { console.error('找不到 Edge'); process.exit(2); }
fs.mkdirSync(PROFILE, { recursive: true });

const child = spawn(EDGE, [
  '--remote-debugging-port=' + PORT,
  '--user-data-dir=' + PROFILE,
  '--no-first-run', '--no-default-browser-check',
  'https://www.doubao.com/chat/'
], { windowsHide: false, stdio: 'ignore' });

const sleep = ms => new Promise(r => setTimeout(r, ms));

async function waitVersion() {
  for (let i = 0; i < 60; i++) {
    await sleep(500);
    try {
      const r = await fetch('http://127.0.0.1:' + PORT + '/json/version', { signal: AbortSignal.timeout(1500) });
      if (r.ok) return await r.json();
    } catch {}
  }
  return null;
}

(async () => {
  const ver = await waitVersion();
  if (!ver) { console.error('CDP 未启动'); try { child.kill(); } catch {} process.exit(3); }
  const ws = new WebSocket(ver.webSocketDebuggerUrl);
  await new Promise((res, rej) => { ws.onopen = res; ws.onerror = () => rej(new Error('ws')); });
  let id = 0; const pend = new Map();
  ws.onmessage = ev => { const m = JSON.parse(ev.data); if (m.id && pend.has(m.id)) { pend.get(m.id)(m); pend.delete(m.id); } };
  const send = (method, params = {}) => new Promise(res => { const i = ++id; pend.set(i, res); ws.send(JSON.stringify({ id: i, method, params })); });
  console.log('浏览器已打开，请用手机豆包扫码登录（最多等 10 分钟）…');
  const deadline = Date.now() + 10 * 60 * 1000;
  while (Date.now() < deadline) {
    await sleep(2000);
    const r = await send('Storage.getCookies', {});
    const cookies = (r.result && r.result.cookies) || [];
    const pairs = {};
    for (const c of cookies) if (/doubao/.test(c.domain)) pairs[c.name] = c.value;
    const ok = REQUIRED.every(n => pairs[n]);
    if (ok) {
      fs.writeFileSync(OUT, JSON.stringify({ savedAt: Date.now(), source: 'edge-cdp', pairs }, null, 1), 'utf-8');
      console.log('登录态已保存：' + OUT);
      await send('Browser.close', {});
      await sleep(800);
      try { child.kill(); } catch {}
      process.exit(0);
    }
  }
  console.error('超时未检测到登录');
  try { child.kill(); } catch {}
  process.exit(4);
})().catch(e => { console.error(e); try { child.kill(); } catch {} process.exit(5); });
