# -*- coding: utf-8 -*-
"""v1.4.0-preview 任务中心前端冒烟（Playwright 无头，不弹窗）：标准版与 Rust 探索版前端共用。"""
import sys
from playwright.sync_api import sync_playwright

OK, FAIL = [], []


def check(name, cond, detail=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + (("  -> " + str(detail)) if (detail and not cond) else ""))


MOCK = r"""
(() => {
  const now = Date.now() / 1000;
  const run = {
    run_id: 'abc123def456', title: '重构项目架构并测试', status: 'done', mode: 'agent', expert: 'coder',
    model: 'deepseek-v4', started_at: now - 60, updated_at: now, finished_at: now, duration_secs: 42,
    event_count: 3, resumable: true,
    tokens: {calls: 4, prompt_tokens: 10000, cached_tokens: 6667, completion_tokens: 2345, total_tokens: 12345, cache_hit_pct: 66.7},
    cost: {currency: 'USD', estimated: 0.0123, pricing_configured: true},
    budget: {used_tokens: 12345, used_wall_secs: 42, used_cost_usd: 0.0123, pct: 24.7, over: false,
             limits: {max_tokens: 50000, max_cost_usd: 0, max_wall_secs: 0}},
    checkpoint: {step: 5, saved_at: now, available: true},
    route: {decision: 'swarm', score: 5, reasons: ['命中复杂任务关键词：重构'], suggested_workers: 3,
            tiering: {main_model: 'main', worker_model: 'fast-mini', planner: 'main', worker: 'fast-mini', audit: 'main', merge: 'main', enabled: true}},
    error: ''
  };
  const events = [
    {seq: 1, run_id: run.run_id, ts: now - 60, time: '12:00:00', kind: 'user', text: '重构项目架构并测试'},
    {seq: 2, run_id: run.run_id, ts: now - 59, time: '12:00:01', kind: 'route', decision: 'swarm', score: 5, reasons: ['命中复杂任务关键词：重构']},
    {seq: 3, run_id: run.run_id, ts: now - 18, time: '12:00:42', kind: 'final', text: '全部完成'}
  ];
  const art = {id: 'a-1', run_id: run.run_id, name: 'report.md', path: 'D:/work/report.md', kind: 'text', tool: 'write_file', size: 2048, source: 'event', created_at: now, run_title: run.title};
  const budget = {max_tokens: 50000, max_cost_usd: 0, max_wall_secs: 0, enforce: false,
                  prices: {default: {input_per_m: 2, cached_input_per_m: 0.5, output_per_m: 4}},
                  swarm_adaptive: true, swarm_worker_model: 'fast-mini'};
  const summary = {runs: 2, by_status: {done: 1, running: 1}, prompt_tokens: 10000, cached_tokens: 6667,
                   completion_tokens: 2345, total_tokens: 12345, cache_hit_pct: 66.7, total_cost_usd: 0.0123, pricing_configured: true};
  window.pywebview = {api: {
    runtime_runs: () => Promise.resolve({ok: true, runs: [run]}),
    runtime_run: () => Promise.resolve({ok: true, run: run, events: events, artifacts: [art], checkpoint: run.checkpoint, events_total: 3}),
    runtime_artifacts: () => Promise.resolve({ok: true, artifacts: [art]}),
    runtime_budget: () => Promise.resolve({ok: true, budget: budget, summary: summary}),
    runtime_budget_set: (payload) => { window.__lastBudget = payload; return Promise.resolve({ok: true, budget: payload, summary: summary}); },
    runtime_delete: () => Promise.resolve(true),
    runtime_resume: () => Promise.resolve({task_id: 'resumed001', from_checkpoint: true, step: 5}),
    open_path: () => Promise.resolve(true),
    copy_text: () => Promise.resolve(true),
  }};
})();
"""


def run_one(pg, path, tag):
    errs = []
    pg.on("pageerror", lambda e: errs.append(str(e)))
    if tag == "正式版":
        pg.add_init_script(MOCK)
        pg.goto("file:///" + path)
        pg.wait_for_timeout(900)
    else:
        # 探索版页面加载 db_bridge.js 会接管 window.pywebview，加载完成后再注入 RPC mock
        pg.goto("file:///" + path)
        pg.wait_for_timeout(700)
        pg.evaluate(MOCK)
        pg.wait_for_timeout(200)

    check(tag + " 任务中心导航入口存在", pg.evaluate("!!document.getElementById('navRuntime') && typeof window.openRuntimeCenter==='function'"))
    pg.evaluate("window.openRuntimeCenter()")
    pg.wait_for_timeout(450)
    check(tag + " 任务中心弹层打开", pg.evaluate("document.getElementById('rtMask').classList.contains('on')"))
    stats = pg.inner_text("#rtStats")
    check(tag + " 顶部统计渲染", ("运行记录" in stats and "12.3k" in stats and "66.7%" in stats), stats[:160])
    runs_txt = pg.inner_text("#rtRuns")
    check(tag + " 运行卡片渲染", ("重构项目架构并测试" in runs_txt and "swarm" in runs_txt and "恢复执行" in runs_txt), runs_txt[:200])

    pg.eval_on_selector(".rt-run button[data-act=open]", "el => el.click()")
    pg.wait_for_timeout(400)
    detail = pg.inner_text("#rtDetail")
    check(tag + " 查看回放按钮能打开详情", ("事件回放" in detail and "产物索引" in detail and "report.md" in detail), detail[:240])
    check(tag + " 详情展示路由与模型分级", ("蜂群 5.0" in detail and "fast-mini" in detail and "swarm" in detail), detail[:240])
    check(tag + " 事件回放展示事件信封", ("#1" in detail and "#3" in detail and "全部完成" in detail), detail[:300])
    check(tag + " 检查点信息展示", ("检查点" in detail and "第 5 步" in detail), detail[:240])

    pg.click(".rt-tabs button[data-rt=artifacts]")
    pg.wait_for_timeout(320)
    arts = pg.inner_text("#rtArts")
    check(tag + " 产物库标签页渲染", ("report.md" in arts and "2.0 KB" in arts), arts[:160])

    pg.click(".rt-tabs button[data-rt=budget]")
    pg.wait_for_timeout(320)
    pg.fill("#rtBMaxTok", "80000")
    pg.fill("#rtBWorker", "light-model")
    pg.click("button[onclick=\"rtSaveBudget()\"]")
    pg.wait_for_timeout(450)
    payload = pg.evaluate("window.__lastBudget")
    check(tag + " 预算保存提交新配置", bool(payload) and payload.get("max_tokens") == 80000
          and payload.get("swarm_worker_model") == "light-model"
          and payload.get("prices", {}).get("default", {}).get("input_per_m") == 2, payload)

    pg.keyboard.press("Escape")
    pg.wait_for_timeout(150)
    check(tag + " Esc 关闭任务中心", not pg.evaluate("document.getElementById('rtMask').classList.contains('on')"))
    real_errs = [e for e in errs if "Failed to fetch" not in e]
    check(tag + " 无 JS 异常", not real_errs, real_errs[:3])


with sync_playwright() as p:
    b = p.chromium.launch(headless=True)
    for path, tag in (("D:/DeepBuddy/ui.html", "正式版"), ("F:/DeepBuddy-Rust/web/index.html", "探索版")):
        pg = b.new_page(viewport={"width": 1400, "height": 900})
        run_one(pg, path, tag)
        pg.close()
    b.close()

print("\n==== %d passed, %d failed ====" % (len(OK), len(FAIL)))
sys.exit(1 if FAIL else 0)