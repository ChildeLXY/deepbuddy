/* DeepBuddy 探索版 · Rust 后端桥接 + 本地界面增强：
   1) 把原版前端对 window.pywebview.api 的调用转发到本机 Rust HTTP RPC；
   2) 长任务实时进度浮层与完成提示；
   3) 左栏 / 中栏 / 右侧面板拖拽调整宽度；
   4) 自定义工作目录卡片（任务产物落到指定文件夹）。 */
(function () {
  var METHODS = [
    'pick_gguf', 'voice_start', 'voice_stop', 'voice_cancel', 'swarm_control',
    'api_provider_delete', 'api_provider_fetch_models', 'api_provider_list', 'api_provider_save', 'api_provider_test',
    'app_info', 'apply_update', 'bot_qq_manual', 'bot_qq_qr', 'bot_qq_unbind', 'bot_state', 'bot_wechat_qr',
    'bot_wechat_unbind', 'cancel', 'cancel_update_download', 'check_update', 'confirm', 'context_info', 'context_probe',
    'copy_text', 'delete_session', 'experts', 'get_pref', 'guard_status', 'library', 'list_models', 'llama_start',
    'llama_status', 'llama_stop', 'load_session', 'long_checkpoints', 'machine_bind_info', 'model_panel', 'ollama_alive',
    'open_file', 'open_path', 'open_url', 'open_work_dir', 'pick_files', 'pick_folder', 'plugin_gateway_save',
    'plugin_repo_get', 'plugin_repo_set', 'plugin_repo_list', 'plugin_install', 'plugin_uninstall',
    'plugin_local_save', 'plugin_open_dir', 'poll',
    'reasoning_pref', 'remote_refresh', 'remote_start', 'remote_status', 'remote_stop', 'remote_take_pending', 'resume_long',
    'runtime_runs', 'runtime_run', 'runtime_replay', 'runtime_artifacts', 'runtime_budget', 'runtime_budget_set', 'runtime_delete', 'runtime_resume',
    'save_dropped', 'scan_models', 'send', 'sessions', 'set_llama_exe', 'set_model_ctx', 'set_pref', 'set_work_dir',
    'set_reasoning_pref', 'set_selected_model', 'set_titlebar', 'start', 'start_update_download', 'thumb',
    'update_progress', 'usage_stats', 'work_dir'
  ];

  async function rpc(method, args) {
    var headers = { 'Content-Type': 'application/json' };
    if (window.__DB_TOKEN__) headers['X-DB-Token'] = window.__DB_TOKEN__;
    var resp = await fetch('/api', {
      method: 'POST',
      headers: headers,
      body: JSON.stringify({ method: method, args: args || [] })
    });
    var text = await resp.text();
    var data;
    try { data = text ? JSON.parse(text) : null; } catch (e) { throw new Error('RPC 返回非 JSON：' + text.slice(0, 120)); }
    if (!resp.ok) throw new Error((data && (data.error || data.message)) || ('HTTP ' + resp.status));
    return data;
  }

  var api = {};
  METHODS.forEach(function (m) {
    api[m] = function () {
      return rpc(m, Array.prototype.slice.call(arguments));
    };
  });
  window.pywebview = { api: api };
  window.__DB_RUST__ = true;

  function toastMsg(msg, ms) {
    try {
      if (typeof window.toast === 'function') { window.toast(msg, ms || 3200); return; }
    } catch (e) {}
    var t = document.getElementById('toast');
    if (!t) return;
    t.textContent = msg;
    t.classList.add('on');
    clearTimeout(t.__dbToastT);
    t.__dbToastT = setTimeout(function () { t.classList.remove('on'); }, ms || 3200);
  }

  /* ==================== 增强样式 ==================== */
  function injectStyle() {
    if (document.getElementById('dbEnhanceStyle')) return;
    var st = document.createElement('style');
    st.id = 'dbEnhanceStyle';
    st.textContent = [
      /* 三栏宽度变量与拖拽条 */
      '.app{--db-rail-w:260px;--db-right-w:360px}',
      '.app>.rail{flex:0 0 var(--db-rail-w) !important;min-width:190px;max-width:480px}',
      '.app>.panel{flex:0 0 var(--db-right-w) !important;min-width:260px;max-width:680px}',
      '.db-resizer{flex:0 0 5px;width:5px;margin:0 -2.5px;position:relative;z-index:40;cursor:col-resize;touch-action:none;background:transparent}',
      '.db-resizer::after{content:"";position:absolute;top:12px;bottom:12px;left:2px;width:1px;border-radius:2px;background:transparent;transition:background .15s,box-shadow .15s}',
      '.db-resizer:hover::after,.db-resizer.dragging::after{background:var(--accent);box-shadow:0 0 0 2px var(--accent-soft)}',
      '.db-resizer.dragging{background:var(--accent-soft)}',
      '.app.db-panel-hidden #dbResizeRight{display:none}',
      'body.db-resizing,body.db-resizing *{user-select:none !important;cursor:col-resize !important}',
      '.app>.chat>#msgs{transition:padding-top .22s ease}',
      '.app.db-long-on>.chat>#msgs{padding-top:166px}',

      /* 自定义工作目录卡片 */
      '.db-wd{margin:0;padding:8px 9px;border:1px solid var(--border);border-radius:9px;background:var(--card2)}',
      '.db-wd-row{display:flex;align-items:center;gap:7px;min-width:0}',
      '.db-wd-ic{width:20px;height:20px;flex:0 0 20px;border-radius:6px;display:grid;place-items:center;background:var(--card);color:var(--muted)}',
      '.db-wd-ic svg{width:12px;height:12px}',
      '.db-wd-info{flex:1;min-width:0;line-height:1.3}',
      '.db-wd-k{font-size:9.5px;color:var(--faint);letter-spacing:.3px}',
      '.db-wd-p{font-size:10.5px;color:var(--text2);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;cursor:pointer;font-family:var(--mono);margin-top:1px}',
      '.db-wd-p:hover{color:var(--accent)}',
      '.db-wd-btn{flex:0 0 auto;font-size:10.5px;padding:3px 7px;border-radius:6px;border:1px solid var(--border);background:var(--card);color:var(--text2);cursor:pointer;line-height:1.4}',
      '.db-wd-btn:hover{color:var(--text);border-color:var(--border-h);background:var(--accent-soft)}',
      '.db-wd-btn:disabled{opacity:.55;cursor:default}',
      '.db-wd-btn.icon{padding:3px 6px;font-family:var(--mono)}',

      /* 长任务进度浮层 */
      '#dbLongProg{position:absolute;left:50%;top:64px;transform:translateX(-50%) translateY(-6px);z-index:45;width:min(620px,calc(100% - 36px));padding:11px 14px 9px;border-radius:15px;border:1px solid color-mix(in srgb,var(--accent) 34%,var(--border));background:color-mix(in srgb,var(--card) 92%,transparent);backdrop-filter:blur(18px) saturate(1.2);-webkit-backdrop-filter:blur(18px) saturate(1.2);box-shadow:0 14px 40px rgba(0,0,0,.22);opacity:0;pointer-events:none;transition:opacity .22s,transform .22s;display:none}',
      '#dbLongProg.on{display:block;opacity:1;transform:translateX(-50%) translateY(0);pointer-events:auto}',
      '#dbLongProg.done{border-color:color-mix(in srgb,var(--ok) 46%,var(--border))}',
      '#dbLongProg.failed{border-color:color-mix(in srgb,var(--err) 50%,var(--border))}',
      '.db-lp-top{display:flex;align-items:center;gap:10px}',
      '.db-lp-ic{width:26px;height:26px;flex:0 0 26px;border-radius:8px;display:grid;place-items:center;background:var(--accent-soft);color:var(--accent)}',
      '.db-lp-spin{width:14px;height:14px;border-radius:50%;border:2px solid color-mix(in srgb,var(--accent) 24%,transparent);border-top-color:var(--accent);animation:dbLpSpin .8s linear infinite;display:block}',
      '.db-lp-check{display:none;font-size:13px;font-weight:700;line-height:1}',
      '#dbLongProg.done .db-lp-spin{display:none}',
      '#dbLongProg.done .db-lp-check{display:block}',
      '#dbLongProg.failed .db-lp-ic{background:var(--err-bg);color:var(--err)}',
      '#dbLongProg.done:not(.failed) .db-lp-ic{background:color-mix(in srgb,var(--ok) 16%,transparent);color:var(--ok)}',
      '.db-lp-main{flex:1;min-width:0}',
      '.db-lp-title{display:flex;align-items:center;gap:6px;font-size:12.5px;line-height:1.3}',
      '.db-lp-badge{font-size:9px;padding:1px 5px;border-radius:4px;background:var(--accent-soft);color:var(--accent);font-weight:600}',
      '.db-lp-detail{font-size:11.5px;color:var(--text2);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;margin-top:2px}',
      '.db-lp-side{text-align:right;line-height:1.25;flex:0 0 auto}',
      '.db-lp-side b{display:block;font:600 13px/1.2 var(--mono);color:var(--text);font-variant-numeric:tabular-nums}',
      '.db-lp-side span{font-size:9.5px;color:var(--faint)}',
      '.db-lp-bar{height:4px;border-radius:4px;background:var(--card2);overflow:hidden;margin-top:8px;border:1px solid var(--border2)}',
      '.db-lp-bar i{display:block;height:100%;width:0%;border-radius:4px;background:linear-gradient(90deg,var(--accent),var(--accent2));transition:width .35s ease}',
      '.db-lp-bar.indet i{width:36% !important;animation:dbLpIndet 1.25s ease-in-out infinite}',
      '.db-lp-foot{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-top:7px;font-size:10px;color:var(--faint)}',
      '@keyframes dbLpSpin{to{transform:rotate(360deg)}}',
      '@keyframes dbLpIndet{0%{transform:translateX(-110%)}100%{transform:translateX(310%)}}',

      /* 专家插件中心 */
      '.db-exp-emoji{font-size:14px;line-height:1;display:inline-block}',
      '.ec-plugin-badge{font-size:8.5px;padding:1px 4px;border-radius:4px;background:var(--accent-soft);color:var(--accent);margin-left:4px;flex:0 0 auto;font-weight:600}',
      '.db-pl-bar{display:flex;align-items:center;gap:8px;margin:0 18px 8px;padding:7px 9px;border:1px dashed color-mix(in srgb,var(--accent) 30%,var(--border));border-radius:10px;background:var(--card2);font-size:10.5px;color:var(--muted)}',
      '.db-pl-bar>span{flex:1;min-width:0}',
      '.db-pl-bar button{flex:0 0 auto;font-size:10.5px;padding:4px 9px;border-radius:7px;border:1px solid color-mix(in srgb,var(--accent) 35%,var(--border));background:var(--card);color:var(--accent);cursor:pointer;font-weight:600}',
      '.db-pl-bar button:hover{background:var(--accent-soft)}',
      '#dbPluginMask{position:fixed;inset:0;background:rgba(0,0,0,.38);backdrop-filter:blur(5px);-webkit-backdrop-filter:blur(5px);z-index:80;opacity:0;pointer-events:none;transition:opacity .18s}',
      '#dbPluginMask.on{opacity:1;pointer-events:auto}',
      '#dbPluginModal{position:fixed;left:50%;top:50%;transform:translate(-50%,-48%);z-index:81;width:min(840px,calc(100vw - 32px));max-height:min(740px,calc(100vh - 32px));display:flex;flex-direction:column;border-radius:18px;border:1px solid var(--border);background:color-mix(in srgb,var(--card) 94%,var(--bg));backdrop-filter:blur(22px) saturate(1.2);-webkit-backdrop-filter:blur(22px) saturate(1.2);box-shadow:0 24px 70px rgba(0,0,0,.32);opacity:0;pointer-events:none;transition:opacity .18s,transform .18s}',
      '#dbPluginModal.on{opacity:1;pointer-events:auto;transform:translate(-50%,-50%)}',
      '.db-pl-head{display:flex;align-items:flex-start;gap:12px;padding:16px 18px 10px}',
      '.db-pl-head b{font-size:15px;display:block}',
      '.db-pl-sub{display:block;font-size:10.5px;color:var(--muted);margin-top:3px}',
      '.db-pl-x{margin-left:auto;width:24px;height:24px;display:grid;place-items:center;border-radius:7px;cursor:pointer;color:var(--muted);font-size:18px;line-height:1;flex:0 0 auto}',
      '.db-pl-x:hover{background:var(--card2);color:var(--text)}',
      '.db-pl-repo{display:flex;gap:6px;padding:0 18px 8px;flex-wrap:wrap}',
      '.db-pl-repo input{flex:1;min-width:220px;font-size:11px;padding:7px 9px;border-radius:8px;border:1px solid var(--border);background:var(--card2);color:var(--text);font-family:var(--mono)}',
      '.db-pl-repo button,.db-pl-tools button,.db-pl-actions button,.db-pl-form button{font-size:11px;padding:6px 10px;border-radius:8px;border:1px solid var(--border);background:var(--card);color:var(--text2);cursor:pointer;line-height:1.35}',
      '.db-pl-repo button:hover,.db-pl-tools button:hover,.db-pl-actions button:hover,.db-pl-form button:hover{border-color:var(--border-h);color:var(--text);background:var(--accent-soft)}',
      '.db-pl-repo button.primary,.db-pl-actions button.primary,.db-pl-form button.primary{background:var(--accent);border-color:var(--accent);color:var(--on-accent,#fff);font-weight:600}',
      '.db-pl-repo button:disabled,.db-pl-actions button:disabled,.db-pl-form button:disabled{opacity:.5;cursor:default}',
      '.db-pl-tools{display:flex;align-items:center;gap:8px;padding:0 18px 8px;font-size:10.5px;color:var(--muted)}',
      '.db-pl-tools>span{flex:1;min-width:0;line-height:1.45}',
      '.db-pl-list{flex:1;min-height:120px;overflow:auto;padding:0 18px 14px;display:flex;flex-direction:column;gap:8px}',
      '.db-pl-card{display:flex;gap:10px;align-items:flex-start;padding:10px 11px;border:1px solid var(--border);border-radius:12px;background:var(--card2)}',
      '.db-pl-ic{width:34px;height:34px;flex:0 0 34px;border-radius:10px;display:grid;place-items:center;background:var(--card);border:1px solid var(--border);font-size:18px}',
      '.db-pl-main{flex:1;min-width:0}',
      '.db-pl-name{font-size:12.5px;font-weight:600;display:flex;align-items:center;gap:6px;flex-wrap:wrap}',
      '.db-pl-ver{font:500 9.5px/1.2 var(--mono);color:var(--faint);background:var(--card);border:1px solid var(--border);padding:1px 5px;border-radius:5px}',
      '.db-pl-tag{font-size:8.5px;padding:1px 5px;border-radius:4px;background:var(--accent-soft);color:var(--accent);font-weight:600}',
      '.db-pl-tag.ok{background:color-mix(in srgb,var(--ok) 16%,transparent);color:var(--ok)}',
      '.db-pl-meta{font-size:10px;color:var(--faint);margin-top:2px}',
      '.db-pl-desc{font-size:11px;color:var(--text2);line-height:1.5;margin-top:4px;white-space:pre-wrap;word-break:break-word}',
      '.db-pl-actions{flex:0 0 auto;display:flex;flex-direction:column;gap:5px;align-items:flex-end}',
      '.db-pl-actions button{padding:4px 9px;font-size:10.5px;white-space:nowrap}',
      '.db-pl-empty{padding:26px 12px;text-align:center;color:var(--muted);font-size:11.5px;line-height:1.7;border:1px dashed var(--border);border-radius:12px}',
      '.db-pl-form{margin:0 18px 14px;padding:11px 12px;border:1px solid var(--border);border-radius:12px;background:var(--card2);overflow:auto;max-height:58vh}',
      '.db-pl-form h4{margin:0 0 8px;font-size:12px}',
      '.db-pl-fgrid{display:grid;grid-template-columns:1fr 1fr 1fr;gap:7px}',
      '.db-pl-form label{display:flex;flex-direction:column;gap:3px;font-size:10px;color:var(--muted)}',
      '.db-pl-form input,.db-pl-form select,.db-pl-form textarea{font-size:11px;padding:6px 8px;border-radius:7px;border:1px solid var(--border);background:var(--card);color:var(--text);font-family:inherit;box-sizing:border-box;width:100%}',
      '.db-pl-form textarea{min-height:108px;resize:vertical;line-height:1.55;font-family:var(--mono);font-size:10.5px}',
      '.db-pl-form .db-pl-full{grid-column:1 / -1}',
      '.db-pl-form .db-pl-actions{flex-direction:row;align-items:center;justify-content:flex-end;margin-top:9px}',
      '.db-pl-msg{font-size:10px;color:var(--err);flex:1;line-height:1.4}'
    ].join('\n');
    (document.head || document.documentElement).appendChild(st);
  }

  var appEl = null, chatEl = null, panelEl = null;

  /* ==================== 长任务进度与完成提示 ==================== */
  var LP = {
    active: false, long: false, start: 0, timer: null, hideTimer: null,
    step: 0, max: 0, tools: 0, detail: '', phase: '', lastElapsed: 0, swarm: false,
    el: null, refs: null
  };

  function fmtDur(sec) {
    sec = Math.max(0, Math.floor(sec || 0));
    var m = Math.floor(sec / 60), s = sec % 60;
    return (m < 10 ? '0' : '') + m + ':' + (s < 10 ? '0' : '') + s;
  }

  function lpEnsure() {
    if (LP.el && document.body.contains(LP.el)) return;
    if (!chatEl) chatEl = document.getElementById('chat');
    if (!chatEl) return;
    var el = document.createElement('div');
    el.id = 'dbLongProg';
    el.setAttribute('role', 'status');
    el.setAttribute('aria-live', 'polite');
    el.innerHTML =
      '<div class="db-lp-top">' +
        '<span class="db-lp-ic"><i class="db-lp-spin"></i><span class="db-lp-check">✓</span></span>' +
        '<div class="db-lp-main">' +
          '<div class="db-lp-title"><b id="dbLpTitle">长任务进行中</b><span class="db-lp-badge" id="dbLpBadge">无人值守</span></div>' +
          '<div class="db-lp-detail" id="dbLpDetail">正在启动…</div>' +
        '</div>' +
        '<div class="db-lp-side"><b id="dbLpTime">00:00</b><span id="dbLpStep">准备中</span></div>' +
      '</div>' +
      '<div class="db-lp-bar" id="dbLpBar"><i id="dbLpFill"></i></div>' +
      '<div class="db-lp-foot"><span id="dbLpTools">工具调用 0 次</span><span id="dbLpHint">可最小化窗口，任务会在后台继续</span></div>';
    chatEl.appendChild(el);
    LP.el = el;
    LP.refs = {
      title: el.querySelector('#dbLpTitle'),
      badge: el.querySelector('#dbLpBadge'),
      detail: el.querySelector('#dbLpDetail'),
      time: el.querySelector('#dbLpTime'),
      step: el.querySelector('#dbLpStep'),
      bar: el.querySelector('#dbLpBar'),
      fill: el.querySelector('#dbLpFill'),
      tools: el.querySelector('#dbLpTools'),
      check: el.querySelector('.db-lp-check'),
      hint: el.querySelector('#dbLpHint')
    };
  }

  function lpRender() {
    if (!LP.el || !LP.refs) return;
    var r = LP.refs;
    var done = LP.el.classList.contains('done');
    var failed = LP.el.classList.contains('failed');
    var secs = LP.active ? (Date.now() - LP.start) / 1000 : Math.max(LP.lastElapsed, (Date.now() - LP.start) / 1000);
    if (done) secs = LP.lastElapsed || secs;
    r.time.textContent = fmtDur(secs);
    r.detail.textContent = LP.detail || '正在执行…';
    r.detail.title = LP.detail || '';
    r.tools.textContent = '工具调用 ' + LP.tools + ' 次';
    if (done) {
      r.title.textContent = failed ? '长任务已结束' : '长任务已完成';
      r.badge.textContent = failed ? '未完成' : '已完成';
      r.step.textContent = '用时 ' + fmtDur(secs);
      r.check.textContent = failed ? '!' : '✓';
      r.bar.classList.remove('indet');
      r.fill.style.width = '100%';
      r.hint.textContent = failed ? '可查看右侧执行记录了解原因' : '最终结果已输出到对话中';
      return;
    }
    r.title.textContent = '长任务进行中';
    r.badge.textContent = LP.swarm ? '蜂群协作' : '无人值守';
    r.hint.textContent = '可最小化窗口，任务会在后台继续';
    if (LP.max > 0) {
      var pct = Math.max(4, Math.min(97, Math.round(LP.step / LP.max * 100)));
      r.bar.classList.remove('indet');
      r.fill.style.width = pct + '%';
      r.step.textContent = (LP.swarm ? '波次 ' : '第 ') + LP.step + '/' + LP.max + (LP.swarm ? ' 波' : ' 步');
    } else {
      r.bar.classList.add('indet');
      r.step.textContent = LP.swarm ? '蜂群进行中' : '执行中';
    }
  }

  function lpStart() {
    lpEnsure();
    if (!LP.el) return;
    clearTimeout(LP.hideTimer);
    LP.active = true;
    LP.long = true;
    LP.start = Date.now();
    LP.step = 0;
    LP.max = 0;
    LP.tools = 0;
    LP.lastElapsed = 0;
    LP.swarm = false;
    LP.phase = 'start';
    LP.detail = '长任务已启动，准备执行…';
    LP.el.classList.add('on');
    LP.el.classList.remove('done', 'failed');
    if (appEl) appEl.classList.add('db-long-on');
    lpRender();
    if (LP.timer) clearInterval(LP.timer);
    LP.timer = setInterval(function () { if (LP.active) lpRender(); }, 500);
  }

  function lpFinish(ok, reason) {
    if (!LP.active) return;
    LP.active = false;
    if (LP.timer) { clearInterval(LP.timer); LP.timer = null; }
    var secs = Math.max(1, Math.round((Date.now() - LP.start) / 1000));
    LP.lastElapsed = secs;
    LP.detail = reason || (ok ? '任务已完成，最终结果已输出' : '任务已结束');
    if (LP.el) {
      LP.el.classList.add('done');
      LP.el.classList.toggle('failed', !ok);
    }
    lpRender();
    toastMsg((ok ? '长任务已完成' : '长任务已结束') + ' · 用时 ' + fmtDur(secs) + ' · 工具 ' + LP.tools + ' 次', 5200);
    clearTimeout(LP.hideTimer);
    LP.hideTimer = setTimeout(function () {
      if (LP.el && !LP.active) LP.el.classList.remove('on');
      if (appEl && !LP.active) appEl.classList.remove('db-long-on');
    }, ok ? 9000 : 6000);
  }

  function lpApplyEvent(ev) {
    if (!LP.active) return;
    if (!ev || !ev.kind) return;
    if (ev.kind === 'long_progress') {
      if (typeof ev.step === 'number') LP.step = ev.step;
      if (typeof ev.max_steps === 'number' && ev.max_steps > 0) LP.max = ev.max_steps;
      if (ev.phase) {
        LP.phase = ev.phase;
        if (['plan', 'wave', 'agent_start', 'agent_done', 'verify', 'verify_done', 'merge', 'heal'].indexOf(ev.phase) >= 0) LP.swarm = true;
      }
      if (ev.detail) LP.detail = ev.detail;
      if (typeof ev.elapsed === 'number' && ev.elapsed > LP.lastElapsed) LP.lastElapsed = ev.elapsed;
      lpRender();
    } else if (ev.kind === 'tool') {
      LP.tools += 1;
      if (LP.active) lpRender();
    } else if (ev.kind === 'swarm_agent_done') {
      LP.tools += (ev.tool_calls || 0);
      if (LP.active) lpRender();
    } else if (ev.kind === 'status' && /检查点/.test(String(ev.text || ''))) {
      LP.detail = ev.text;
      if (LP.active) lpRender();
    } else if (ev.kind === 'final' && LP.active) {
      var txt = String(ev.text || '');
      var bad = /^(模型调用失败|执行失败|已取消|计划等待审批超时)/.test(txt);
      lpFinish(!bad, bad ? '任务未完成：' + txt.slice(0, 42) : '任务已完成，最终结果已输出');
    } else if (ev.kind === 'cancel' && LP.active) {
      lpFinish(false, '已手动停止长任务');
    }
  }

  /* 包装 send / poll / cancel，长任务从发送到完成全程可见 */
  var _rawSend = api.send;
  api.send = async function (tid, text, model, atts, modeArg, expert) {
    var r = await _rawSend.apply(null, arguments);
    if (modeArg === 'long') {
      if (r && r.task_id && !r.error) {
        lpStart();
      } else if (LP.active) {
        lpFinish(false, (r && r.error) || '长任务发送失败');
      }
    } else if (LP.el && !LP.active) {
      LP.el.classList.remove('on');
      if (appEl) appEl.classList.remove('db-long-on');
      LP.long = false;
    }
    return r;
  };

  var _rawPoll = api.poll;
  api.poll = async function (tid) {
    var r = await _rawPoll.apply(null, arguments);
    try {
      if (LP.el && LP.long) {
        var evs = (r && r.events) || [];
        for (var i = 0; i < evs.length; i++) lpApplyEvent(evs[i]);
        if (r && r.done && LP.active) lpFinish(true, '任务已结束，结果已输出');
      }
    } catch (e) {}
    return r;
  };

  var _rawCancel = api.cancel;
  api.cancel = async function (tid) {
    var r = await _rawCancel.apply(null, arguments);
    if (LP.active) lpFinish(false, '已手动停止长任务');
    return r;
  };

  /* ==================== 三栏宽度拖拽 ==================== */
  var RS = { left: 260, right: 360 };

  function rsLoad() {
    try {
      var l = parseFloat(localStorage.getItem('db.railW'));
      if (isFinite(l) && l >= 190) RS.left = l;
      var r = parseFloat(localStorage.getItem('db.rightW'));
      if (isFinite(r) && r >= 260) RS.right = r;
    } catch (e) {}
  }
  function rsSave() {
    try {
      localStorage.setItem('db.railW', String(Math.round(RS.left)));
      localStorage.setItem('db.rightW', String(Math.round(RS.right)));
    } catch (e) {}
  }
  function rsClamp() {
    var vw = window.innerWidth || document.documentElement.clientWidth || 1200;
    var minChat = Math.min(420, Math.max(300, vw * 0.3));
    RS.left = Math.max(190, Math.min(480, RS.left));
    RS.right = Math.max(260, Math.min(680, RS.right));
    var maxLeft = Math.max(190, Math.min(480, vw - RS.right - minChat));
    if (RS.left > maxLeft) RS.left = maxLeft;
    var maxRight = Math.max(260, Math.min(680, vw - RS.left - minChat));
    if (RS.right > maxRight) RS.right = maxRight;
  }
  function rsApply() {
    if (!appEl) return;
    rsClamp();
    appEl.style.setProperty('--db-rail-w', Math.round(RS.left) + 'px');
    appEl.style.setProperty('--db-right-w', Math.round(RS.right) + 'px');
    if (panelEl) appEl.classList.toggle('db-panel-hidden', panelEl.classList.contains('hidden'));
  }
  function rsInstall() {
    if (!appEl || !chatEl || !panelEl) return;
    if (document.getElementById('dbResizeLeft')) return;
    var h1 = document.createElement('div');
    h1.id = 'dbResizeLeft';
    h1.className = 'db-resizer db-resizer-left';
    h1.title = '拖动调整左栏宽度（双击恢复默认）';
    appEl.insertBefore(h1, chatEl);

    var h2 = document.createElement('div');
    h2.id = 'dbResizeRight';
    h2.className = 'db-resizer db-resizer-right';
    h2.title = '拖动调整右侧面板宽度（双击恢复默认）';
    appEl.insertBefore(h2, panelEl);

    function bindHandle(el, side) {
      el.addEventListener('pointerdown', function (e) {
        if (e.button !== 0) return;
        e.preventDefault();
        var startX = e.clientX;
        var startW = side === 'left' ? RS.left : RS.right;
        el.classList.add('dragging');
        document.body.classList.add('db-resizing');
        function onMove(ev) {
          var dx = ev.clientX - startX;
          if (side === 'left') RS.left = startW + dx;
          else RS.right = startW - dx;
          rsApply();
        }
        function onUp() {
          window.removeEventListener('pointermove', onMove);
          window.removeEventListener('pointerup', onUp);
          window.removeEventListener('pointercancel', onUp);
          el.classList.remove('dragging');
          document.body.classList.remove('db-resizing');
          rsSave();
          rsApply();
        }
        window.addEventListener('pointermove', onMove);
        window.addEventListener('pointerup', onUp);
        window.addEventListener('pointercancel', onUp);
      });
      el.addEventListener('dblclick', function () {
        if (side === 'left') RS.left = 260; else RS.right = 360;
        rsSave();
        rsApply();
        toastMsg('已恢复默认栏宽', 1600);
      });
    }
    bindHandle(h1, 'left');
    bindHandle(h2, 'right');
  }

  /* ==================== 自定义工作目录 ==================== */
  function wdSetPath(p) {
    var el = document.getElementById('dbWdPath');
    if (!el) return;
    el.textContent = p || '未设置';
    el.title = (p || '') + '\n点击打开文件夹';
  }
  async function wdRefresh() {
    try {
      var p = await api.work_dir();
      if (typeof p === 'string') wdSetPath(p);
    } catch (e) {}
  }
  async function wdPick() {
    var btn = document.getElementById('dbWdPick');
    if (btn) { btn.disabled = true; btn.textContent = '选择…'; }
    try {
      var r = await api.pick_folder();
      if (r && r.ok && r.path) {
        var res = await api.set_work_dir(r.path);
        if (res && res.ok) {
          wdSetPath(res.path);
          toastMsg('工作目录已切换：' + res.path, 3600);
        } else {
          toastMsg('切换工作目录失败：' + ((res && res.error) || '未知错误'), 3600);
        }
      }
    } catch (e) {
      toastMsg('选择目录失败：' + ((e && e.message) || e), 3200);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = '选择'; }
    }
  }
  function wdEnsure() {
    if (document.getElementById('dbWorkDir')) return;
    var foot = document.querySelector('.rail-foot');
    if (!foot) return;
    /* 旧的「打开工作目录」按钮由新卡片取代，避免重复入口 */
    var ghosts = foot.querySelectorAll('.ghost');
    for (var i = 0; i < ghosts.length; i++) {
      var oc = ghosts[i].getAttribute('onclick') || '';
      if (oc.indexOf('open_work_dir') >= 0) ghosts[i].style.display = 'none';
    }
    var card = document.createElement('div');
    card.id = 'dbWorkDir';
    card.className = 'db-wd';
    card.innerHTML =
      '<div class="db-wd-row">' +
        '<span class="db-wd-ic"><svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M2 5.2h12M2 5.2V12a1 1 0 0 0 1 1h10a1 1 0 0 0 1-1V5.2M2 5.2l1.2-2h9.6L14 5.2"/></svg></span>' +
        '<div class="db-wd-info"><div class="db-wd-k">工作目录 · 产物保存位置</div><div class="db-wd-p" id="dbWdPath" title="点击打开文件夹">读取中…</div></div>' +
        '<button class="db-wd-btn" id="dbWdPick" type="button" title="选择新的工作目录">选择</button>' +
        '<button class="db-wd-btn icon" id="dbWdOpen" type="button" title="打开工作目录">↗</button>' +
      '</div>';
    foot.insertBefore(card, foot.firstChild);
    document.getElementById('dbWdPick').addEventListener('click', wdPick);
    document.getElementById('dbWdOpen').addEventListener('click', function () {
      try { api.open_work_dir(); } catch (e) {}
    });
    document.getElementById('dbWdPath').addEventListener('click', function () {
      try { api.open_work_dir(); } catch (e) {}
    });
  }

  /* ==================== 专家插件中心 ==================== */
  var PL = { repo: '', data: null, open: false, busy: false };

  function plEsc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function plEnsureEntry() {
    var drawer = document.getElementById('expertDrawer');
    if (!drawer || document.getElementById('dbPluginEntry')) return;
    var body = document.getElementById('expBody');
    if (!body) return;
    var bar = document.createElement('div');
    bar.className = 'db-pl-bar';
    bar.innerHTML = '<span>专家插件生态 · 独立 Git 仓库按需拉取，不占主程序体积</span><button id="dbPluginEntry" type="button">🧩 插件中心</button>';
    drawer.insertBefore(bar, body);
    document.getElementById('dbPluginEntry').addEventListener('click', plOpen);
  }

  function plEnsureModal() {
    if (document.getElementById('dbPluginModal')) return;
    var mask = document.createElement('div');
    mask.id = 'dbPluginMask';
    mask.addEventListener('click', plClose);
    var modal = document.createElement('div');
    modal.id = 'dbPluginModal';
    modal.setAttribute('role', 'dialog');
    modal.setAttribute('aria-modal', 'true');
    modal.innerHTML =
      '<div class="db-pl-head"><div><b>专家插件中心</b><span class="db-pl-sub">读取独立 Git 插件仓库，按需安装 / 更新；插件只包含专家提示词，不执行远程代码。</span></div><span class="db-pl-x" id="dbPlClose" title="关闭">×</span></div>' +
      '<div class="db-pl-repo"><input id="dbPlRepo" placeholder="https://gitee.com/liu-xingyuec/deepbuddy-plugins" spellcheck="false"><button id="dbPlSaveRepo" type="button">保存仓库</button><button class="primary" id="dbPlRefresh" type="button">刷新仓库</button><button id="dbPlOpenDir" type="button">插件目录</button></div>' +
      '<div class="db-pl-tools"><span id="dbPlStatus">准备读取插件仓库…</span><button id="dbPlNew" type="button">＋ 制作本地专家插件</button></div>' +
      '<div class="db-pl-list" id="dbPlList"></div>' +
      '<div class="db-pl-form" id="dbPlForm" hidden>' +
        '<h4>制作本地专家插件</h4>' +
        '<div class="db-pl-fgrid">' +
          '<label>插件 ID（可选）<input id="dbPlFId" placeholder="留空自动生成，如 my-reviewer" spellcheck="false"></label>' +
          '<label>名称 *<input id="dbPlFName" maxlength="24" placeholder="如：代码评审官"></label>' +
          '<label>版本<input id="dbPlFVer" value="1.0.0" placeholder="1.0.0"></label>' +
          '<label>分类<select id="dbPlFCat"><option>研发</option><option>数据</option><option>产品</option><option>内容</option><option>学术</option><option>专业</option><option>通用</option><option>插件</option></select></label>' +
          '<label>图标<input id="dbPlFIcon" maxlength="8" value="🧩"></label>' +
          '<label>作者<input id="dbPlFAuthor" maxlength="32" placeholder="你的名字 / 专家名"></label>' +
          '<label class="db-pl-full">一句话简介<input id="dbPlFDesc" maxlength="140" placeholder="这个专家插件擅长做什么"></label>' +
          '<label class="db-pl-full">标签（逗号分隔）<input id="dbPlFTags" placeholder="代码评审, 质量"></label>' +
          '<label class="db-pl-full">专家提示词 *<textarea id="dbPlFPrompt" maxlength="4000" placeholder="描述这个专家的身份、工作准则与交付要求（最多 4000 字）"></textarea></label>' +
        '</div>' +
        '<div class="db-pl-actions"><span class="db-pl-msg" id="dbPlFMsg"></span><button id="dbPlFCancel" type="button">取消</button><button class="primary" id="dbPlFSave" type="button">保存插件</button></div>' +
      '</div>';
    document.body.appendChild(mask);
    document.body.appendChild(modal);
    document.getElementById('dbPlClose').addEventListener('click', plClose);
    document.getElementById('dbPlRefresh').addEventListener('click', plRefresh);
    document.getElementById('dbPlSaveRepo').addEventListener('click', plSaveRepo);
    document.getElementById('dbPlOpenDir').addEventListener('click', function () { api.plugin_open_dir(); });
    document.getElementById('dbPlNew').addEventListener('click', function () { plToggleForm(true); });
    document.getElementById('dbPlFCancel').addEventListener('click', function () { plToggleForm(false); });
    document.getElementById('dbPlFSave').addEventListener('click', plSubmitLocal);
    modal.addEventListener('keydown', function (e) { if (e.key === 'Escape') plClose(); });
  }

  async function plLoadRepo() {
    try {
      var r = await api.plugin_repo_get();
      if (r && r.repo) {
        PL.repo = r.repo;
        var inp = document.getElementById('dbPlRepo');
        if (inp && !inp.value.trim()) inp.value = r.repo;
      }
    } catch (e) {}
  }

  async function plOpen() {
    plEnsureModal();
    PL.open = true;
    document.getElementById('dbPluginMask').classList.add('on');
    document.getElementById('dbPluginModal').classList.add('on');
    plToggleForm(false);
    if (!PL.repo) await plLoadRepo();
    var inp = document.getElementById('dbPlRepo');
    if (inp && !inp.value.trim()) inp.value = PL.repo;
    plRefresh();
  }

  function plClose() {
    PL.open = false;
    var m = document.getElementById('dbPluginMask'), d = document.getElementById('dbPluginModal');
    if (m) m.classList.remove('on');
    if (d) d.classList.remove('on');
  }

  function plStatus(msg) {
    var el = document.getElementById('dbPlStatus');
    if (el) el.textContent = msg;
  }

  function plRenderError(msg) {
    var list = document.getElementById('dbPlList');
    if (list) list.innerHTML = '<div class="db-pl-empty">读取仓库失败：' + plEsc(msg) + '<br>已安装的插件仍会正常出现在专家中心；检查网络或仓库地址后点「刷新仓库」重试。</div>';
  }

  async function plRefresh() {
    if (PL.busy) return;
    plEnsureModal();
    var inp = document.getElementById('dbPlRepo');
    var repo = (inp && inp.value.trim()) || PL.repo || '';
    PL.busy = true;
    var btn = document.getElementById('dbPlRefresh');
    if (btn) btn.disabled = true;
    plStatus('正在从 Git 仓库读取插件索引…');
    var list = document.getElementById('dbPlList');
    if (list) list.innerHTML = '<div class="db-pl-empty">正在读取 index.json…</div>';
    try {
      var r = await api.plugin_repo_list(repo);
      if (!r || !r.ok) { plStatus('仓库读取失败'); plRenderError((r && r.error) || '未知错误'); return; }
      PL.repo = r.repo || repo;
      if (inp) inp.value = PL.repo;
      PL.data = r;
      var all = (r.plugins || []).concat(r.local_only || []);
      plStatus('仓库已连接 · 仓库 ' + (r.plugins || []).length + ' 个' + ((r.local_only || []).length ? (' · 本地 ' + r.local_only.length + ' 个') : '') + ' · 已安装 ' + (r.installed_count || 0) + ' 个' + (r.updated ? (' · 更新于 ' + r.updated) : ''));
      if (!all.length) {
        if (list) list.innerHTML = '<div class="db-pl-empty">仓库里还没有插件。<br>点右上角「＋ 制作本地专家插件」创建第一个吧。</div>';
        return;
      }
      var html = '';
      all.forEach(function (p) {
        var tags = (p.tags || []).map(function (t) { return '<span class="db-pl-tag">' + plEsc(t) + '</span>'; }).join('');
        var badges = '';
        if (p.installed) badges += '<span class="db-pl-tag ok">已安装 ' + plEsc(p.installed_version || p.version || '') + '</span>';
        if (p.update_available) badges += '<span class="db-pl-tag">可更新 ' + plEsc(p.version || '') + '</span>';
        if (!p.from_repo && p.source === 'local') badges += '<span class="db-pl-tag">本地</span>';
        if (p.builtin_conflict) badges += '<span class="db-pl-tag">ID 冲突</span>';
        var actions = '';
        if (!p.installed) {
          actions += '<button class="primary" data-pl-act="install" data-pl-id="' + plEsc(p.id) + '"' + (p.builtin_conflict ? ' disabled' : '') + '>安装</button>';
        } else if (p.update_available && p.from_repo) {
          actions += '<button class="primary" data-pl-act="install" data-pl-id="' + plEsc(p.id) + '">更新</button>';
          actions += '<button data-pl-act="uninstall" data-pl-id="' + plEsc(p.id) + '">卸载</button>';
        } else {
          actions += '<button data-pl-act="uninstall" data-pl-id="' + plEsc(p.id) + '">卸载</button>';
        }
        html += '<div class="db-pl-card">' +
          '<span class="db-pl-ic">' + plEsc(p.icon || '🧩') + '</span>' +
          '<div class="db-pl-main">' +
            '<div class="db-pl-name">' + plEsc(p.name || p.id) + '<span class="db-pl-ver">v' + plEsc(p.version || '1.0.0') + '</span>' + badges + '</div>' +
            '<div class="db-pl-meta">' + plEsc(p.author || '匿名作者') + ' · ' + plEsc(p.category || '插件') + (tags ? ' · ' + tags : '') + '</div>' +
            '<div class="db-pl-desc">' + plEsc(p.description || '') + '</div>' +
          '</div>' +
          '<div class="db-pl-actions">' + actions + '</div>' +
        '</div>';
      });
      if (list) {
        list.innerHTML = html;
        var btns = list.querySelectorAll('button[data-pl-act]');
        for (var i = 0; i < btns.length; i++) {
          btns[i].addEventListener('click', function () {
            var b = this;
            plAction(b, b.getAttribute('data-pl-act'), b.getAttribute('data-pl-id'));
          });
        }
      }
    } catch (e) {
      plStatus('仓库读取失败');
      plRenderError((e && e.message) || String(e));
    } finally {
      PL.busy = false;
      var b2 = document.getElementById('dbPlRefresh');
      if (b2) b2.disabled = false;
    }
  }

  async function plAction(btn, act, id) {
    if (!id || btn.disabled) return;
    var old = btn.textContent;
    btn.disabled = true;
    btn.textContent = act === 'install' ? '处理中…' : '卸载中…';
    try {
      var r;
      if (act === 'install') r = await api.plugin_install(PL.repo || (document.getElementById('dbPlRepo') || {}).value || '', id);
      else r = await api.plugin_uninstall(id);
      if (r && r.ok) {
        toastMsg(act === 'install' ? '插件已安装：' + id : '插件已卸载', 2800);
        if (typeof window.loadExperts === 'function') window.loadExperts();
        await plRefresh();
      } else {
        toastMsg((act === 'install' ? '安装失败：' : '卸载失败：') + ((r && r.error) || '未知错误'), 3600);
        btn.disabled = false;
        btn.textContent = old;
      }
    } catch (e) {
      toastMsg('操作失败：' + ((e && e.message) || e), 3600);
      btn.disabled = false;
      btn.textContent = old;
    }
  }

  async function plSaveRepo() {
    var inp = document.getElementById('dbPlRepo');
    var repo = (inp && inp.value.trim()) || '';
    var btn = document.getElementById('dbPlSaveRepo');
    if (btn) btn.disabled = true;
    try {
      var r = await api.plugin_repo_set(repo);
      if (r && r.ok) {
        PL.repo = r.repo;
        if (inp) inp.value = r.repo;
        toastMsg('插件仓库已保存', 2200);
        await plRefresh();
      } else {
        toastMsg('保存失败：' + ((r && r.error) || '仓库地址不合法'), 3400);
      }
    } catch (e) {
      toastMsg('保存失败：' + ((e && e.message) || e), 3400);
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  function plToggleForm(show) {
    var f = document.getElementById('dbPlForm');
    if (!f) return;
    f.hidden = !show;
    var msg = document.getElementById('dbPlFMsg');
    if (msg) msg.textContent = '';
    if (show) {
      var n = document.getElementById('dbPlFName');
      if (n) n.focus();
    }
  }

  async function plSubmitLocal() {
    var v = function (id) { var el = document.getElementById(id); return el ? el.value.trim() : ''; };
    var msg = document.getElementById('dbPlFMsg');
    if (msg) msg.textContent = '';
    var tags = v('dbPlFTags').split(/[,，;；]/).map(function (s) { return s.trim(); }).filter(Boolean);
    var payload = {
      schema: 1, kind: 'expert', id: v('dbPlFId'), name: v('dbPlFName'), version: v('dbPlFVer') || '1.0.0',
      author: v('dbPlFAuthor'), icon: v('dbPlFIcon') || '🧩', category: v('dbPlFCat') || '插件',
      description: v('dbPlFDesc'), prompt: v('dbPlFPrompt'), tags: tags, homepage: '', min_app_version: '1.4.0'
    };
    if (!payload.name || !payload.prompt) {
      if (msg) msg.textContent = '名称和专家提示词不能为空';
      return;
    }
    var btn = document.getElementById('dbPlFSave');
    if (btn) btn.disabled = true;
    try {
      var r = await api.plugin_local_save(payload);
      if (r && r.ok) {
        toastMsg('专家插件已保存：' + ((r.plugin && r.plugin.name) || payload.name), 3000);
        ['dbPlFId', 'dbPlFName', 'dbPlFDesc', 'dbPlFTags', 'dbPlFPrompt'].forEach(function (id) { var el = document.getElementById(id); if (el) el.value = ''; });
        plToggleForm(false);
        if (typeof window.loadExperts === 'function') window.loadExperts();
        if (PL.data) await plRefresh();
      } else if (msg) {
        msg.textContent = (r && r.error) || '保存失败';
      }
    } catch (e) {
      if (msg) msg.textContent = '保存失败：' + ((e && e.message) || e);
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  /* ==================== 启动增强 ==================== */
  function bootEnhancements() {
    if (!window.__DB_NATIVE__) return;
    injectStyle();
    appEl = document.querySelector('.app');
    chatEl = document.getElementById('chat');
    panelEl = document.getElementById('panel');
    rsLoad();
    rsInstall();
    rsApply();
    wdEnsure();
    wdRefresh();
    plEnsureEntry();
    lpEnsure();
    if (panelEl && window.MutationObserver) {
      try {
        new MutationObserver(function () { rsApply(); }).observe(panelEl, { attributes: true, attributeFilter: ['class'] });
      } catch (e) {}
    }
    window.addEventListener('resize', rsApply);
    setTimeout(function () { rsApply(); wdRefresh(); }, 700);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', bootEnhancements);
  } else {
    bootEnhancements();
  }

  function announce() {
    try { window.dispatchEvent(new Event('pywebviewready')); } catch (e) {}
  }
  if (document.readyState === 'complete') {
    setTimeout(announce, 20);
  } else {
    window.addEventListener('load', function () { setTimeout(announce, 20); });
  }

  /* 破甲开关状态同步给 Rust 后端（原版只在 localStorage 里记） */
  function wrapBurst() {
    if (!window.__DB_NATIVE__) return;
    if (typeof window.toggleBurst === 'function' && !window.toggleBurst.__dbWrapped) {
      var orig = window.toggleBurst;
      var wrapped = function () {
        var r = orig.apply(this, arguments);
        setTimeout(function () {
          var on = false;
          try { on = localStorage.getItem('db.burst') === '1'; } catch (e) {}
          try { api.set_pref('burst', on); } catch (e) {}
        }, 120);
        return r;
      };
      wrapped.__dbWrapped = true;
      window.toggleBurst = wrapped;
    }
  }
  if (document.readyState === 'complete') wrapBurst();
  else window.addEventListener('load', function () { setTimeout(wrapBurst, 10); });
  setTimeout(wrapBurst, 450);
})();