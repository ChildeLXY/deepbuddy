# -*- coding: utf-8 -*-
"""V1.5.0 组件中心前端冒烟（Playwright 无头，不弹窗）+ Api 接线静态检查。"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

OK, FAIL = [], []


def check(name, cond, detail=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + (("  -> " + str(detail)) if (detail and not cond) else ""))


MOCK = r"""
(() => {
  window.__calls = [];
  var state = {
    ok: true, root: 'C:/Users/demo/DeepBuddy/components', app_version: '1.5.0-preview',
    installed_count: 2, installed_size: 5000000, cache_size: 120000,
    index: {fetched_at: 1766000000, source_id: 'official', from_cache: false},
    sources: [{id: 'official', name: '官网', url: 'https://dabaifan.cn/components/', enabled: true}],
    jobs: {},
    components: [
      {id: 'alpha', name: 'Alpha 组件', summary: '已装最新的组件', version: '1.0.0', installed: true,
       installed_version: '1.0.0', enabled: true, state: 'latest', available: true, size: 100,
       installed_size: 2000000, permissions: ['file.read'], rollback_available: false, rollback_version: ''},
      {id: 'beta', name: 'Beta 组件', summary: '有更新的组件', version: '2.0.0', installed: true,
       installed_version: '1.0.0', enabled: true, state: 'update', available: true, size: 3000000,
       installed_size: 2000000, permissions: [], rollback_available: true, rollback_version: '0.9.0'},
      {id: 'gamma', name: 'Gamma 组件', summary: '可安装的组件', version: '1.0.0', installed: false,
       state: 'available', available: true, size: 1048576, permissions: ['network.access']},
      {id: 'demo', name: 'Demo 未发布', summary: '还没打包', version: '1.0.0', installed: false,
       state: 'coming_soon', available: false, size: 0}
    ]
  };
  function clone(o){ return JSON.parse(JSON.stringify(o)); }
  window.pywebview = {api: {
    app_info: () => Promise.resolve({version: '1.5.0-preview', update_enabled: false}),
    check_update: () => Promise.resolve({ok: false}),
    get_pref: () => Promise.resolve(null),
    set_pref: () => Promise.resolve(true),
    components_state: () => Promise.resolve(clone(state)),
    components_install: (id) => { window.__calls.push(['install', id]); return Promise.resolve({ok: true}); },
    components_set_enabled: (id, en) => {
      window.__calls.push(['enable', id, en]);
      state.components.forEach(function(c){ if(c.id === id) c.enabled = en; });
      return Promise.resolve({ok: true, id: id, enabled: en});
    },
    components_uninstall: (id) => { window.__calls.push(['uninstall', id]); return Promise.resolve({ok: true}); },
    components_rollback: (id) => { window.__calls.push(['rollback', id]); return Promise.resolve({ok: true, version: '0.9.0'}); },
    components_repair: (id) => { window.__calls.push(['repair', id]); return Promise.resolve({ok: true}); },
    components_cancel: (id) => Promise.resolve({ok: true}),
    components_progress: () => Promise.resolve({ok: true, jobs: {}}),
    components_check_updates: () => {
      window.__calls.push(['check']);
      var st = clone(state); st.updates = ['beta'];
      return Promise.resolve(st);
    },
    components_clean_cache: () => { window.__calls.push(['clean']); return Promise.resolve({ok: true, freed: 120000}); },
    components_sources: () => Promise.resolve({ok: true, sources: state.sources}),
    components_sources_save: (items) => { window.__calls.push(['srcsave', items]); state.sources = clone(items); return Promise.resolve({ok: true, sources: items}); },
    components_sources_reset: () => Promise.resolve({ok: true, sources: state.sources}),
    components_gate: (cid) => Promise.resolve({ok: true, installed: false, need_install: true, id: cid,
      name: '离线语音识别', summary: '本地 Whisper 离线转写', version: '1.1.2', size: 89128960,
      permissions: ['audio.capture']})
  }};
})();
"""


def main():
    # ---------- 1. 静态检查：Api 方法与 UI 关键元素 ----------
    _out, _err = sys.stdout, sys.stderr
    import deepbuddy as db
    sys.stdout, sys.stderr = _out, _err
    for meth in ("components_state", "components_check_updates", "components_install", "components_cancel",
                 "components_progress", "components_uninstall", "components_set_enabled", "components_rollback",
                 "components_repair", "components_clean_cache", "components_sources", "components_sources_save",
                 "components_sources_reset", "components_gate"):
        check("Api 含 " + meth, hasattr(db.Api, meth))
    html = open(os.path.join(HERE, "ui.html"), encoding="utf-8").read()
    for tok in ('id="compCenter"', 'id="ccTabBtn"', 'id="ccList"', 'id="ccCheckBtn"', 'id="ccCleanBtn"',
                'id="ccSrcBtn"', 'id="ccSrcBox"', 'id="ccSrcSaveBtn"', 'id="compGate"', 'id="cgYes"', 'id="cgNo"',
                "components_state", "components_check_updates", "components_install", "components_progress",
                "components_gate", "window.ensureComponent", "检查全部更新", "管理下载源", "清理缓存",
                "下载并启用", "暂不启用", "组件中心"):
        check("UI 含 " + tok, tok in html)
    # 组件中心 section 里不能出现 class="link"（设置面板的 links 数组按下标绑定，不能被插队）
    seg = html[html.find('id="compCenter"'):html.find('<section hidden><h2>关于 DeepBuddy</h2>')]
    check("组件中心不含 class=link（不干扰设置面板链接绑定）", seg and 'class="link"' not in seg)
    check("ensureComponent 已接入语音输入入口",
          "await window.ensureComponent('voice-input')" in html)
    # Api 读接口真实调用（只读，不写用户配置）
    _out, _err = sys.stdout, sys.stderr
    st = db.Api().components_state()
    sys.stdout, sys.stderr = _out, _err
    check("Api.components_state 返回可用状态",
          st.get("ok") is True and isinstance(st.get("components"), list) and len(st["components"]) >= 6
          and isinstance(st.get("sources"), list) and len(st["sources"]) >= 2, st)
    _out, _err = sys.stdout, sys.stderr
    pr = db.Api().components_progress()
    sys.stdout, sys.stderr = _out, _err
    check("Api.components_progress 返回 jobs", pr.get("ok") is True and isinstance(pr.get("jobs"), dict), pr)

    # ---------- 2. Playwright 无头冒烟 ----------
    try:
        from playwright.sync_api import sync_playwright
    except Exception as e:
        check("playwright 可用", False, e)
        return finish()

    with sync_playwright() as p:
        b = p.chromium.launch(headless=True)
        pg = b.new_page(viewport={"width": 1400, "height": 900})
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.add_init_script(MOCK)
        pg.goto("file:///" + os.path.join(HERE, "ui.html").replace("\\", "/"))
        pg.wait_for_timeout(1000)

        pg.evaluate("document.querySelector('.brand').click()")
        pg.wait_for_timeout(250)
        check("设置对话框打开", pg.evaluate("document.getElementById('prefs').open") is True)
        pg.click("#ccTabBtn")
        pg.wait_for_timeout(600)
        check("组件中心标签页可见", pg.evaluate("!document.getElementById('compCenter').hidden") is True)
        txt = pg.inner_text("#ccList")
        check("组件列表渲染出 4 个组件", all(k in txt for k in ("Alpha 组件", "Beta 组件", "Gamma 组件", "Demo 未发布")), txt[:200])
        check("状态徽标：最新/可更新/可安装/待发布",
              all(k in txt for k in ("✓ 最新", "可更新到 v2.0.0", "可安装", "待发布")), txt[:400])
        check("汇总显示已安装数量与占用", "已安装 2 个组件" in pg.inner_text("#ccSummary"), pg.inner_text("#ccSummary"))
        check("已装组件有禁用/修复/卸载/回滚按钮", all(k in txt for k in ("禁用", "修复", "卸载", "回滚到 v0.9.0")), txt[:500])

        # 安装 gamma
        pg.eval_on_selector('#ccList .cc-item[data-id="gamma"] button[data-act="install"]', "el => el.click()")
        pg.wait_for_timeout(300)
        calls = pg.evaluate("window.__calls")
        check("点击安装调用 components_install", ["install", "gamma"] in calls, calls)

        # 更新 beta
        pg.eval_on_selector('#ccList .cc-item[data-id="beta"] button[data-act="install"]', "el => el.click()")
        pg.wait_for_timeout(300)
        calls = pg.evaluate("window.__calls")
        check("点击更新调用 components_install", ["install", "beta"] in calls, calls)

        # 禁用 alpha
        pg.eval_on_selector('#ccList .cc-item[data-id="alpha"] button[data-act="toggle"]', "el => el.click()")
        pg.wait_for_timeout(350)
        calls = pg.evaluate("window.__calls")
        check("点击禁用调用 components_set_enabled(false)", ["enable", "alpha", False] in calls, calls)
        txt2 = pg.inner_text("#ccList")
        check("禁用后界面出现「已禁用」与「启用」按钮", "已禁用" in txt2 and "启用" in txt2, txt2[:300])

        # 回滚 beta
        pg.eval_on_selector('#ccList .cc-item[data-id="beta"] button[data-act="rollback"]', "el => el.click()")
        pg.wait_for_timeout(300)
        calls = pg.evaluate("window.__calls")
        check("点击回滚调用 components_rollback", ["rollback", "beta"] in calls, calls)

        # 修复 beta
        pg.eval_on_selector('#ccList .cc-item[data-id="beta"] button[data-act="repair"]', "el => el.click()")
        pg.wait_for_timeout(300)
        calls = pg.evaluate("window.__calls")
        check("点击修复调用 components_repair", ["repair", "beta"] in calls, calls)

        # 卸载 beta
        pg.eval_on_selector('#ccList .cc-item[data-id="beta"] button[data-act="uninstall"]', "el => el.click()")
        pg.wait_for_timeout(300)
        calls = pg.evaluate("window.__calls")
        check("点击卸载调用 components_uninstall", ["uninstall", "beta"] in calls, calls)

        # 检查全部更新
        pg.click("#ccCheckBtn")
        pg.wait_for_timeout(500)
        msg = pg.inner_text("#ccMsg")
        check("检查全部更新后提示发现 1 个可更新组件", "1 个可更新" in msg, msg)

        # 清理缓存
        pg.click("#ccCleanBtn")
        pg.wait_for_timeout(400)
        msg = pg.inner_text("#ccMsg")
        check("清理缓存提示释放大小", "已清理缓存" in msg and "KB" in msg, msg)

        # 下载源管理
        pg.click("#ccSrcBtn")
        pg.wait_for_timeout(200)
        src_ok = pg.evaluate("!document.getElementById('ccSrcBox').hidden && !!document.querySelector('#ccSrcList .cc-src-name') && document.querySelector('#ccSrcList .cc-src-name').value === '官网' && document.querySelector('#ccSrcList .cc-src-url').value === 'https://dabaifan.cn/components/'")
        check("下载源管理展开并渲染现有源", bool(src_ok), pg.inner_text("#ccSrcList")[:120])
        pg.fill("#ccSrcUrl", "https://mirror.example.com/components/")
        pg.fill("#ccSrcName", "备用镜像")
        pg.click("#ccSrcAddBtn")
        pg.wait_for_timeout(120)
        pg.click("#ccSrcSaveBtn")
        pg.wait_for_timeout(400)
        calls = pg.evaluate("window.__calls")
        saved = [c for c in calls if c[0] == "srcsave"]
        check("保存下载源提交完整清单（含新加镜像）",
              bool(saved) and len(saved[0][1]) == 2
              and any(s.get("url") == "https://mirror.example.com/components/" and s.get("name") == "备用镜像"
                      for s in saved[0][1]), saved)
        # 删除一行再保存
        pg.eval_on_selector("#ccSrcList .cc-src-del", "el => el.click()")
        pg.wait_for_timeout(120)
        pg.click("#ccSrcSaveBtn")
        pg.wait_for_timeout(400)
        calls = pg.evaluate("window.__calls")
        saved = [c for c in calls if c[0] == "srcsave"]
        check("删除下载源后保存只剩 1 个", len(saved) >= 2 and len(saved[-1][1]) == 1, saved[-1] if saved else saved)

        pg.evaluate("document.getElementById('prefs').close()")
        pg.wait_for_timeout(150)

        # 首次使用门禁弹窗
        pg.evaluate("void (window.ensureComponent('voice-input').then(v => { window.__gateResult = v; }))")
        pg.wait_for_timeout(350)
        check("门禁弹窗打开并展示组件名", pg.evaluate("document.getElementById('compGate').open") is True
              and "启用离线语音识别" in pg.inner_text("#cgTitle"), pg.inner_text("#cgTitle"))
        check("门禁弹窗展示大小与权限", "85.0 MB" in pg.inner_text("#cgMeta") and "audio.capture" in pg.inner_text("#cgMeta"),
              pg.inner_text("#cgMeta"))
        pg.click("#cgNo")
        pg.wait_for_timeout(350)
        check("点暂不启用 → ensureComponent 返回 false", pg.evaluate("window.__gateResult === false") is True,
              pg.evaluate("window.__gateResult"))

        real_errs = [e for e in errs if "Failed to fetch" not in e]
        check("无 JS 异常", not real_errs, real_errs[:3])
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