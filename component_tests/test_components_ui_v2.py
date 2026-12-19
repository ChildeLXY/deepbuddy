# -*- coding: utf-8 -*-
"""V1.5.0 组件中心 UI 完善回归（Playwright 无头，纯本地 mock，不联网）。

覆盖：全状态徽标/按钮映射、安装进度轮询、取消、错误作业、禁用/启用、回滚、修复、
卸载、清缓存、下载源增删/非法地址校验/保存/重置、ensureComponent 四条门禁路径。
运行：python test_components_ui_v2.py  ->  退出码 0 全绿 / 1 有失败。
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

OK, FAIL = [], []


def check(name, cond, detail=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + (("  -> " + str(detail)) if (detail and not cond) else ""))


MOCK = r"""
(() => {
  window.__calls = [];
  window.__gateMode = 'need';
  var defaultSources = [{id:'official', name:'官网', url:'https://dabaifan.cn/components/', enabled:true}];
  var state = {
    ok: true, root: 'C:/Users/demo/DeepBuddy/components', app_version: '1.5.0-preview',
    installed_count: 4, installed_size: 3100000, cache_size: 120000,
    index: {fetched_at: 1766000000, source_id: 'official', from_cache: false},
    sources: JSON.parse(JSON.stringify(defaultSources)),
    jobs: {},
    components: [
      {id:'alpha', name:'Alpha 组件', summary:'已装最新', version:'1.0.0', installed:true,
       installed_version:'1.0.0', enabled:true, state:'latest', available:true, size:100,
       installed_size:2000000, permissions:['file.read'], rollback_available:false, rollback_version:''},
      {id:'beta', name:'Beta 组件', summary:'可更新', version:'2.0.0', installed:true,
       installed_version:'1.0.0', enabled:true, state:'update', available:true, size:3000000,
       installed_size:2000000, permissions:[], rollback_available:true, rollback_version:'0.9.0'},
      {id:'gamma', name:'Gamma 组件', summary:'可安装', version:'1.0.0', installed:false,
       state:'available', available:true, size:1048576, permissions:['network.access']},
      {id:'delta', name:'Delta 待发布', summary:'未打包', version:'1.0.0', installed:false,
       state:'coming_soon', available:false, size:0},
      {id:'eps', name:'Eps 本地组件', summary:'目录外已装', version:'1.2.0', installed:true,
       installed_version:'1.2.0', enabled:true, state:'local', available:false, size:100,
       installed_size:500000, permissions:[], rollback_available:false, rollback_version:''},
      {id:'zeta', name:'Zeta 已禁用', summary:'被禁用', version:'1.0.0', installed:true,
       installed_version:'1.0.0', enabled:false, state:'latest', available:true, size:100,
       installed_size:300000, permissions:[], rollback_available:false, rollback_version:''},
      {id:'kappa', name:'Kappa 备用', summary:'取消/错误场景', version:'1.0.0', installed:false,
       state:'available', available:true, size:2048000, permissions:[]}
    ]
  };
  function clone(o){ return JSON.parse(JSON.stringify(o)); }
  window.__state = state;
  window.__setJob = function(cid, patch){
    var cur = state.jobs[cid] || {};
    Object.keys(patch||{}).forEach(function(k){ cur[k] = patch[k]; });
    state.jobs[cid] = cur;
  };
  window.__resetSources = function(){ state.sources = clone(defaultSources); };
  window.pywebview = {api: {
    app_info: () => Promise.resolve({version:'1.5.0-preview', update_enabled:false}),
    check_update: () => Promise.resolve({ok:false}),
    get_pref: () => Promise.resolve(null),
    set_pref: () => Promise.resolve(true),
    components_state: () => {
      var st = clone(state);
      st.components.forEach(function(c){
        var j = st.jobs[c.id];
        if(j && j.state === 'done'){ c.installed = true; c.installed_version = c.version || c.installed_version; }
      });
      return Promise.resolve(st);
    },
    components_install: (id) => {
      window.__calls.push(['install', id]);
      var comp = state.components.filter(function(c){ return c.id === id; })[0] || {};
      state.jobs[id] = {id:id, state:'downloading', version:comp.version||'1.0.0',
        downloaded:0, total:comp.size||1048576, percent:0, error:'', source:'官网', message:'下载中'};
      return Promise.resolve({ok:true});
    },
    components_set_enabled: (id, en) => {
      window.__calls.push(['enable', id, en]);
      state.components.forEach(function(c){ if(c.id === id) c.enabled = en; });
      return Promise.resolve({ok:true, id:id, enabled:en});
    },
    components_uninstall: (id) => {
      window.__calls.push(['uninstall', id]);
      state.components = state.components.filter(function(c){ return c.id !== id; });
      delete state.jobs[id];
      return Promise.resolve({ok:true});
    },
    components_rollback: (id) => {
      window.__calls.push(['rollback', id]);
      var comp = state.components.filter(function(c){ return c.id === id; })[0];
      if(comp) comp.installed_version = '0.9.0';
      return Promise.resolve({ok:true, id:id, version:'0.9.0'});
    },
    components_repair: (id) => { window.__calls.push(['repair', id]); return Promise.resolve({ok:true}); },
    components_cancel: (id) => {
      window.__calls.push(['cancel', id]);
      if(state.jobs[id]) state.jobs[id].state = 'cancelled';
      return Promise.resolve({ok:true});
    },
    components_progress: () => Promise.resolve({ok:true, jobs:clone(state.jobs)}),
    components_check_updates: () => {
      window.__calls.push(['check']);
      var st = clone(state); st.updates = ['beta'];
      return Promise.resolve(st);
    },
    components_clean_cache: () => { window.__calls.push(['clean']); return Promise.resolve({ok:true, freed:120000}); },
    components_sources: () => Promise.resolve({ok:true, sources:clone(state.sources)}),
    components_sources_save: (items) => {
      window.__calls.push(['srcsave', items]);
      state.sources = clone(items);
      return Promise.resolve({ok:true, sources:clone(items)});
    },
    components_sources_reset: () => { window.__calls.push(['srcreset']); return Promise.resolve({ok:true, sources:clone(defaultSources)}); },
    components_gate: (cid) => {
      if(window.__gateMode === 'installed') return Promise.resolve({ok:true, installed:true, enabled:true, id:cid});
      if(window.__gateMode === 'unavailable') return Promise.resolve({ok:false, installed:false, id:cid,
        error:'「离线语音识别」需要安装可选组件，但组件库暂时不可用，请稍后到「设置 → 组件中心」重试'});
      return Promise.resolve({ok:true, installed:false, need_install:true, id:cid,
        name:'离线语音识别', summary:'本地 Whisper 离线转写', version:'1.1.2', size:89128960,
        permissions:['audio.capture']});
    }
  }};
})();
"""


def main():
    try:
        from playwright.sync_api import sync_playwright
    except Exception as e:
        check("playwright 可用", False, e)
        return finish()

    html_path = os.path.join(ROOT, "ui.html")
    with sync_playwright() as p:
        b = p.chromium.launch(headless=True)
        pg = b.new_page(viewport={"width": 1400, "height": 900})
        errs, console_errs = [], []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.on("console", lambda m: console_errs.append(m.text) if m.type == "error" else None)
        pg.add_init_script(MOCK)
        pg.goto("file:///" + html_path.replace("\\", "/"))
        pg.wait_for_timeout(1000)

        # 打开组件中心
        pg.evaluate("document.querySelector('.brand').click()")
        pg.wait_for_timeout(250)
        pg.click("#ccTabBtn")
        pg.wait_for_timeout(600)
        txt = pg.inner_text("#ccList")

        check("列表渲染全部 7 个组件", all(k in txt for k in
              ("Alpha 组件", "Beta 组件", "Gamma 组件", "Delta 待发布", "Eps 本地组件", "Zeta 已禁用", "Kappa 备用")), txt[:300])

        # ---- 状态徽标 / 按钮映射 ----
        check("latest 徽标：✓ 最新", "✓ 最新" in txt, txt[:300])
        check("update 徽标：可更新到 v2.0.0", "可更新到 v2.0.0" in txt, txt[:300])
        check("available 徽标：可安装", txt.count("可安装") >= 2, txt[:300])
        check("coming_soon 徽标：待发布", "待发布" in txt, txt[:300])
        check("local 徽标：本地组件", "本地组件" in txt, txt[:300])
        check("禁用组件徽标：已禁用", "已禁用" in txt, txt[:300])

        soon_disabled = pg.evaluate(
            "var it=document.querySelector('#ccList .cc-item[data-id=\"delta\"]');"
            "var btn=it.querySelector('button'); !btn && it.innerText.includes('待发布') || (btn.disabled && btn.textContent.trim()==='待发布')")
        check("coming_soon 安装按钮禁用且文案待发布", bool(soon_disabled), pg.inner_text("#ccList"))

        upd_btn = pg.eval_on_selector('#ccList .cc-item[data-id="beta"] button[data-act="install"]', "el => el.textContent.trim()")
        check("update 组件显示更新到 v2.0.0 按钮", upd_btn == "更新到 v2.0.0", upd_btn)

        # ---- 禁用 / 启用切换 ----
        pg.eval_on_selector('#ccList .cc-item[data-id="zeta"] button[data-act="toggle"]', "el => el.click()")
        pg.wait_for_timeout(350)
        calls = pg.evaluate("window.__calls")
        check("点击启用调用 components_set_enabled(true)", ["enable", "zeta", True] in calls, calls)
        zeta_state = pg.evaluate(
            "var it=document.querySelector('#ccList .cc-item[data-id=\"zeta\"]');"
            "!it.querySelector('.cc-badge.disabled') && it.querySelector('button[data-act=\"toggle\"]').textContent.trim()==='禁用'")
        check("启用后出现「禁用」按钮且无已禁用徽标", bool(zeta_state), pg.inner_text('#ccList .cc-item[data-id="zeta"]'))

        pg.eval_on_selector('#ccList .cc-item[data-id="alpha"] button[data-act="toggle"]', "el => el.click()")
        pg.wait_for_timeout(350)
        calls = pg.evaluate("window.__calls")
        check("点击禁用调用 components_set_enabled(false)", ["enable", "alpha", False] in calls, calls)
        alpha_txt = pg.inner_text('#ccList .cc-item[data-id="alpha"]')
        check("禁用后显示已禁用徽标与启用按钮", "已禁用" in alpha_txt and "启用" in alpha_txt, alpha_txt)

        # ---- 回滚 / 修复 / 卸载 ----
        pg.eval_on_selector('#ccList .cc-item[data-id="beta"] button[data-act="rollback"]', "el => el.click()")
        pg.wait_for_timeout(300)
        calls = pg.evaluate("window.__calls")
        check("点击回滚调用 components_rollback", ["rollback", "beta"] in calls, calls)
        beta_txt = pg.inner_text('#ccList .cc-item[data-id="beta"]')
        check("回滚后显示旧版本 v0.9.0", "v0.9.0" in beta_txt, beta_txt)

        pg.eval_on_selector('#ccList .cc-item[data-id="beta"] button[data-act="repair"]', "el => el.click()")
        pg.wait_for_timeout(300)
        calls = pg.evaluate("window.__calls")
        check("点击修复调用 components_repair", ["repair", "beta"] in calls, calls)

        pg.eval_on_selector('#ccList .cc-item[data-id="beta"] button[data-act="uninstall"]', "el => el.click()")
        pg.wait_for_timeout(300)
        calls = pg.evaluate("window.__calls")
        check("点击卸载调用 components_uninstall", ["uninstall", "beta"] in calls, calls)
        check("卸载后列表不再含 Beta", "Beta 组件" not in pg.inner_text("#ccList"), pg.inner_text("#ccList")[:200])

        # ---- 安装进度：0 → 50 → 100 → done，轮询停止 ----
        pg.eval_on_selector('#ccList .cc-item[data-id="gamma"] button[data-act="install"]', "el => el.click()")
        pg.wait_for_timeout(300)
        calls = pg.evaluate("window.__calls")
        check("点击安装调用 components_install", ["install", "gamma"] in calls, calls)

        pg.evaluate("window.__setJob('gamma', {percent:0, downloaded:0, message:'下载中'})")
        pg.wait_for_timeout(900)
        g0 = pg.eval_on_selector('#ccList .cc-item[data-id="gamma"] .cc-prog i', "el => el.style.width")
        check("进度 0% 已渲染", g0 == "0%", g0)

        pg.evaluate("window.__setJob('gamma', {percent:50, downloaded:524288, message:'下载中'})")
        pg.wait_for_timeout(900)
        g50 = pg.eval_on_selector('#ccList .cc-item[data-id="gamma"] .cc-prog i', "el => el.style.width")
        check("进度 50% 已渲染", g50 == "50%", g50)

        pg.evaluate("window.__setJob('gamma', {percent:100, downloaded:1048576, state:'done', message:'安装完成'})")
        pg.wait_for_timeout(1200)
        gamma_item = pg.inner_text('#ccList .cc-item[data-id="gamma"]')
        g_done = pg.evaluate("var it=document.querySelector('#ccList .cc-item[data-id=\"gamma\"]'); !it.querySelector('.cc-prog')")
        check("安装完成后进度条移除（轮询已停止）", bool(g_done), gamma_item[:200])
        check("完成后徽标为 ✓ 最新", "✓ 最新" in gamma_item, gamma_item[:200])

        # ---- 取消 → cancelled ----
        pg.eval_on_selector('#ccList .cc-item[data-id="kappa"] button[data-act="install"]', "el => el.click()")
        pg.wait_for_timeout(300)
        pg.eval_on_selector('#ccList .cc-item[data-id="kappa"] button[data-act="cancel"]', "el => el.click()")
        pg.wait_for_timeout(500)
        calls = pg.evaluate("window.__calls")
        check("取消调用 components_cancel", ["cancel", "kappa"] in calls, calls)
        kappa_txt = pg.inner_text('#ccList .cc-item[data-id="kappa"]')
        check("取消后显示已取消状态", "已取消" in kappa_txt, kappa_txt[:200])

        # ---- error 作业展示中文错误 ----
        pg.evaluate("window.__setJob('kappa', {state:'error', error:'签名校验失败：SHA256 不匹配'})")
        pg.click("#ccCheckBtn")
        pg.wait_for_timeout(500)
        kappa_err = pg.inner_text('#ccList .cc-item[data-id="kappa"]')
        check("错误作业展示后端错误信息", "签名校验失败" in kappa_err, kappa_err[:200])

        # ---- 清理缓存 ----
        pg.click("#ccCleanBtn")
        pg.wait_for_timeout(400)
        msg = pg.inner_text("#ccMsg")
        check("清理缓存提示释放大小", "已清理缓存" in msg and "KB" in msg, msg)

        # ---- 下载源：展开 / 非法地址报错 / 保存 / 重置 ----
        pg.click("#ccSrcBtn")
        pg.wait_for_timeout(200)
        src_ok = pg.evaluate("!document.getElementById('ccSrcBox').hidden && !!document.querySelector('#ccSrcList .cc-src-name') && document.querySelector('#ccSrcList .cc-src-name').value === '官网'")
        check("下载源面板展开并渲染现有源", bool(src_ok), pg.inner_text("#ccSrcList")[:120])

        before = len(pg.evaluate("window.__calls.filter(function(c){return c[0]==='srcsave'})"))
        pg.fill("#ccSrcUrl", "ftp://bad.example.com/components/")
        pg.fill("#ccSrcName", "非法镜像")
        pg.click("#ccSrcAddBtn")
        pg.wait_for_timeout(120)
        msg = pg.inner_text("#ccMsg")
        check("非法地址添加被拦截并提示中文", "http:// 或 https://" in msg, msg)
        after = len(pg.evaluate("window.__calls.filter(function(c){return c[0]==='srcsave'})"))
        check("非法地址未触发后端保存", after == before, (before, after))

        pg.fill("#ccSrcUrl", "https://mirror.example.com/components/")
        pg.fill("#ccSrcName", "备用镜像")
        pg.click("#ccSrcAddBtn")
        pg.wait_for_timeout(120)
        pg.click("#ccSrcSaveBtn")
        pg.wait_for_timeout(400)
        calls = pg.evaluate("window.__calls")
        saved = [c for c in calls if c[0] == "srcsave"]
        check("合法镜像保存提交完整清单（2 个源）", bool(saved) and len(saved[-1][1]) == 2
              and any(s.get("url") == "https://mirror.example.com/components/" for s in saved[-1][1]), saved[-1] if saved else saved)

        pg.click("#ccSrcResetBtn")
        pg.wait_for_timeout(300)
        reset_name = pg.evaluate("document.querySelector('#ccSrcList .cc-src-name').value")
        check("恢复默认后回到官方源", reset_name == "官网", reset_name)

        pg.evaluate("document.getElementById('prefs').close()")
        pg.wait_for_timeout(150)

        # ---- 门禁：已安装直接放行 ----
        pg.evaluate("window.__gateMode = 'installed'")
        pg.evaluate("void window.ensureComponent('voice-input').then(v => { window.__gateResult = v; })")
        pg.wait_for_timeout(300)
        check("已安装组件门禁直接放行 true", pg.evaluate("window.__gateResult === true") is True,
              pg.evaluate("window.__gateResult"))
        check("已安装路径不打开门禁弹窗", pg.evaluate("!document.getElementById('compGate').open") is True)

        # ---- 门禁：暂不启用 → false ----
        pg.evaluate("window.__gateMode = 'need'")
        pg.evaluate("void window.ensureComponent('voice-input').then(v => { window.__gateResult = v; })")
        pg.wait_for_timeout(350)
        check("弹窗打开并展示组件名", pg.evaluate("document.getElementById('compGate').open") is True
              and "启用离线语音识别" in pg.inner_text("#cgTitle"), pg.inner_text("#cgTitle"))
        check("弹窗展示大小与权限", "85.0 MB" in pg.inner_text("#cgMeta") and "audio.capture" in pg.inner_text("#cgMeta"),
              pg.inner_text("#cgMeta"))
        pg.click("#cgNo")
        pg.wait_for_timeout(350)
        check("点暂不启用 → ensureComponent 返回 false", pg.evaluate("window.__gateResult === false") is True,
              pg.evaluate("window.__gateResult"))
        check("取消后弹窗已关闭", pg.evaluate("!document.getElementById('compGate').open") is True)

        # ---- 门禁：下载并启用 → install + progress → true ----
        pg.evaluate("void window.ensureComponent('voice-input').then(v => { window.__gateResult = v; })")
        pg.wait_for_timeout(350)
        check("再次弹窗打开", pg.evaluate("document.getElementById('compGate').open") is True)
        pg.click("#cgYes")
        pg.wait_for_timeout(300)
        calls = pg.evaluate("window.__calls")
        check("点下载并启用调用 components_install", ["install", "voice-input"] in calls, calls)

        pg.evaluate("window.__setJob('voice-input', {percent:0, downloaded:0, message:'下载中'})")
        pg.wait_for_timeout(800)
        pg.evaluate("window.__setJob('voice-input', {percent:60, downloaded:53477376, message:'下载中'})")
        pg.wait_for_timeout(800)
        pg.evaluate("window.__setJob('voice-input', {percent:100, downloaded:89128960, state:'done', message:'安装完成'})")
        pg.wait_for_timeout(1000)
        check("安装完成后门禁返回 true", pg.evaluate("window.__gateResult === true") is True,
              pg.evaluate("window.__gateResult"))
        check("成功后弹窗已关闭", pg.evaluate("!document.getElementById('compGate').open") is True)

        # ---- 门禁：组件库不可用 → false + 中文错误 ----
        pg.evaluate("window.__gateMode = 'unavailable'")
        pg.evaluate("void window.ensureComponent('voice-input').then(v => { window.__gateResult = v; })")
        pg.wait_for_timeout(350)
        check("组件库不可用门禁返回 false", pg.evaluate("window.__gateResult === false") is True,
              pg.evaluate("window.__gateResult"))
        toast_txt = pg.inner_text("#toast")
        check("不可用路径展示中文错误提示", "组件库暂时不可用" in toast_txt, toast_txt)

        real_errs = [e for e in errs if "Failed to fetch" not in e]
        check("全程无 pageerror JS 异常", not real_errs, real_errs[:3])
        check("全程无 console error", not console_errs, console_errs[:3])
        pg.close()
        b.close()
    return finish()


def finish():
    print("\n==== %d passed, %d failed ====" % (len(OK), len(FAIL)))
    if FAIL:
        print("FAILED:", FAIL)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
