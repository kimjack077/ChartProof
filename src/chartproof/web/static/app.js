/* ChartProof 本地网页版前端：原生 JS，无构建步骤、离线可用。 */
(function () {
  "use strict";

  const mainEl = document.getElementById("main");
  const toastEl = document.getElementById("toast");
  const modalRoot = document.getElementById("modalRoot");
  const busyEl = document.getElementById("busy");
  const busyText = document.getElementById("busyText");

  const CONCLUSION_BADGE = {
    "不合格": "badge-danger",
    "待人工复核": "badge-warn",
    "无法校对": "badge-muted",
    "未发现已配置规则问题": "badge-ok",
    "未校对": "badge-muted",
  };
  const SEVERITY_CLASS = { "严重": "sev-high", "警告": "sev-mid", "提示": "sev-low" };
  const SEVERITY_BADGE = { "严重": "badge-danger", "警告": "badge-warn", "提示": "badge-info" };
  const ISSUE_STATUS = { pending: "待处理", done: "已处理", ignored: "无需处理" };
  const RULE_STATUS = { hit: "命中", miss: "未命中", skipped: "跳过", needs_review: "待复核", hint: "提示", manual_only: "仅人工检查", error: "执行失败" };
  const PROFILE_LABELS = {
    analgesia: "无痛分娩",
    critical: "下病重或转 ICU",
    surgery: "有手术",
    newborn_transfer: "新生儿转科",
    discharged: "已出院",
  };
  const DOCTYPE_TIER = { L1: "badge-ok", L2: "badge-warn", L3: "badge-muted" };

  const state = {
    overview: null,
    cases: [],
    filters: { keyword: "", conclusion: "", delivery: "", sort: "new" },
    selectedCaseIds: new Set(),
    view: "workbench",
    caseId: null,
    workspace: null,
    selectedDocId: null,
    docDetail: null,
    pageIndex: 1,
    showBlocks: true,
    selectedBlockId: null,
    rightTab: "issues",
    issueFilter: "all",
    highlightIssueId: null,
    highlightBBox: null,
    rules: null,
    ruleKeyword: "",
    ruleTier: "",
    templates: null,
    settings: null,
    backups: null,
    logs: [],
    aiCalls: null,
    aiBaselineSeq: 0,
    aiLiveSnapshot: null,
  };
  let aiLiveTimer = null;

  // ------------------------------------------------------------------ 工具
  function esc(v) {
    return String(v === null || v === undefined ? "" : v).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }

  function fmtTime(v) {
    if (!v) return "—";
    return String(v).replace("T", " ").slice(0, 19);
  }

  function fmtMin(v) {
    if (v === null || v === undefined) return "—";
    const n = Number(v);
    if (!Number.isFinite(n)) return String(v);
    return n < 60 ? `${Math.round(n)} 分钟` : `${(n / 60).toFixed(1)} 小时`;
  }

  function toast(msg, type) {
    toastEl.textContent = msg;
    toastEl.className = "toast" + (type === "err" ? " err" : "");
    clearTimeout(toast._timer);
    toast._timer = setTimeout(() => toastEl.classList.add("hidden"), 4200);
  }

  function showBusy(text) {
    busyText.textContent = text || "处理中…";
    busyEl.classList.remove("hidden");
  }

  function hideBusy() {
    busyEl.classList.add("hidden");
  }

  function renderAiLive(snapshot) {
    const box = document.getElementById("aiLiveBox");
    const meta = document.getElementById("aiLiveMeta");
    const pre = document.getElementById("aiLiveText");
    if (!box || !meta || !pre) return;
    const baseline = state.aiBaselineSeq || 0;
    const active = (snapshot.active || []).filter((x) => x.seq > baseline);
    const recent = (snapshot.recent || []).filter((x) => x.seq > baseline);
    const item = active.length ? active[active.length - 1] : recent[0];
    if (!item) {
      box.classList.add("hidden");
      return;
    }
    box.classList.remove("hidden");
    const statusText = item.status === "running" ? "分析中" : item.status === "ok" ? "已完成" : "调用失败";
    const usage = item.usage || null;
    const tokenText = usage ? ` ｜ tokens 输入 ${usage.prompt_tokens} / 输出 ${usage.completion_tokens} / 合计 ${usage.total_tokens}` : "";
    const modelText = `${item.provider ? item.provider + " / " : ""}${item.model || "等待分配模型…"}`;
    meta.textContent = `大模型${statusText}：${item.label || item.call_type || ""} ｜ 模型 ${modelText}${tokenText}${item.error ? " ｜ " + item.error : ""}`;
    pre.textContent = item.text || (item.status === "running" ? "已发送请求，等待模型返回…" : "（无输出内容）");
    pre.scrollTop = pre.scrollHeight;
  }

  async function pollAiLive() {
    try {
      const snap = await api("/api/ai/live");
      state.aiLiveSnapshot = snap;
      if (!busyEl.classList.contains("hidden")) renderAiLive(snap);
    } catch (e) {
      /* 忽略轮询失败，不影响主流程 */
    }
  }

  function startAiLivePolling() {
    if (aiLiveTimer) return;
    aiLiveTimer = setInterval(pollAiLive, 500);
  }

  function stopAiLivePolling() {
    if (aiLiveTimer) {
      clearInterval(aiLiveTimer);
      aiLiveTimer = null;
    }
  }

  async function withBusy(text, fn) {
    showBusy(text);
    await new Promise((r) => setTimeout(r, 40));
    try {
      const live = await api("/api/ai/live");
      state.aiLiveSnapshot = live;
      state.aiBaselineSeq = live.seq || 0;
      renderAiLive(live);
    } catch (e) {
      state.aiBaselineSeq = 0;
    }
    startAiLivePolling();
    try {
      return await fn();
    } finally {
      stopAiLivePolling();
      const box = document.getElementById("aiLiveBox");
      if (box) box.classList.add("hidden");
      hideBusy();
    }
  }

  async function api(path, options) {
    const res = await fetch(path, options || {});
    const ct = res.headers.get("content-type") || "";
    let data = null;
    if (ct.includes("application/json")) {
      data = await res.json().catch(() => null);
    }
    if (!res.ok) {
      throw new Error((data && data.error) || `请求失败（${res.status}）`);
    }
    return data;
  }

  function apiJson(path, method, body) {
    return api(path, { method: method || "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
  }

  async function copyText(text) {
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
        return true;
      }
    } catch (e) {
      /* fall through */
    }
    try {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand("copy");
      document.body.removeChild(ta);
      return ok;
    } catch (e) {
      return false;
    }
  }

  // ------------------------------------------------------------------ 弹窗
  function openModal(opts) {
    const wide = opts.wide ? " modal-wide" : "";
    modalRoot.innerHTML = `
      <div class="modal-mask" data-modal-mask>
        <div class="modal${wide}" role="dialog" aria-modal="true">
          <div class="modal-head"><h3>${esc(opts.title)}</h3><button class="modal-close" data-action="close-modal" aria-label="关闭">×</button></div>
          <div class="modal-body">${opts.body || ""}</div>
          ${opts.footer ? `<div class="modal-foot">${opts.footer}</div>` : ""}
        </div>
      </div>`;
    const mask = modalRoot.querySelector("[data-modal-mask]");
    mask.addEventListener("mousedown", (e) => {
      if (e.target === mask) closeModal();
    });
    if (opts.onMount) opts.onMount(mask);
  }

  function closeModal() {
    modalRoot.innerHTML = "";
  }

  function confirmDialog(title, messageHtml, okLabel, danger) {
    return new Promise((resolve) => {
      openModal({
        title,
        body: `<div class="${danger ? "modal-warn" : "modal-note"}">${messageHtml}</div>`,
        footer: `<button class="btn" data-confirm="0">取消</button><button class="btn ${danger ? "btn-danger" : "btn-primary"}" data-confirm="1">${esc(okLabel || "确定")}</button>`,
      });
      modalRoot.querySelectorAll("[data-confirm]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const value = btn.dataset.confirm === "1";
          closeModal();
          resolve(value);
        });
      });
    });
  }

  // ------------------------------------------------------------------ 数据加载
  async function loadOverview() {
    const data = await api("/api/overview");
    state.overview = data;
    const pill = document.getElementById("operatorPill");
    if (pill) pill.textContent = `操作人：${data.operator || "本机操作人"}`;
    const dir = document.getElementById("dataDir");
    if (dir) dir.textContent = data.data_dir || "—";
    const mode = document.getElementById("modePill");
    if (mode) {
      mode.textContent = data.mode || "离线模式";
      mode.className = "pill " + (data.llm_enabled ? "pill-purple" : "pill-ok");
    }
    return data;
  }

  async function loadCases() {
    const p = new URLSearchParams();
    Object.entries(state.filters).forEach(([k, v]) => {
      if (v) p.set(k, v);
    });
    const data = await api("/api/cases?" + p.toString());
    state.cases = data.cases || [];
    const ids = new Set(state.cases.map((c) => c.id));
    state.selectedCaseIds.forEach((id) => {
      if (!ids.has(id)) state.selectedCaseIds.delete(id);
    });
  }

  async function loadWorkspace(caseId, opts) {
    const keepDoc = !opts || opts.keepDoc !== false;
    const ws = await api(`/api/cases/${caseId}`);
    state.workspace = ws;
    const docs = ws.documents || [];
    let docId = keepDoc ? state.selectedDocId : null;
    if (!docs.some((d) => d.id === docId)) docId = docs.length ? docs[0].id : null;
    state.selectedDocId = docId;
    if (docId) {
      state.docDetail = await api(`/api/documents/${docId}`);
      const pages = state.docDetail.pages || [];
      if (!pages.some((p) => p.page_index === state.pageIndex)) state.pageIndex = pages.length ? pages[0].page_index : 1;
    } else {
      state.docDetail = null;
      state.pageIndex = 1;
    }
    state.selectedBlockId = null;
    state.highlightBBox = null;
  }

  async function refreshCaseData(opts) {
    const options = opts || {};
    if (options.overview !== false) await loadOverview();
    if (state.caseId) await loadWorkspace(state.caseId, { keepDoc: options.keepDoc !== false });
    render();
  }

  async function refreshCurrentList() {
    await loadOverview();
    await loadCases();
    render();
  }

  // ------------------------------------------------------------------ 路由
  function parseHash() {
    const raw = location.hash.replace(/^#\/?/, "");
    const parts = raw.split("/").filter(Boolean);
    if (parts[0] === "case" && parts[1]) {
      return { view: "workbench", caseId: parseInt(parts[1], 10) || null };
    }
    const view = ["workbench", "ai", "rules", "templates", "settings"].includes(parts[0]) ? parts[0] : "workbench";
    return { view, caseId: null };
  }

  function navigate(hash) {
    if (location.hash === hash) {
      handleRoute();
    } else {
      location.hash = hash;
    }
  }

  async function handleRoute() {
    const route = parseHash();
    state.view = route.view;
    state.caseId = route.caseId;
    document.querySelectorAll(".nav-item").forEach((btn) => btn.classList.toggle("active", btn.dataset.nav === state.view));
    mainEl.innerHTML = '<div class="loading-block">正在加载…</div>';
    try {
      if (state.view === "workbench") {
        if (state.caseId) {
          if (!state.workspace || state.workspace.case.id !== state.caseId) {
            state.selectedDocId = null;
            state.pageIndex = 1;
            state.rightTab = "issues";
            state.issueFilter = "all";
            state.highlightIssueId = null;
            state.highlightBBox = null;
          }
          await loadWorkspace(state.caseId, { keepDoc: true });
        } else {
          state.workspace = null;
          state.docDetail = null;
          state.selectedDocId = null;
          await loadCases();
        }
      } else if (state.view === "ai") {
        state.aiCalls = null;
        state.aiCalls = await api("/api/ai/calls?limit=500");
      } else if (state.view === "rules") {
        if (!state.rules) state.rules = await api("/api/rules");
      } else if (state.view === "templates") {
        if (!state.templates) state.templates = (await api("/api/templates")).templates || [];
      } else if (state.view === "settings") {
        await loadSettingsData();
      }
      render();
    } catch (err) {
      mainEl.innerHTML = `<div class="error-block"><div style="font-weight:700;margin-bottom:6px;">加载失败</div><div>${esc(err.message)}</div><div style="margin-top:12px;"><button class="btn" data-action="retry-route">重试</button></div></div>`;
    }
  }

  async function loadSettingsData() {
    const [settings, backups, logs] = await Promise.all([
      api("/api/settings"),
      api("/api/backups"),
      api("/api/logs?limit=40"),
    ]);
    state.settings = settings;
    state.backups = backups;
    state.logs = logs.logs || [];
  }

  // ------------------------------------------------------------------ 渲染入口
  function render() {
    if (state.view === "workbench") {
      if (state.caseId) renderCaseDetail();
      else renderWorkbenchHome();
    } else if (state.view === "ai") {
      renderAiCalls();
    } else if (state.view === "rules") {
      renderRules();
    } else if (state.view === "templates") {
      renderTemplates();
    } else if (state.view === "settings") {
      renderSettings();
    }
  }

  function badge(text, cls) {
    return `<span class="badge ${cls || "badge-muted"}">${esc(text)}</span>`;
  }

  function conclusionBadge(v) {
    const text = v || "未校对";
    return badge(text, CONCLUSION_BADGE[text] || "badge-muted");
  }

  // ------------------------------------------------------------------ 工作台：患者组列表
  function renderWorkbenchHome() {
    const cases = state.cases || [];
    const total = state.overview ? state.overview.counts.cases : cases.length;
    const showHero = total === 0;
    const selectedIds = Array.from(state.selectedCaseIds);
    const hero = showHero
      ? `
      <section class="hero">
        <h1>三步开始使用 · 打开即用，无需登录</h1>
        <p>把 HIS 导出的 PDF 或手机拍的护理文书照片交给系统：自动识别文字、执行本地规则，列出需要修改的问题和需要人工核对的事项。</p>
        <div class="hero-steps">
          <div class="hero-step"><b><span class="n">1</span>新建 / 导入</b><div>新建患者组并导入 PDF 或照片，或直接点“载入演示病例”先体验一遍完整流程。</div></div>
          <div class="hero-step"><b><span class="n">2</span>一键校对</b><div>系统在本机完成文本层判定 / OCR、字段提取与规则检查，全程离线。</div></div>
          <div class="hero-step"><b><span class="n">3</span>处理与打印</b><div>点击问题定位原页；处理后打印清单，回 HIS 修改后标记已处理。</div></div>
        </div>
        <div class="hero-actions">
          <button class="btn" data-action="load-demo">载入演示病例（模拟数据）</button>
          <button class="btn" data-action="open-import">导入 PDF / 照片</button>
          <button class="btn btn-hero-ghost" data-action="new-case">新建患者组</button>
        </div>
      </section>`
      : "";

    const rows = cases
      .map((c) => {
        const s = c.stats || {};
        const profile = c.profile || {};
        const checked = state.selectedCaseIds.has(c.id) ? "checked" : "";
        return `
        <tr class="${checked ? "selected" : ""}">
          <td class="nowrap"><input type="checkbox" data-change="case-select" data-id="${c.id}" ${checked} aria-label="选择患者组"></td>
          <td class="mono xs nowrap">${esc(c.case_code)}</td>
          <td>
            <a href="#/case/${c.id}" data-action="open-case" data-id="${c.id}" style="font-weight:700;">${esc(c.patient_name || "（未填姓名）")}</a>
            <div class="muted xs">住院号 ${esc(c.inpatient_no || "—")} · 床号 ${esc(c.bed_no || "—")}</div>
          </td>
          <td class="nowrap">${profile.delivery_mode ? esc(profile.delivery_mode) : '<span class="muted">未填</span>'}</td>
          <td class="nowrap">${s.documents || 0}</td>
          <td class="nowrap">${conclusionBadge(s.conclusion)}</td>
          <td class="nowrap"><b style="color:${(s.issues_pending || 0) > 0 ? "var(--danger)" : "var(--ok)"};">${s.issues_pending || 0} 待</b> <span class="muted xs">/ 共 ${s.issues_total || 0}</span></td>
          <td class="nowrap">${s.reviews_pending ? `<b style="color:var(--warn);">${s.reviews_pending}</b>` : "0"}</td>
          <td class="nowrap">
            <button class="btn btn-xs" data-action="open-case" data-id="${c.id}">打开</button>
            <button class="btn btn-xs" data-action="print-case" data-id="${c.id}">打印</button>
            <button class="btn btn-xs" data-action="quick-proofread" data-id="${c.id}">${s.conclusion === "未校对" ? "校对" : "重新校对"}</button>
          </td>
        </tr>`;
      })
      .join("");

    mainEl.innerHTML = `
      ${hero}
      ${showHero ? "" : `<div class="page-head"><div><h1 class="page-title">患者组 / 病例</h1><div class="page-sub">点击“打开”查看问题清单与原页；选中的患者组可批量校对或打印。</div></div></div>`}
      <div class="toolbar">
        <button class="btn btn-primary" data-action="open-import">＋ 导入 PDF / 照片</button>
        <button class="btn" data-action="new-case">新建患者组</button>
        <button class="btn" data-action="load-demo">载入演示病例</button>
        <span class="spacer"></span>
        <button class="btn" data-action="batch-proofread" ${selectedIds.length ? "" : "disabled"}>批量校对（${selectedIds.length}）</button>
        <button class="btn" data-action="batch-print" ${selectedIds.length ? "" : "disabled"}>批量打印（${selectedIds.length}）</button>
      </div>
      ${total === 0 ? "" : `
      <div class="filters">
        <div class="field search"><label>搜索（患者代号 / 姓名 / 住院号 / 床号）</label>
          <input class="input" id="keywordInput" value="${esc(state.filters.keyword)}" placeholder="输入后回车或点筛选">
        </div>
        <div class="field"><label>审核结论</label>
          <select class="input" data-change="filter-conclusion">
            ${["", "不合格", "待人工复核", "无法校对", "未发现已配置规则问题"].map((x) => `<option value="${esc(x)}" ${state.filters.conclusion === x ? "selected" : ""}>${x || "全部"}</option>`).join("")}
          </select>
        </div>
        <div class="field"><label>分娩方式</label>
          <select class="input" data-change="filter-delivery">
            ${["", "顺产", "剖宫产", "顺转剖"].map((x) => `<option value="${esc(x)}" ${state.filters.delivery === x ? "selected" : ""}>${x || "全部"}</option>`).join("")}
          </select>
        </div>
        <div class="field"><label>排序</label>
          <select class="input" data-change="filter-sort">
            <option value="new" ${state.filters.sort === "new" ? "selected" : ""}>最新导入</option>
            <option value="issues" ${state.filters.sort === "issues" ? "selected" : ""}>问题数多 → 少</option>
          </select>
        </div>
        <button class="btn" data-action="apply-filters">筛选</button>
      </div>`}
      <div class="card" style="padding:0;overflow:hidden;">
        <div class="table-wrap">
          <table class="tbl">
            <thead><tr>
              <th style="width:30px;"></th><th>患者代号</th><th>姓名 / 住院号 / 床号</th><th>分娩方式</th><th>文书</th><th>审核结论</th><th>待处理问题</th><th>待复核</th><th>操作</th>
            </tr></thead>
            <tbody>
              ${rows || `<tr><td colspan="9" class="empty-row">暂无患者组。点击上方“导入 PDF / 照片”或“载入演示病例（模拟数据）”开始体验完整流程。</td></tr>`}
            </tbody>
          </table>
        </div>
        <div class="row" style="padding:9px 12px;border-top:1px solid var(--border);color:var(--text-3);font-size:11px;">
          <span>共 ${total} 个患者组${cases.length !== total ? `，当前筛选显示 ${cases.length} 个` : ""}。</span>
          <span>“未发现已配置规则问题”不等同于绝对合格；AI 提示仅供参考。</span>
        </div>
      </div>`;
  }

  // ------------------------------------------------------------------ 工作台：病例详情
  function caseStep(ws) {
    const s = ws.stats || {};
    const docs = s.documents || 0;
    const conclusion = s.conclusion || "未校对";
    const issues = s.issues || {};
    const reviews = s.reviews || {};
    const pendingIssues = issues.pending || 0;
    const pendingReviews = reviews.pending || 0;
    if (!docs) return { current: 1, note: "点击“导入文书”添加 HIS 导出的 PDF 或照片。" };
    if (conclusion === "未校对") return { current: 2, note: "点击“开始校对”，系统会在本机识别文字并执行本地规则。" };
    if (pendingIssues || pendingReviews) return { current: 3, note: `还有待处理问题 ${pendingIssues} 条、待复核 ${pendingReviews} 条；点击清单中的一条可定位原页。` };
    return { current: 4, note: "可打印或导出清单；回 HIS 修改后，在预览下方点“标记已在 HIS 修改”。" };
  }

  function guideBar(current, note) {
    const steps = ["① 导入文书", "② 开始校对", "③ 处理问题与复核", "④ 打印清单 / 标记已在 HIS 修改"];
    return `<div class="guide-bar">${steps
      .map((s, i) => `<span class="guide-step ${i + 1 === current ? "active" : ""}">${s}</span>`)
      .join('<span class="guide-arrow">→</span>')}<span class="spacer"></span><span class="guide-note">${esc(note)}</span></div>`;
  }

  function profileSummary(profile) {
    const p = profile || {};
    const parts = [];
    if (p.delivery_mode) parts.push(`分娩方式：${p.delivery_mode}`);
    Object.entries(PROFILE_LABELS).forEach(([k, label]) => {
      if (p[k] !== undefined && p[k] !== null) parts.push(`${label}：${p[k] ? "是" : "否"}`);
    });
    if (p.fetus_count) parts.push(`胎数：${p.fetus_count}`);
    return parts;
  }

  function renderCaseDetail() {
    const ws = state.workspace;
    if (!ws) {
      mainEl.innerHTML = '<div class="loading-block">正在加载患者组…</div>';
      return;
    }
    const c = ws.case;
    const s = ws.stats || {};
    const issues = s.issues || {};
    const reviews = s.reviews || {};
    const step = caseStep(ws);
    const docs = ws.documents || [];
    const profileParts = profileSummary(ws.profile);
    const expected = ws.expected || [];
    const currentDoc = docs.find((d) => d.id === state.selectedDocId) || null;

    const leftPanel = `
      <div class="panel">
        <div class="panel-head"><span>文书 <span class="count">${docs.length}</span></span><button class="btn btn-xs" data-action="open-import">＋ 导入</button></div>
        <div class="panel-body">
          <div class="doc-list">
            ${docs.length ? docs.map((d) => `
              <button class="doc-item ${d.id === state.selectedDocId ? "active" : ""}" data-action="select-doc" data-id="${d.id}">
                <span class="doc-title">${esc(d.doc_type_code ? `[${d.doc_type_code}] ` : "")}${esc(d.title)}</span>
                <span class="doc-sub">${conclusionBadge(d.conclusion || "未校对")}<span>${d.page_count || 0} 页</span>${d.status === "handled" ? badge("已在 HIS 修改", "badge-ok") : ""}</span>
              </button>`).join("") : '<div class="empty-hint">还没有文书。<br>点击右上角“＋ 导入”添加 PDF 或照片。</div>'}
          </div>
          ${currentDoc ? `
          <div class="field" style="margin-top:10px;">
            <label>当前文书类型（修改后请重新校对当前文书）</label>
            <select class="input" data-change="doc-type" data-id="${currentDoc.id}">
              <option value="">（未分类）</option>
              ${((state.overview && state.overview.doc_types) || []).map((t) => `<option value="${esc(t.code)}" ${currentDoc.doc_type_code === t.code ? "selected" : ""}>${esc(t.name)}（${esc(t.code)}）</option>`).join("")}
            </select>
          </div>` : ""}
          <details class="fold" ${docs.length <= 2 ? "open" : ""}>
            <summary>病例概况与应有文书</summary>
            <div class="fold-body stack">
              <div class="profile-line">${profileParts.length ? esc(profileParts.join("　")) : '<span class="muted">尚未填写病例概况——相关规则只提示不判定。</span>'}</div>
              <div class="row">
                <button class="btn btn-xs" data-action="edit-profile">编辑病例概况</button>
              </div>
              ${expected.length ? `
              <div class="stack" style="gap:5px;">
                ${expected.map((row) => {
                  const st = row.status;
                  const cls = st === "confirmed_missing" ? "badge-danger" : st === "not_applicable" ? "badge-muted" : st === "present" ? "badge-ok" : "badge-warn";
                  return `<div style="border:1px solid var(--border);border-radius:7px;padding:6px 8px;">
                    <div class="row" style="gap:5px;"><b>${esc(row.doc_type_name || row.doc_type_code)}</b>${badge(row.status_label || st, cls)}</div>
                    ${row.note ? `<div class="muted xs" style="margin-top:2px;">${esc(row.note)}</div>` : ""}
                    <div class="row" style="margin-top:5px;gap:4px;">
                      <button class="btn btn-xs" data-action="expected" data-doc-type-id="${row.doc_type_id}" data-status="present">在场</button>
                      <button class="btn btn-xs" data-action="expected" data-doc-type-id="${row.doc_type_id}" data-status="confirmed_missing">确认缺</button>
                      <button class="btn btn-xs" data-action="expected" data-doc-type-id="${row.doc_type_id}" data-status="not_applicable">不适用</button>
                    </div>
                  </div>`;
                }).join("")}
              </div>` : '<div class="muted xs">校对或填写病例概况后，会自动列出应有文书清单。</div>'}
            </div>
          </details>
        </div>
      </div>`;

    const centerPanel = renderPreviewPanel(currentDoc);
    const rightPanel = renderRightPanel(ws, docs);

    mainEl.innerHTML = `
      <div class="case-head">
        <div class="row-between">
          <div>
            <div class="row" style="gap:6px;">
              <button class="btn btn-ghost btn-sm" data-action="back-home">← 患者组列表</button>
              <h1 class="case-title">${esc(c.case_code)}　${esc(c.patient_name || "（未填姓名）")}</h1>
              ${conclusionBadge(s.conclusion)}
            </div>
            <div class="case-meta">住院号 ${esc(c.inpatient_no || "—")} · 床号 ${esc(c.bed_no || "—")} · 科室 ${esc(c.department || "—")} · 入院日期 ${esc(c.admission_date || "—")}</div>
            <div class="case-stats">
              ${badge(`文书 ${docs.length}`, "badge-muted")}
              ${badge(`问题 ${issues.pending || 0} 待 / ${(issues.done || 0) + (issues.ignored || 0)} 已处理`, (issues.pending || 0) ? "badge-danger" : "badge-ok")}
              ${badge(`复核 ${reviews.pending || 0} 待 / ${(reviews.verified || 0) + (reviews.corrected || 0)} 已关闭`, (reviews.pending || 0) ? "badge-warn" : "badge-muted")}
            </div>
          </div>
          <div class="row">
            <button class="btn btn-primary" data-action="proofread-case">${s.conclusion === "未校对" ? "开始校对" : "校对整组"}</button>
            <button class="btn" data-action="proofread-doc" ${currentDoc ? "" : "disabled"}>校对当前文书</button>
            <button class="btn" data-action="print-case" data-id="${c.id}">打印清单</button>
            <details class="menu">
              <summary class="btn">导出 ▾</summary>
              <div class="menu-pop">
                <button data-action="export-case" data-fmt="pdf">导出 PDF 清单</button>
                <button data-action="export-case" data-fmt="xlsx">导出 Excel（5 个工作表）</button>
                <button data-action="export-case" data-fmt="json">导出 JSON</button>
                <button data-action="export-case" data-fmt="csv">导出 CSV（打包 zip）</button>
              </div>
            </details>
            <details class="menu">
              <summary class="btn">更多 ▾</summary>
              <div class="menu-pop">
                <button data-action="edit-case-info">编辑患者信息…</button>
                <button data-action="edit-profile">编辑病例概况…</button>
                <button data-action="add-manual-issue">人工新增问题…</button>
                <hr>
                <button class="danger" data-action="void-case">作废患者组…</button>
              </div>
            </details>
          </div>
        </div>
      </div>
      ${guideBar(step.current, step.note)}
      <div class="detail-grid">
        ${leftPanel}
        ${centerPanel}
        ${rightPanel}
      </div>`;
  }

  function renderPreviewPanel(doc) {
    if (!doc || !state.docDetail) {
      return `
        <div class="panel" id="centerPanel">
          <div class="panel-head"><span>原页预览</span></div>
          <div class="panel-body"><div class="empty-hint">还没有文书可预览。<br>点击左上角“＋ 导入”添加 HIS 导出的 PDF 或照片，导入完成后会自动校对。</div></div>
        </div>`;
    }
    const detail = state.docDetail;
    const pages = detail.pages || [];
    const page = pages.find((p) => p.page_index === state.pageIndex) || pages[0] || null;
    const ps = detail.parse_summary || { pages: pages.length, text_pdf_pages: pages.filter((p) => p.is_text_pdf).length, ocr_pages: pages.filter((p) => p.is_text_pdf === false).length };
    const parseInfo = ps.ocr_pages ? `文字层直提 ${ps.text_pdf_pages}/${ps.pages} 页，OCR ${ps.ocr_pages} 页` : `全部 ${ps.pages} 页文字层直接提取（无需 OCR）`;
    const pageOptions = pages.map((p) => `<option value="${p.page_index}" ${p.page_index === state.pageIndex ? "selected" : ""}>第 ${p.page_index} 页 / 共 ${pages.length} 页</option>`).join("");
    const docStatus = detail.document.status;
    let stage = "";
    let blockEditor = "";
    if (!page) {
      stage = '<div class="preview-empty">这份文书没有页面记录。</div>';
    } else {
      const blocks = page.blocks || [];
      const blocksHtml =
        state.showBlocks && blocks.length
          ? blocks
              .map((b) => {
                const bbox = Array.isArray(b.bbox) && b.bbox.length === 4 ? b.bbox : null;
                if (!bbox) return "";
                const [x1, y1, x2, y2] = bbox.map(Number);
                const cls = ["block-box", b.corrected ? "corrected" : b.source === "ai" ? "ai" : b.confidence !== null && b.confidence !== undefined && Number(b.confidence) < 0.85 ? "low" : "", state.selectedBlockId === b.id ? "selected" : ""].join(" ");
                const style = `left:${x1 * 100}%;top:${y1 * 100}%;width:${Math.max((x2 - x1) * 100, 0.6)}%;height:${Math.max((y2 - y1) * 100, 0.6)}%;`;
                return `<div class="${cls}" style="${style}" data-action="select-block" data-id="${b.id}" title="${esc(b.text)}"></div>`;
              })
              .join("")
          : "";
      let issueBox = "";
      if (state.highlightBBox && Array.isArray(state.highlightBBox) && state.highlightBBox.length === 4) {
        const [x1, y1, x2, y2] = state.highlightBBox.map(Number);
        issueBox = `<div class="issue-box" style="left:${x1 * 100}%;top:${y1 * 100}%;width:${Math.max((x2 - x1) * 100, 2)}%;height:${Math.max((y2 - y1) * 100, 1.5)}%;"></div>`;
      }
      stage = `
        <div class="preview-stage" id="previewStage">
          <div class="preview-frame">
            <img src="/api/documents/${doc.id}/pages/${page.page_index}/image" alt="第 ${page.page_index} 页原图" draggable="false">
            <div class="overlay">${blocksHtml}${issueBox}</div>
          </div>
        </div>`;
      const selectedBlock = state.selectedBlockId ? blocks.find((b) => b.id === state.selectedBlockId) : null;
      if (selectedBlock) {
        blockEditor = `
          <div class="block-editor">
            <div class="row" style="margin-bottom:6px;">
              <b>识别文字校正</b>
              ${badge(`第 ${page.page_index} 页`, "badge-muted")}
              ${selectedBlock.corrected ? badge("已人工校正", "badge-ok") : ""}
              <span class="muted xs">保存后自动重跑本地规则并保留人工修正标记</span>
            </div>
            <div class="row">
              <input class="input grow" id="blockTextInput" value="${esc(selectedBlock.text)}" aria-label="识别文字">
              <button class="btn btn-primary" data-action="save-block" data-id="${selectedBlock.id}">保存校正并重跑规则</button>
            </div>
          </div>`;
      } else {
        blockEditor = `<div class="block-editor muted xs">本页解析方式：${esc(page.pipeline_label || "—")}。点击页面上的文字框可修正识别文字；点击右侧问题可高亮定位。${page.diagnosis ? `　本页说明：${esc(page.diagnosis)}` : ""}</div>`;
      }
    }
    return `
      <div class="panel" id="centerPanel">
        <div class="panel-head">
          <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(doc.doc_type_code ? `[${doc.doc_type_code}] ` : "")}${esc(doc.title)}</span>
          ${badge(docStatus === "handled" ? "已在 HIS 修改" : docStatus === "pending" ? "待校对" : docStatus === "ready" ? "已校对" : docStatus || "—", docStatus === "handled" ? "badge-ok" : "badge-muted")}
        </div>
        <div class="preview-toolbar">
          <button class="btn btn-sm" data-action="page-prev" ${!page || page.page_index <= (pages[0] ? pages[0].page_index : 1) ? "disabled" : ""}>上一页</button>
          <select class="input inline-input" data-change="page-select" style="min-width:120px;padding:4px 8px;">${pageOptions}</select>
          <button class="btn btn-sm" data-action="page-next" ${!page || !pages.length || page.page_index >= pages[pages.length - 1].page_index ? "disabled" : ""}>下一页</button>
          <label class="checkbox"><input type="checkbox" data-change="toggle-blocks" ${state.showBlocks ? "checked" : ""}> 显示文字块</label>
          <span class="spacer"></span>
          ${badge(parseInfo, ps.ocr_pages ? "badge-warn" : "badge-ok")}
          <button class="btn btn-sm" data-action="his-toggle" data-id="${doc.id}" data-done="${docStatus === "handled" ? "0" : "1"}">${docStatus === "handled" ? "撤销“已在 HIS 修改”" : "标记已在 HIS 修改"}</button>
        </div>
        ${stage}
        ${blockEditor}
      </div>`;
  }

  function locationLabel(item) {
    const docId = item.document_id;
    const doc = ((state.workspace && state.workspace.documents) || []).find((d) => d.id === docId);
    if (!docId && !item.document_title) return "与文书无关 / 病例级";
    const title = doc ? `${doc.doc_type_code || "未分类"} · ${doc.title}` : item.document_title || "文书";
    return item.page_index ? `${title} 第${item.page_index}页` : title;
  }

  function renderRightPanel(ws, docs) {
    const issues = ws.issues || [];
    const reviews = ws.reviews || [];
    const detail = state.docDetail;
    const checks = (detail && detail.checks) || [];
    const pendingIssues = issues.filter((i) => i.status === "pending").length;
    const pendingReviews = reviews.filter((r) => r.status === "pending").length;
    const unchecked = checks.filter((c) => c.status === "unchecked").length;
    const tab = state.rightTab;

    const primaryTabs = [
      ["issues", "问题清单", pendingIssues ? `${pendingIssues} 待` : String(issues.length)],
      ["reviews", "复核清单", pendingReviews ? `${pendingReviews} 待` : String(reviews.length)],
      ["checks", "人工检查", checks.length ? `${checks.length - unchecked}/${checks.length}` : "0"],
    ];
    const advancedTabs = [
      ["fields", "字段值"],
      ["runs", "规则执行记录"],
      ["traces", "处理留痕"],
    ];
    const tabBtn = ([key, label, count]) => `<button class="tab-btn ${tab === key ? "active" : ""}" data-action="tab" data-tab="${key}">${esc(label)}${count !== undefined ? `<span class="n">${esc(count)}</span>` : ""}</button>`;
    let body = "";
    if (tab === "issues") body = renderIssuesTab(issues);
    else if (tab === "reviews") body = renderReviewsTab(reviews);
    else if (tab === "checks") body = renderChecksTab(checks);
    else if (tab === "fields") body = renderFieldsTab(detail);
    else if (tab === "runs") body = renderRunsTab(detail);
    else if (tab === "traces") body = renderTracesTab(detail);

    const activeAdvanced = advancedTabs.find((t) => t[0] === tab);
    return `
      <div class="panel">
        <div class="tabs">
          ${primaryTabs.map(tabBtn).join("")}
          ${activeAdvanced ? tabBtn(activeAdvanced) : ""}
          <span class="spacer"></span>
          <details class="menu">
            <summary class="btn btn-xs btn-ghost" style="margin-bottom:4px;">更多视图 ▾</summary>
            <div class="menu-pop">
              ${advancedTabs.map(([key, label]) => `<button data-action="tab" data-tab="${key}">${esc(label)}</button>`).join("")}
            </div>
          </details>
        </div>
        <div class="right-body" id="rightBody">${body}</div>
      </div>`;
  }

  function renderIssuesTab(issues) {
    const filter = state.issueFilter;
    const counts = { all: issues.length, pending: 0, done: 0, ignored: 0 };
    issues.forEach((i) => {
      if (counts[i.status] !== undefined) counts[i.status] += 1;
    });
    const filtered = issues
      .filter((i) => filter === "all" || i.status === filter)
      .sort((a, b) => {
        const pa = a.status === "pending" ? 0 : 1;
        const pb = b.status === "pending" ? 0 : 1;
        if (pa !== pb) return pa - pb;
        const sev = { "严重": 0, "警告": 1, "提示": 2 };
        return (sev[a.severity] ?? 9) - (sev[b.severity] ?? 9) || a.id - b.id;
      });
    const chips = [["all", "全部"], ["pending", "待处理"], ["done", "已处理"], ["ignored", "无需处理"]]
      .map(([k, label]) => `<button class="chip ${filter === k ? "active" : ""}" data-action="issue-filter" data-value="${k}">${label} ${counts[k] || 0}</button>`)
      .join("");
    const cards = filtered
      .map((i) => `
        <div class="item-card ${SEVERITY_CLASS[i.severity] || "sev-mid"} ${i.status !== "pending" ? "closed" : ""} ${state.highlightIssueId === i.id ? "active" : ""}" data-action="locate-issue" data-id="${i.id}">
          <div class="item-head">
            ${badge(i.severity || "提示", SEVERITY_BADGE[i.severity] || "badge-muted")}
            <span class="mono xs">${esc(i.rule_no || "人工")}</span>
            ${i.source === "manual" ? badge("人工新增", "badge-info") : ""}
            ${i.confirmation_status === "待科室确认" ? badge("待科室确认", "badge-warn") : ""}
            <span class="spacer"></span>
            ${badge(ISSUE_STATUS[i.status] || i.status, i.status === "pending" ? "badge-warn" : i.status === "done" ? "badge-ok" : "badge-muted")}
          </div>
          <div class="item-desc">${esc(i.description || "")}</div>
          ${i.original_text ? `<div class="item-quote">${esc(i.original_text)}</div>` : ""}
          ${i.suggestion ? `<div class="item-text">修改建议：${esc(i.suggestion)}</div>` : ""}
          <div class="item-meta"><span>${esc(locationLabel(i))}</span>${i.remark ? `<span>备注：${esc(i.remark)}</span>` : ""}</div>
          <div class="item-actions">
            ${i.status !== "done" ? `<button class="btn btn-xs btn-primary" data-action="issue-mark" data-id="${i.id}" data-mark="done">标记已处理</button>` : ""}
            ${i.status !== "ignored" ? `<button class="btn btn-xs" data-action="issue-mark" data-id="${i.id}" data-mark="ignored">无需处理（误报）</button>` : ""}
            ${i.status !== "pending" ? `<button class="btn btn-xs" data-action="issue-mark" data-id="${i.id}" data-mark="reopen">重新打开</button>` : ""}
            <button class="linklike" data-action="issue-remark" data-id="${i.id}">备注</button>
            ${i.original_text ? `<button class="linklike" data-action="issue-copy" data-id="${i.id}">复制原文</button>` : ""}
          </div>
        </div>`)
      .join("");
    return `
      <div class="filter-chips">${chips}<span class="spacer"></span><button class="btn btn-xs" data-action="add-manual-issue">＋ 人工新增问题</button></div>
      ${cards || '<div class="empty-hint">当前筛选下没有问题项。<br>如果尚未校对，请点击上方“开始校对”。</div>'}`;
  }

  function renderReviewsTab(reviews) {
    const cards = reviews
      .slice()
      .sort((a, b) => {
        const pa = a.status === "pending" ? 0 : 1;
        const pb = b.status === "pending" ? 0 : 1;
        return pa - pb || a.id - b.id;
      })
      .map((r) => {
        const isAi = r.source === "ai";
        const pending = r.status === "pending";
        return `
        <div class="item-card ${isAi ? "sev-low" : "sev-mid"} ${pending ? "" : "closed"} ${state.highlightIssueId === `r${r.id}` ? "active" : ""}" data-action="locate-review" data-id="${r.id}">
          <div class="item-head">
            ${badge(isAi ? "AI 提示（仅供参考）" : r.source_label || "复核", isAi ? "badge-purple" : "badge-info")}
            ${r.reason_type ? badge(r.reason_type, "badge-muted") : ""}
            ${r.rule_no ? `<span class="mono xs">${esc(r.rule_no)}</span>` : ""}
            <span class="spacer"></span>
            ${badge(pending ? "待复核" : "已关闭", pending ? "badge-warn" : "badge-ok")}
          </div>
          <div class="item-desc">${esc(r.description || "")}</div>
          ${r.evidence_text ? `<div class="item-quote">${esc(r.evidence_text)}</div>` : ""}
          ${r.suggested_action ? `<div class="item-text">建议动作：${esc(r.suggested_action)}</div>` : ""}
          <div class="item-meta"><span>${esc(locationLabel(r))}</span>${r.note ? `<span>备注：${esc(r.note)}</span>` : ""}</div>
          <div class="item-actions">
            ${pending ? `<button class="btn btn-xs btn-primary" data-action="review-resolve" data-id="${r.id}" data-outcome="verified">已核实（无需处理）</button>` : ""}
            ${pending ? `<button class="btn btn-xs" data-action="review-resolve" data-id="${r.id}" data-outcome="corrected">已修正…</button>` : ""}
            ${!pending ? `<button class="btn btn-xs" data-action="review-resolve" data-id="${r.id}" data-outcome="reopen">重新打开</button>` : ""}
          </div>
        </div>`;
      })
      .join("");
    return cards || '<div class="empty-hint">暂无复核事项。<br>低置信识别、L2 提示、缺应有文书或 AI 提示会进入这里，须人工核对。</div>';
  }

  function renderChecksTab(checks) {
    const detail = state.docDetail;
    if (!detail) return '<div class="empty-hint">请先选择一份文书。</div>';
    if (!detail.document.doc_type_code) return '<div class="empty-hint">当前文书还没有指定类型。<br>请先在左侧选择文书类型并重新校对，人工检查清单会按类型列出检查项。</div>';
    const rows = checks
      .map((item) => {
        const st = item.status;
        const cls = st === "ok" ? "badge-ok" : st === "issue_found" ? "badge-danger" : st === "na" ? "badge-muted" : "badge-warn";
        return `
        <div class="item-card ${st === "unchecked" ? "" : "closed"}" style="cursor:default;">
          <div class="item-head">
            <span class="mono xs">${esc(item.rule_no || "")}</span>
            ${badge(item.kind || "检查项", "badge-muted")}
            <span class="spacer"></span>
            ${badge(item.status_label || st, cls)}
          </div>
          <div class="item-desc">${esc(item.text || "")}</div>
          ${item.how_to ? `<div class="item-text">核对要点：${esc(item.how_to)}</div>` : ""}
          ${item.note ? `<div class="item-meta"><span>备注：${esc(item.note)}</span>${item.operator ? `<span>${esc(item.operator)}</span>` : ""}</div>` : ""}
          <div class="item-actions">
            <button class="btn btn-xs ${st !== "ok" ? "btn-primary" : ""}" data-action="check-record" data-rule-no="${esc(item.rule_no)}" data-status="ok">无问题</button>
            <button class="btn btn-xs" data-action="check-record" data-rule-no="${esc(item.rule_no)}" data-status="na">不适用</button>
            <button class="btn btn-xs" data-action="check-issue" data-rule-no="${esc(item.rule_no)}">登记发现问题…</button>
          </div>
        </div>`;
      })
      .join("");
    return `<div class="muted small" style="margin-bottom:8px;">当前文书人工检查清单：共 ${checks.length} 项。勾选状态不影响审核结论，计入处理进度。</div>${rows || '<div class="empty-hint">当前文书类型没有人工检查项。</div>'}`;
  }

  function renderFieldsTab(detail) {
    if (!detail) return '<div class="empty-hint">请先选择一份文书。</div>';
    const fields = detail.fields || [];
    if (!fields.length) return '<div class="empty-hint">当前文书没有提取到字段值。<br>如果文书类型未指定，请先在左侧指定类型并重新校对。</div>';
    return `
      <div class="table-wrap">
        <table class="tbl">
          <thead><tr><th>字段</th><th>原值</th><th>归一化值</th><th>置信度</th><th>来源</th><th>操作</th></tr></thead>
          <tbody>
            ${fields.map((f) => `
              <tr>
                <td><div style="font-weight:600;">${esc(f.field_label || f.field_code)}</div><div class="mono muted xs">${esc(f.field_code)} #${(f.row_index || 0) + 1}</div></td>
                <td>${esc(f.raw_text || "（空）")}</td>
                <td>${esc(f.display_value || f.raw_text || "—")}</td>
                <td class="nowrap">${f.confidence !== null && f.confidence !== undefined ? Number(f.confidence).toFixed(2) : "—"}</td>
                <td class="nowrap">${badge(f.source_label || f.source, f.source === "ai" ? "badge-purple" : f.source === "manual" ? "badge-ok" : "badge-muted")}${f.quality_ok === 0 ? " " + badge("格式异常", "badge-danger") : ""}</td>
                <td class="nowrap">
                  <button class="btn btn-xs" data-action="edit-field" data-id="${f.id}">修改</button>
                  ${f.source === "ai" && !f.confirmed_by ? `<button class="btn btn-xs" data-action="confirm-field" data-id="${f.id}">确认 AI 字段</button>` : ""}
                </td>
              </tr>`).join("")}
          </tbody>
        </table>
      </div>
      <div class="muted xs" style="margin-top:8px;">修改字段值后会保留修正人与时间，并自动重跑本地规则。</div>`;
  }

  function renderRunsTab(detail) {
    if (!detail) return '<div class="empty-hint">请先选择一份文书。</div>';
    const runs = detail.runs || [];
    if (!runs.length) return '<div class="empty-hint">暂无规则执行记录。完成一次校对后会显示每条规则的状态与原因。</div>';
    return `
      <div class="table-wrap">
        <table class="tbl">
          <thead><tr><th>规则编号</th><th>执行状态</th><th>原因说明</th><th>执行时间</th></tr></thead>
          <tbody>
            ${runs.map((r) => {
              const cls = r.status === "hit" || r.status === "error" ? "badge-danger" : r.status === "needs_review" || r.status === "hint" ? "badge-warn" : r.status === "miss" ? "badge-ok" : "badge-muted";
              return `<tr><td class="mono xs nowrap">${esc(r.rule_no)}</td><td class="nowrap">${badge(RULE_STATUS[r.status] || r.status, cls)}</td><td>${esc(r.reason || "")}</td><td class="nowrap xs">${esc(fmtTime(r.run_at))}</td></tr>`;
            }).join("")}
          </tbody>
        </table>
      </div>`;
  }

  function renderTracesTab(detail) {
    if (!detail) return '<div class="empty-hint">请先选择一份文书。</div>';
    const traces = detail.traces || [];
    if (!traces.length) return '<div class="empty-hint">当前文书暂无处理记录。问题处理、复核、人工检查、识别校正等操作会记录在这里（不可删除）。</div>';
    return traces
      .slice()
      .reverse()
      .map((t) => `
        <div class="item-card" style="cursor:default;">
          <div class="item-head"><b>${esc(t.action_label || t.action)}</b><span class="spacer"></span><span class="muted xs">${esc(fmtTime(t.operated_at))}</span></div>
          ${t.remark ? `<div class="item-text">${esc(t.remark)}</div>` : ""}
          <div class="item-meta"><span>${esc(t.operator_name || "")}</span></div>
        </div>`)
      .join("");
  }

  // ------------------------------------------------------------------ 规则台账 / 模板 / 设置
  function renderRules() {
    const data = state.rules;
    if (!data) {
      mainEl.innerHTML = '<div class="loading-block">正在加载规则台账…</div>';
      return;
    }
    const sum = data.summary || {};
    const kw = state.ruleKeyword.trim().toLowerCase();
    const tier = state.ruleTier;
    const rules = (data.rules || []).filter((r) => {
      if (tier && r.tier !== tier) return false;
      if (kw && !r.rule_no.toLowerCase().includes(kw) && !r.name.toLowerCase().includes(kw)) return false;
      return true;
    });
    const coverLabels = { auto: "自动判定", hint: "自动提示 + 人工", manual: "仅人工检查", disabled: "规则已停用", none: "暂无规则" };
    const stds = data.quality_standards || [];
    const disp = sum.quality_standards_by_disposition || {};
    const dispBadge = { mapped: "badge-ok", candidate: "badge-warn", manual: "badge-info", out_of_scope: "badge-muted" };
    mainEl.innerHTML = `
      <div class="page-head"><div><h1 class="page-title">规则台账</h1><div class="page-sub">两层台账：94 类问题类型 → 具体规则，并附需求方质量评价标准 ${stds.length} 项对照。规则维护与测试用例编辑请在桌面版进行；网页版只读查看。</div></div></div>
      <div class="stat-grid">
        <div class="stat-card primary"><div class="stat-num">${sum.problem_types || 0}</div><div class="stat-label">问题类型（94 类）</div></div>
        <div class="stat-card"><div class="stat-num">${sum.rules_active || 0}<span class="muted" style="font-size:12px;font-weight:400;"> / ${sum.rules || 0}</span></div><div class="stat-label">启用规则 / 规则总数</div></div>
        <div class="stat-card"><div class="stat-num">${(sum.rules_by_tier && sum.rules_by_tier.L1) || 0}</div><div class="stat-label">L1 自动判定</div></div>
        <div class="stat-card warn"><div class="stat-num">${(sum.rules_by_tier && sum.rules_by_tier.L2) || 0}</div><div class="stat-label">L2 提示复核</div></div>
        <div class="stat-card"><div class="stat-num">${(sum.tests_total || 0) - (sum.tests_failed || 0)}<span class="muted" style="font-size:12px;font-weight:400;"> / ${sum.tests_total || 0}</span></div><div class="stat-label">测试用例通过 / 总数${sum.tests_failed ? `（失败 ${sum.tests_failed}）` : ""}</div></div>
      </div>
      <div class="filters">
        <div class="field search"><label>搜索规则编号或名称</label><input class="input" id="ruleKeywordInput" value="${esc(state.ruleKeyword)}" placeholder="如 R-TW-01 或 体温"></div>
        <div class="field"><label>层级</label>
          <select class="input" data-change="rule-tier">
            <option value="" ${tier === "" ? "selected" : ""}>全部</option>
            <option value="L1" ${tier === "L1" ? "selected" : ""}>L1 自动判定</option>
            <option value="L2" ${tier === "L2" ? "selected" : ""}>L2 提示复核</option>
            <option value="L3" ${tier === "L3" ? "selected" : ""}>L3 人工检查</option>
          </select>
        </div>
        <button class="btn" data-action="apply-rule-filter">筛选</button>
        <span class="muted small" style="align-self:center;">当前显示 ${rules.length} 条</span>
      </div>
      <div class="card" style="padding:0;overflow:hidden;margin-bottom:14px;">
        <div class="table-wrap">
          <table class="tbl">
            <thead><tr><th>规则编号</th><th>名称</th><th>层级</th><th>文书类型</th><th>严重程度</th><th>状态</th><th>测试用例</th></tr></thead>
            <tbody>
              ${rules.map((r) => `
                <tr>
                  <td class="mono xs nowrap">${esc(r.rule_no)}</td>
                  <td><div style="font-weight:600;">${esc(r.name)}</div>${r.message ? `<div class="muted xs">${esc(r.message)}</div>` : ""}</td>
                  <td class="nowrap">${badge(r.tier, DOCTYPE_TIER[r.tier] || "badge-muted")}</td>
                  <td class="xs">${esc((r.doc_types || []).join("、") || "—")}</td>
                  <td class="nowrap">${badge(r.severity, SEVERITY_BADGE[r.severity] || "badge-muted")}</td>
                  <td class="nowrap">${badge(r.status_label, r.status_label === "启用" ? "badge-ok" : r.status_label === "草稿" ? "badge-warn" : "badge-muted")}</td>
                  <td class="nowrap xs">${r.tests_total ? `${r.tests_passed}/${r.tests_total}${r.tests_failed ? " ⚠" : ""}` : "—"}</td>
                </tr>`).join("") || '<tr><td colspan="7" class="empty-row">没有符合条件的规则。</td></tr>'}
            </tbody>
          </table>
        </div>
      </div>
      <details class="card">
        <summary style="cursor:pointer;font-weight:700;">第一层：问题类型台账（${(data.types || []).length} 类）</summary>
        <div class="table-wrap" style="margin-top:10px;">
          <table class="tbl">
            <thead><tr><th>序号</th><th>文书类型</th><th>问题类型</th><th>覆盖方式</th><th>自动层级</th><th>对应规则</th></tr></thead>
            <tbody>
              ${(data.types || []).map((t) => `
                <tr>
                  <td class="nowrap">${t.no}</td>
                  <td class="nowrap">${esc(t.doc_type_name)}</td>
                  <td>${esc(t.name)}${t.note ? `<div class="muted xs">${esc(t.note)}</div>` : ""}</td>
                  <td class="nowrap">${badge(coverLabels[t.coverage] || t.coverage, t.coverage === "auto" ? "badge-ok" : t.coverage === "hint" ? "badge-warn" : "badge-muted")}</td>
                  <td class="nowrap">${esc(t.effective_tier || t.tier || "—")}</td>
                  <td class="mono xs">${esc((t.rule_nos || []).join("、") || "—")}</td>
                </tr>`).join("")}
            </tbody>
          </table>
        </div>
      </details>
      <details class="card">
        <summary style="cursor:pointer;font-weight:700;">质量评价标准（${stds.length} 项）· 已映射现有规则 ${disp.mapped || 0} / 候选新增 ${disp.candidate || 0} / 仅人工检查 ${disp.manual || 0} / 不适用或超出范围 ${disp.out_of_scope || 0}</summary>
        <div class="muted xs" style="margin-top:6px;">需求方《护理信息（护理文书）质量评价标准》对照台账（全部待科室确认）。候选新增规则本次未启用自动判定；仅人工检查项已进入相应文书的人工检查清单。</div>
        <div class="table-wrap" style="margin-top:10px;">
          <table class="tbl">
            <thead><tr><th>编号</th><th>类别</th><th>评价标准原文</th><th>分值/扣分</th><th>处置方式</th><th>文书</th><th>对应规则 / 说明</th></tr></thead>
            <tbody>
              ${stds.map((s) => `
                <tr>
                  <td class="mono xs nowrap">${esc(s.id)}</td>
                  <td class="nowrap xs">${esc(s.category)}</td>
                  <td>${esc(s.text)}</td>
                  <td class="nowrap xs">${s.score !== null && s.score !== undefined ? Number(s.score) : "—"} / ${s.deduction !== null && s.deduction !== undefined ? Number(s.deduction) : "—"}</td>
                  <td class="nowrap">${badge(s.disposition_label || s.disposition, dispBadge[s.disposition] || "badge-muted")}</td>
                  <td class="nowrap xs">${esc(s.doc_type_name || "—")}</td>
                  <td class="xs">${(s.rule_nos || []).length ? `<span class="mono">${esc(s.rule_nos.join("、"))}</span>` : ""}${s.note ? `<div class="muted">${esc(s.note)}</div>` : ""}</td>
                </tr>`).join("") || '<tr><td colspan="7" class="empty-row">暂无质量评价标准数据。</td></tr>'}
            </tbody>
          </table>
        </div>
      </details>`;
  }

  function renderTemplates() {
    const templates = state.templates;
    if (!templates) {
      mainEl.innerHTML = '<div class="loading-block">正在加载模板…</div>';
      return;
    }
    mainEl.innerHTML = `
      <div class="page-head"><div><h1 class="page-title">模板与字段</h1><div class="page-sub">12 类护理文书模板及字段定义（只读）。模板编辑、样例提取测试请在桌面版“模板与字段管理”中进行。</div></div></div>
      <div class="tpl-grid">
        ${templates.map((t) => `
          <details class="panel tpl-card">
            <summary style="padding:12px 14px;">
              <div class="tpl-head">
                <div><div class="tpl-name">${esc(t.name)}</div><div class="muted xs">${esc(t.doc_type_code)} · 版本 ${esc(t.version)} · ${t.field_count} 个字段</div></div>
                <div class="row" style="gap:4px;">${badge(t.status_label || t.status, t.status === "enabled" ? "badge-ok" : "badge-muted")}${t.is_preset ? badge("预置", "badge-info") : ""}</div>
              </div>
              ${t.error ? `<div class="item-text" style="color:var(--danger);margin-top:5px;">${esc(t.error)}</div>` : ""}
            </summary>
            <div class="panel-body" style="border-top:1px solid var(--border);">
              ${t.note ? `<div class="muted xs" style="margin-bottom:6px;">${esc(t.note)}</div>` : ""}
              <div class="tpl-fields table-wrap">
                <table class="tbl">
                  <thead><tr><th>字段编码</th><th>名称</th><th>类型</th><th>必填</th><th>重复</th><th>页</th></tr></thead>
                  <tbody>
                    ${(t.fields || []).map((f) => `<tr><td class="mono xs">${esc(f.field_code)}</td><td>${esc(f.name)}${f.unit ? `（${esc(f.unit)}）` : ""}</td><td class="xs">${esc(f.data_type)}</td><td>${f.required ? "是" : ""}</td><td>${f.repeating ? "是" : ""}</td><td class="xs">${esc(f.page_index)}</td></tr>`).join("") || '<tr><td colspan="6" class="empty-row">该模板没有字段。</td></tr>'}
                  </tbody>
                </table>
              </div>
            </div>
          </details>`).join("")}
      </div>`;
  }

  function renderAiCalls() {
    const data = state.aiCalls;
    if (!data) {
      mainEl.innerHTML = '<div class="loading-block">正在加载大模型调用日志…</div>';
      return;
    }
    const s = data.summary || {};
    const calls = data.calls || [];
    const providers = (data.providers || []).map((p) => `${esc(p.name)}（${esc(p.model)}${p.has_key ? "" : "，未配置密钥"}）`).join("　") || "未配置可用模型";
    const byType = (data.by_type || []).map((t) => `<span class="pill pill-muted">${esc(t.label)}：${t.calls} 次 / ${t.total_tokens} tokens</span>`).join(" ");
    const rows = calls.map((r) => `
      <tr>
        <td class="nowrap xs">${esc(fmtTime(r.started_at))}</td>
        <td>${badge(r.type_label || r.call_type || "—", "badge-info")}</td>
        <td class="xs">${esc(r.model || "—")}</td>
        <td class="xs">${esc(r.case_code || "—")}${r.document_title ? `<div class="muted xs">${esc(r.document_title)}</div>` : ""}</td>
        <td class="xs">${esc(r.rule_no || "—")}</td>
        <td class="xs">${esc(r.masked_label || "—")}</td>
        <td>${badge(r.status === "ok" ? "成功" : r.status === "failed" ? "失败" : "进行中", r.status === "ok" ? "badge-ok" : r.status === "failed" ? "badge-danger" : "badge-warn")}</td>
        <td class="mono xs">${r.prompt_tokens ?? 0}</td>
        <td class="mono xs">${r.completion_tokens ?? 0}</td>
        <td class="mono xs"><b>${r.total_tokens ?? 0}</b></td>
        <td class="mono xs">${r.duration_ms != null ? (r.duration_ms / 1000).toFixed(1) + " 秒" : "—"}</td>
        <td class="xs">${esc(r.error_message || "")}</td>
        <td><button class="btn btn-xs" data-action="ai-call-detail" data-id="${r.id}">详情</button></td>
      </tr>`).join("");
    mainEl.innerHTML = `
      <div class="page-head">
        <div><h1 class="page-title">大模型调用日志</h1><div class="page-sub">记录每次大模型调用的模型、耗时、状态与 token 消耗；请求与响应原文仅保存在本机数据目录 ai/calls/，不记录 API Key。</div></div>
        <div class="row"><button class="btn" data-action="reload-ai-calls">刷新</button></div>
      </div>
      <div class="card" style="margin-bottom:12px;">
        <div class="kv">
          <div class="k">当前状态</div><div class="v">${badge(data.status || "—", data.llm_enabled ? "badge-purple" : "badge-ok")}</div>
          <div class="k">可用模型</div><div class="v">${providers}</div>
          <div class="k">按类型</div><div class="v">${byType || "暂无调用"}</div>
        </div>
        <div class="muted xs" style="margin-top:8px;">可在“设置与备份 → 大模型辅助”中开启或关闭；开启后校对过程中会实时显示模型输出。</div>
      </div>
      <div class="stat-grid">
        <div class="stat-card"><div class="stat-num">${s.calls ?? 0}</div><div class="stat-label">调用次数（成功 ${s.ok ?? 0} / 失败 ${s.failed ?? 0}）</div></div>
        <div class="stat-card primary"><div class="stat-num">${s.total_tokens ?? 0}</div><div class="stat-label">累计消耗 token（合计）</div></div>
        <div class="stat-card"><div class="stat-num">${s.prompt_tokens ?? 0}</div><div class="stat-label">输入 Prompt tokens</div></div>
        <div class="stat-card"><div class="stat-num">${s.completion_tokens ?? 0}</div><div class="stat-label">输出 Completion tokens</div></div>
      </div>
      <div class="card">
        <div class="table-wrap">
          <table class="tbl">
            <thead><tr><th>时间</th><th>类型</th><th>模型</th><th>患者组 / 文书</th><th>规则/条款</th><th>遮蔽</th><th>状态</th><th>Prompt</th><th>Completion</th><th>Total</th><th>耗时</th><th>错误</th><th></th></tr></thead>
            <tbody>${rows || '<tr><td colspan="13" class="empty-row">暂无大模型调用记录。开启大模型辅助并完成一次校对后，这里会显示每次调用及 token 消耗。</td></tr>'}</tbody>
          </table>
        </div>
        <div class="muted xs" style="margin-top:8px;">上方合计为最近 ${calls.length} 条调用记录；超过 500 条时只展示最近记录。</div>
      </div>`;
  }

  async function showAiCallDetail(id) {
    try {
      const detail = await api(`/api/ai/calls/${id}`);
      const r = detail.call || {};
      const tr = detail.transcript || {};
      openModal({
        title: `大模型调用详情 #${r.id ?? id}`,
        wide: true,
        body: `
          <div class="kv" style="margin-bottom:10px;">
            <div class="k">时间 / 耗时</div><div class="v">${esc(fmtTime(r.started_at))} → ${esc(fmtTime(r.finished_at))}${r.duration_ms != null ? `（${(r.duration_ms / 1000).toFixed(1)} 秒）` : ""}</div>
            <div class="k">类型 / 模型</div><div class="v">${esc(r.type_label || r.call_type || "")} ｜ ${esc(r.model || tr.model || "—")}</div>
            <div class="k">患者组 / 文书</div><div class="v">${esc(r.case_code || "—")}　${esc(r.document_title || "")}</div>
            <div class="k">状态</div><div class="v">${esc(r.status || "—")}${r.error_message ? "　" + esc(r.error_message) : ""}</div>
            <div class="k">Token 用量</div><div class="v">输入 ${r.prompt_tokens ?? 0} ｜ 输出 ${r.completion_tokens ?? 0} ｜ 合计 ${r.total_tokens ?? 0}</div>
          </div>
          <div class="card-title">请求（已脱敏，不含密钥）</div>
          <pre class="code-box">${esc(tr.prompt || "（无请求内容留存）")}</pre>
          <div class="card-title" style="margin-top:10px;">响应</div>
          <pre class="code-box">${esc(tr.answer || "（无响应内容留存）")}</pre>`,
        footer: `<button class="btn btn-primary" data-action="close-modal">关闭</button>`,
      });
    } catch (err) {
      toast(err.message, "err");
    }
  }

  function renderSettings() {
    const s = state.settings;
    const b = state.backups;
    if (!s) {
      mainEl.innerHTML = '<div class="loading-block">正在加载设置…</div>';
      return;
    }
    const print = s.print || {};
    const quality = s.quality || {};
    const llm = s.llm || {};
    const llmProviders = (llm.providers || []).map((p) => `${esc(p.name)}（${esc(p.model)}${p.has_key ? "" : "，未配置密钥"}）`).join("　") || "未配置可用模型";
    const backups = (b && b.backups) || [];
    const logs = state.logs || [];
    mainEl.innerHTML = `
      <div class="page-head"><div><h1 class="page-title">设置与备份</h1><div class="page-sub">网页版与桌面版共用同一数据目录；这里可以调整大模型辅助、打印隐私选项、立即备份或恢复。</div></div></div>
      <div class="card" style="margin-bottom:12px;">
        <div class="card-title">当前状态</div>
        <div class="kv">
          <div class="k">当前操作人</div><div class="v">${esc(s.operator)}（打开即用，无需登录）</div>
          <div class="k">运行模式</div><div class="v">${badge(s.mode, s.llm_enabled ? "badge-purple" : "badge-ok")}　${s.llm_enabled ? "大模型辅助已开启，校对时会显示实时输出并记录 token 消耗。" : "离线模式：大模型辅助已关闭，软件不发起任何网络请求。"}</div>
          <div class="k">数据目录</div><div class="v mono xs">${esc(s.data_dir)}</div>
          <div class="k">版本</div><div class="v">应用 ${esc((s.version && s.version.app_version) || "—")}　预置 ${esc((s.version && s.version.presets_version) || "—")}　规则 ${esc((s.version && s.version.rules_total) || "—")} 条</div>
          <div class="k">质量阈值（临时值）</div><div class="v">字段置信度门槛 ${esc(quality.default_min_confidence ?? "—")}　每页最少文字块 ${esc(quality.page_min_blocks ?? "—")}　平均置信度下限 ${esc(quality.page_min_mean_confidence ?? "—")}</div>
        </div>
      </div>

      <div class="card" style="margin-bottom:12px;">
        <div class="card-title">大模型辅助 ${badge(llm.enabled ? "已开启" : "离线关闭", llm.enabled ? "badge-purple" : "badge-ok")}</div>
        <div class="modal-note">开启后，校对时会把脱敏后的跨文书摘要与匹配到的评价标准条款发送到模型接口做语义审核；模型输出只作为“AI 提示”复核项，不自动判定合格或不合格。校对弹窗会实时显示模型输出，每次调用的 token 消耗记录在“大模型日志”中。</div>
        <div class="kv" style="margin-bottom:10px;">
          <div class="k">当前状态</div><div class="v">${esc(llm.status || "—")}</div>
          <div class="k">可用模型</div><div class="v">${llmProviders}</div>
        </div>
        <div class="row" style="gap:16px;margin-bottom:8px;">
          <label class="checkbox"><input type="checkbox" id="setLlmEnabled" ${llm.enabled ? "checked" : ""}> 启用大模型辅助（开启前会再次确认）</label>
          <label class="checkbox"><input type="checkbox" id="setLlmMask" ${llm.mask !== false ? "checked" : ""}> 发送前脱敏患者标识</label>
        </div>
        <div class="row" style="margin-bottom:10px;">
          <div class="field" style="min-width:160px;"><label>单次超时（秒）</label><input class="input" id="setLlmTimeout" type="number" min="5" max="600" value="${esc(llm.timeout ?? 60)}"></div>
        </div>
        <div class="row">
          <button class="btn btn-primary" data-action="save-llm-settings">保存大模型设置</button>
          <button class="btn" data-action="test-llm">测试连接</button>
          <button class="btn btn-ghost" data-action="open-ai-logs">查看调用日志与 token 消耗</button>
        </div>
        <div class="muted xs" style="margin-top:6px;">API Key 只保存在本机数据目录 config/llm.key 或环境变量，不写入数据库、日志、导出与备份。</div>
      </div>

      <div class="card" style="margin-bottom:12px;">
        <div class="card-title">打印隐私选项</div>
        <div class="modal-note">打印清单默认显示患者身份信息；取消勾选后，打印件只保留患者代号。</div>
        <div class="row" style="gap:16px;margin-bottom:10px;">
          <label class="checkbox"><input type="checkbox" id="setShowName" ${print.show_name ? "checked" : ""}> 显示姓名</label>
          <label class="checkbox"><input type="checkbox" id="setShowInpatient" ${print.show_inpatient_no ? "checked" : ""}> 显示住院号</label>
          <label class="checkbox"><input type="checkbox" id="setShowBed" ${print.show_bed_no ? "checked" : ""}> 显示床号</label>
          <div class="field" style="min-width:130px;"><label>纸张方向</label>
            <select class="input" id="setOrientation">
              <option value="portrait" ${print.orientation !== "landscape" ? "selected" : ""}>A4 纵向</option>
              <option value="landscape" ${print.orientation === "landscape" ? "selected" : ""}>A4 横向</option>
            </select>
          </div>
        </div>
        <button class="btn btn-primary" data-action="save-print-settings">保存打印设置</button>
      </div>

      <div class="card" style="margin-bottom:12px;">
        <div class="row-between" style="margin-bottom:8px;">
          <div><div class="card-title" style="margin-bottom:2px;">备份与恢复</div><div class="muted xs">备份包含数据库、原始文书文件、规则/模板/词典；不包含大模型接口密钥。备份位置：<span class="mono">${esc((b && b.backup_root) || "")}</span></div></div>
          <button class="btn btn-primary" data-action="backup-now">立即备份</button>
        </div>
        <div class="table-wrap">
          <table class="tbl">
            <thead><tr><th>备份时间</th><th>类型</th><th>大小</th><th>状态</th><th>操作</th></tr></thead>
            <tbody>
              ${backups.length ? backups.map((row) => `
                <tr>
                  <td class="nowrap">${esc(fmtTime(row.started_at))}</td>
                  <td>${esc(row.type_label || row.backup_type || "—")}</td>
                  <td class="nowrap">${esc(row.size_label || "—")}</td>
                  <td class="nowrap">${row.exists ? badge("可用", "badge-ok") : badge("备份文件缺失", "badge-danger")}${row.status && row.status !== "ok" ? " " + badge(String(row.status), "badge-warn") : ""}</td>
                  <td class="nowrap">
                    <button class="btn btn-xs" data-action="backup-verify" data-path="${esc(row.backup_path)}">校验</button>
                    <button class="btn btn-xs btn-danger" data-action="backup-restore" data-path="${esc(row.backup_path)}" ${row.exists ? "" : "disabled"}>恢复…</button>
                  </td>
                </tr>`).join("") : '<tr><td colspan="5" class="empty-row">暂无备份记录。点击右上角“立即备份”创建第一份备份。</td></tr>'}
            </tbody>
          </table>
        </div>
        <div class="muted xs" style="margin-top:8px;">恢复前系统会自动再备份一次当前数据；恢复会覆盖当前数据库与原始文件，请谨慎操作。</div>
      </div>

      <details class="card">
        <summary style="cursor:pointer;font-weight:700;">最近操作日志（${logs.length} 条）</summary>
        <div class="table-wrap" style="margin-top:10px;max-height:340px;overflow:auto;">
          <table class="tbl">
            <thead><tr><th>时间</th><th>操作</th><th>操作人</th><th>对象</th><th>结果</th></tr></thead>
            <tbody>
              ${logs.map((l) => `<tr><td class="nowrap xs">${esc(fmtTime(l.operated_at))}</td><td>${esc(l.action_label || l.action_type || "")}</td><td class="nowrap">${esc(l.operator_name || "")}</td><td class="xs">${esc((l.object_type || "") + (l.object_id ? " #" + l.object_id : ""))}</td><td>${badge(l.result === "ok" || l.result === "成功" ? "成功" : String(l.result || "—"), l.result === "ok" || l.result === "成功" ? "badge-ok" : "badge-warn")}</td></tr>`).join("") || '<tr><td colspan="5" class="empty-row">暂无日志。</td></tr>'}
            </tbody>
          </table>
        </div>
      </details>`;
  }

  // ------------------------------------------------------------------ 操作实现
  function currentIssue(id) {
    return ((state.workspace && state.workspace.issues) || []).find((i) => i.id === id);
  }

  function currentReview(id) {
    return ((state.workspace && state.workspace.reviews) || []).find((r) => r.id === id);
  }

  function updateLocatedView(pageChanged) {
    const ws = state.workspace;
    const oldCenter = document.getElementById("centerPanel");
    if (!ws || !oldCenter) {
      render();
      return;
    }
    const docs = ws.documents || [];
    // 1) 左侧文书列表仅切换选中态，不重建列表
    document.querySelectorAll(".doc-list .doc-item").forEach((el) => {
      el.classList.toggle("active", Number(el.dataset.id) === Number(state.selectedDocId));
    });
    // 2) 只替换中间的 PDF 预览面板，保留整页与右侧清单的滚动位置
    const stageScroll = (document.getElementById("previewStage") || {}).scrollTop || 0;
    const currentDoc = docs.find((d) => Number(d.id) === Number(state.selectedDocId)) || null;
    const holder = document.createElement("div");
    holder.innerHTML = renderPreviewPanel(currentDoc);
    const newPanel = holder.firstElementChild;
    if (newPanel) {
      oldCenter.replaceWith(newPanel);
      const stage = document.getElementById("previewStage");
      if (stage) stage.scrollTop = pageChanged ? 0 : stageScroll;
    }
    // 3) 右侧清单仅更新高亮卡片，不重建列表
    document.querySelectorAll(".right-body .item-card").forEach((el) => {
      const id = el.dataset.id;
      const action = el.dataset.action;
      const active = (action === "locate-issue" && Number(state.highlightIssueId) === Number(id)) || (action === "locate-review" && state.highlightIssueId === `r${id}`);
      el.classList.toggle("active", active);
    });
  }

  async function locateItem(item, key) {
    if (!item) return;
    const docId = item.document_id;
    if (!docId) {
      toast("该事项未关联到具体文书页面");
      return;
    }
    const prevDocId = state.selectedDocId;
    const prevPage = state.pageIndex;
    if (key !== undefined) state.highlightIssueId = key;
    state.highlightBBox = Array.isArray(item.bbox_json) && item.bbox_json.length === 4 ? item.bbox_json : null;
    if (Number(docId) !== Number(state.selectedDocId)) {
      state.selectedDocId = docId;
      state.docDetail = await api(`/api/documents/${docId}`);
    }
    const pages = (state.docDetail && state.docDetail.pages) || [];
    const wanted = item.page_index || (pages[0] && pages[0].page_index) || 1;
    state.pageIndex = pages.some((p) => p.page_index === wanted) ? wanted : (pages[0] && pages[0].page_index) || 1;
    state.selectedBlockId = null;
    const pageChanged = Number(docId) !== Number(prevDocId) || state.pageIndex !== prevPage;
    updateLocatedView(pageChanged);
  }

  async function proofreadCase(documentId) {
    if (!state.caseId) return;
    try {
      const res = await withBusy("正在本地识别文字、执行规则；如已开启大模型辅助，下方会实时显示模型分析过程…", () =>
        apiJson(`/api/cases/${state.caseId}/proofread`, "POST", documentId ? { document_id: documentId } : {})
      );
      const s = res.summary || {};
      toast(`校对完成：问题 ${s.issues ?? 0} 条，复核 ${s.reviews ?? 0} 条，规则 ${s.rules_run ?? 0} 条`);
      await refreshCaseData();
    } catch (err) {
      toast(err.message, "err");
    }
  }

  async function quickProofread(caseId) {
    try {
      await withBusy("正在校对患者组，请稍候…", () => apiJson(`/api/cases/${caseId}/proofread`, "POST", {}));
      toast("校对完成");
      await refreshCurrentList();
    } catch (err) {
      toast(err.message, "err");
    }
  }

  async function batchProofread() {
    const ids = Array.from(state.selectedCaseIds);
    if (!ids.length) return;
    try {
      const res = await withBusy(`正在批量校对 ${ids.length} 个患者组…`, () => apiJson("/api/cases/proofread", "POST", { case_ids: ids }));
      toast(`批量校对完成：${(res.results || []).length} 个患者组`);
      await refreshCurrentList();
    } catch (err) {
      toast(err.message, "err");
    }
  }

  async function loadDemo() {
    try {
      const res = await withBusy("正在生成并校对演示病例（模拟数据，约需十余秒）…", () => apiJson("/api/demo", "POST", {}));
      toast(`已载入演示病例 ${res.case_code || ""}：${res.documents} 份文书，${res.issues} 条待处理问题`);
      await loadOverview();
      state.selectedDocId = null;
      state.pageIndex = 1;
      state.workspace = null;
      navigate(`#/case/${res.case_id}`);
    } catch (err) {
      toast(err.message, "err");
    }
  }

  function openPrint(ids, opts) {
    const list = (ids || []).filter(Boolean);
    if (!list.length) {
      toast("请先选择要打印的患者组", "err");
      return;
    }
    const q = new URLSearchParams();
    const o = opts || {};
    if (list.length > 1) q.set("ids", list.join(","));
    if (o.kinds) q.set("kinds", o.kinds);
    if (o.show_name !== undefined) q.set("show_name", o.show_name ? "1" : "0");
    if (o.show_inpatient_no !== undefined) q.set("show_inpatient_no", o.show_inpatient_no ? "1" : "0");
    if (o.show_bed_no !== undefined) q.set("show_bed_no", o.show_bed_no ? "1" : "0");
    if (o.orientation) q.set("orientation", o.orientation);
    const url = list.length > 1 ? `/api/print?${q.toString()}` : `/api/cases/${list[0]}/print?${q.toString()}`;
    window.open(url, "_blank");
  }

  function exportCase(fmt) {
    if (!state.caseId) return;
    const url = `/api/cases/${state.caseId}/export?fmt=${encodeURIComponent(fmt)}&include_identity=1`;
    const a = document.createElement("a");
    a.href = url;
    a.download = "";
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    toast("已开始导出，请查看浏览器下载");
  }

  async function markIssue(id, mark) {
    try {
      await apiJson(`/api/issues/${id}`, "PATCH", { action: mark });
      const label = { done: "已标记为已处理", ignored: "已标记为无需处理（误报）", reopen: "已重新打开" }[mark] || "已保存";
      toast(label);
      await refreshCaseData();
    } catch (err) {
      toast(err.message, "err");
    }
  }

  async function resolveReview(id, outcome, note) {
    try {
      await apiJson(`/api/reviews/${id}`, "PATCH", { outcome, note: note || "" });
      toast(outcome === "verified" ? "已核实（无需处理）" : outcome === "corrected" ? "已标记为已修正" : "已重新打开");
      await refreshCaseData();
    } catch (err) {
      toast(err.message, "err");
    }
  }

  async function recordCheck(ruleNo, status) {
    if (!state.selectedDocId) return;
    try {
      await apiJson(`/api/documents/${state.selectedDocId}/checks`, "POST", { rule_no: ruleNo, status });
      toast(status === "ok" ? "已登记：无问题" : "已登记：不适用");
      await refreshCaseData({ overview: true });
    } catch (err) {
      toast(err.message, "err");
    }
  }

  async function confirmField(id) {
    try {
      await apiJson(`/api/fields/${id}`, "PATCH", { action: "confirm" });
      toast("已确认 AI 字段并重跑本地规则");
      await refreshCaseData();
    } catch (err) {
      toast(err.message, "err");
    }
  }

  async function expectedConfirm(docTypeId, status) {
    if (!state.caseId) return;
    try {
      await apiJson(`/api/cases/${state.caseId}/expected`, "POST", { doc_type_id: docTypeId, status });
      toast(status === "confirmed_missing" ? "已确认缺：已生成问题项" : status === "not_applicable" ? "已标记不适用" : "已标记在场");
      await refreshCaseData();
    } catch (err) {
      toast(err.message, "err");
    }
  }

  async function toggleHis(docId, done) {
    if (!done) {
      const ok = await confirmDialog("撤销标记", "撤销“已在 HIS 修改”标记，把文书恢复为待处理？", "撤销标记");
      if (!ok) return;
    }
    try {
      await apiJson(`/api/documents/${docId}/his-modified`, "POST", { done });
      toast(done ? "已标记“已在 HIS 修改（已处理）”" : "已撤销标记");
      await refreshCaseData();
    } catch (err) {
      toast(err.message, "err");
    }
  }

  async function saveBlock(blockId) {
    const input = document.getElementById("blockTextInput");
    const text = input ? input.value.trim() : "";
    if (!text) {
      toast("识别文字不能为空", "err");
      return;
    }
    try {
      await withBusy("正在保存校正并重跑本地规则…", () => apiJson(`/api/blocks/${blockId}`, "PATCH", { text }));
      state.selectedBlockId = null;
      state.highlightBBox = null;
      toast("已保存校正并重跑本地规则");
      await refreshCaseData();
    } catch (err) {
      toast(err.message, "err");
    }
  }

  function openNewCaseModal() {
    openModal({
      title: "新建患者组",
      body: `
        <div class="modal-note">患者代号会自动生成；姓名、住院号等可以稍后补充，未填写时相关规则只提示不判定。</div>
        <div class="form-grid">
          <div class="field"><label>姓名</label><input class="input" id="ncName" placeholder="如：测试患者甲"></div>
          <div class="field"><label>住院号</label><input class="input" id="ncInpatient" placeholder="如：T000001"></div>
          <div class="field"><label>科室 / 病区</label><input class="input" id="ncDept" value="产科"></div>
          <div class="field"><label>床号</label><input class="input" id="ncBed"></div>
          <div class="field"><label>入院日期</label><input class="input" id="ncAdmission" type="date"></div>
          <div class="field"><label>备注</label><input class="input" id="ncNote"></div>
        </div>`,
      footer: `<button class="btn" data-action="close-modal">取消</button><button class="btn btn-primary" id="ncSubmit">创建患者组</button>`,
      onMount(mask) {
        mask.querySelector("#ncSubmit").addEventListener("click", async () => {
          try {
            const res = await withBusy("正在创建患者组…", () =>
              apiJson("/api/cases", "POST", {
                patient_name: mask.querySelector("#ncName").value.trim(),
                inpatient_no: mask.querySelector("#ncInpatient").value.trim(),
                department: mask.querySelector("#ncDept").value.trim(),
                bed_no: mask.querySelector("#ncBed").value.trim(),
                admission_date: mask.querySelector("#ncAdmission").value,
                note: mask.querySelector("#ncNote").value.trim(),
              })
            );
            closeModal();
            toast(`已创建患者组 ${res.case.case_code}`);
            await loadOverview();
            state.selectedDocId = null;
            state.pageIndex = 1;
            state.workspace = null;
            navigate(`#/case/${res.case_id}`);
          } catch (err) {
            toast(err.message, "err");
          }
        });
      },
    });
  }

  async function openImportModal() {
    try {
      if (!state.overview) await loadOverview();
      const data = await api("/api/cases");
      const cases = data.cases || [];
      const defaultCase = state.caseId && cases.some((c) => c.id === state.caseId) ? String(state.caseId) : "";
      const docTypes = state.overview.doc_types || [];
      openModal({
        title: "导入 PDF / 照片",
        wide: true,
        body: `
          <div class="modal-note">支持 HIS 导出的 PDF 与手机照片（JPG/PNG/HEIC）。同一批照片默认合并为一份照片组文书；导入后可自动完成本地校对。</div>
          <div class="form-grid">
            <div class="field"><label>导入到哪个患者组</label>
              <select class="input" id="imCase">
                <option value="">＋ 新建患者组（导入时自动创建）</option>
                ${cases.map((c) => `<option value="${c.id}" ${String(c.id) === defaultCase ? "selected" : ""}>${esc(c.case_code)} · ${esc(c.patient_name || "未填姓名")}</option>`).join("")}
              </select>
            </div>
            <div class="field"><label>新建时的姓名 / 住院号（可选，用于自动新建）</label>
              <div class="row" style="gap:6px;">
                <input class="input grow" id="imPatient" placeholder="姓名（可选）">
                <input class="input grow" id="imInpatient" placeholder="住院号（可选）">
              </div>
            </div>
            <div class="field"><label>文书类型</label>
              <select class="input" id="imDocType">
                <option value="">自动识别（推荐）</option>
                ${docTypes.map((t) => `<option value="${esc(t.code)}">${esc(t.name)}（${esc(t.code)}）</option>`).join("")}
              </select>
            </div>
            <div class="field"><label>选项</label>
              <div class="row" style="gap:12px;padding-top:5px;">
                <label class="checkbox"><input type="checkbox" id="imAutoProofread" checked> 导入后自动校对</label>
                <label class="checkbox"><input type="checkbox" id="imSeparate"> 每张照片单独成一份文书</label>
              </div>
            </div>
            <div class="field full"><label>选择文件（可多选）</label>
              <input class="input" type="file" id="imFiles" multiple accept=".pdf,.jpg,.jpeg,.png,.heic,.heif,.bmp,.tif,.tiff,.webp">
              <div class="upload-drop" id="imFileHint" style="margin-top:6px;">尚未选择文件</div>
            </div>
          </div>`,
        footer: `<button class="btn" data-action="close-modal">取消</button><button class="btn btn-primary" id="imSubmit">开始导入</button>`,
        onMount(mask) {
          const fileInput = mask.querySelector("#imFiles");
          const hint = mask.querySelector("#imFileHint");
          fileInput.addEventListener("change", () => {
            const names = Array.from(fileInput.files || []).map((f) => f.name);
            hint.textContent = names.length ? `已选择 ${names.length} 个文件：${names.slice(0, 4).join("、")}${names.length > 4 ? " 等" : ""}` : "尚未选择文件";
          });
          mask.querySelector("#imSubmit").addEventListener("click", async () => {
            const files = Array.from(fileInput.files || []);
            if (!files.length) {
              toast("请先选择至少一个 PDF 或照片文件", "err");
              return;
            }
            const fd = new FormData();
            const caseId = mask.querySelector("#imCase").value;
            if (caseId) fd.append("case_id", caseId);
            fd.append("patient_name", mask.querySelector("#imPatient").value.trim());
            fd.append("inpatient_no", mask.querySelector("#imInpatient").value.trim());
            fd.append("doc_type", mask.querySelector("#imDocType").value);
            fd.append("separate_images", mask.querySelector("#imSeparate").checked ? "1" : "0");
            fd.append("auto_proofread", mask.querySelector("#imAutoProofread").checked ? "1" : "0");
            files.forEach((f) => fd.append("files", f, f.name));
            try {
              const res = await withBusy("正在导入文件并校对（照片识别可能需要更久），请稍候…", () => api("/api/import", { method: "POST", body: fd }));
              closeModal();
              const results = res.results || [];
              const ok = results.filter((r) => r.ok).length;
              const failed = results.filter((r) => !r.ok);
              await loadOverview();
              state.selectedDocId = null;
              state.pageIndex = 1;
              state.workspace = null;
              if (failed.length) {
                openModal({
                  title: "导入完成（部分失败）",
                  body: `<div class="modal-note">成功导入 ${ok} 个文件，失败 ${failed.length} 个。</div><div class="stack">${failed.map((r) => `<div class="modal-warn" style="margin-bottom:0;"><b>${esc(r.name)}</b>：${esc(r.error || "未知原因")}${r.suggestion ? `<div class="xs" style="margin-top:3px;">${esc(r.suggestion)}</div>` : ""}</div>`).join("")}</div>`,
                  footer: `<button class="btn btn-primary" data-action="open-case" data-id="${res.case_id}">查看患者组</button>`,
                });
              } else {
                toast(`已导入 ${ok} 个文件${res.proofread ? "并完成校对" : ""}`);
                navigate(`#/case/${res.case_id}`);
              }
            } catch (err) {
              toast(err.message, "err");
            }
          });
        },
      });
    } catch (err) {
      toast(err.message, "err");
    }
  }

  function openProfileModal() {
    if (!state.workspace) return;
    const p = state.workspace.profile || {};
    const has = (k) => (p[k] === null || p[k] === undefined ? "" : p[k] ? "checked" : "");
    openModal({
      title: "病例概况",
      body: `
        <div class="modal-note">病例概况是许多规则的触发前提（应有文书、时点类、频次类规则）。保存后会按新概况重跑本地规则。</div>
        <div class="form-grid">
          <div class="field"><label>分娩方式</label>
            <select class="input" id="pfDelivery">
              ${["", "顺产", "剖宫产", "顺转剖"].map((x) => `<option value="${esc(x)}" ${(p.delivery_mode || "") === x ? "selected" : ""}>${x || "（未填）"}</option>`).join("")}
            </select>
          </div>
          <div class="field"><label>胎数</label><input class="input" id="pfFetus" type="number" min="0" max="9" value="${p.fetus_count || ""}" placeholder="如 1"></div>
          <div class="field full stack" style="gap:6px;">
            ${Object.entries(PROFILE_LABELS).map(([k, label]) => `<label class="checkbox"><input type="checkbox" id="pf_${k}" ${has(k)}> ${esc(label)}</label>`).join("")}
          </div>
        </div>`,
      footer: `<button class="btn" data-action="close-modal">取消</button><button class="btn btn-primary" id="pfSave">保存并重跑规则</button>`,
      onMount(mask) {
        mask.querySelector("#pfSave").addEventListener("click", async () => {
          const body = { delivery_mode: mask.querySelector("#pfDelivery").value || null, fetus_count: parseInt(mask.querySelector("#pfFetus").value, 10) || null };
          Object.keys(PROFILE_LABELS).forEach((k) => {
            body[k] = mask.querySelector(`#pf_${k}`).checked;
          });
          try {
            const res = await withBusy("正在保存病例概况并重跑本地规则…", () => apiJson(`/api/cases/${state.caseId}/profile`, "POST", body));
            closeModal();
            toast(res.rerun ? "病例概况已保存，并已重跑依赖规则" : "病例概况已保存");
            await refreshCaseData();
          } catch (err) {
            toast(err.message, "err");
          }
        });
      },
    });
  }

  function openCaseInfoModal() {
    if (!state.workspace) return;
    const c = state.workspace.case;
    openModal({
      title: "编辑患者信息",
      body: `
        <div class="form-grid">
          <div class="field"><label>患者代号</label><input class="input" id="ciCode" value="${esc(c.case_code)}"></div>
          <div class="field"><label>姓名</label><input class="input" id="ciName" value="${esc(c.patient_name)}"></div>
          <div class="field"><label>住院号</label><input class="input" id="ciInpatient" value="${esc(c.inpatient_no)}"></div>
          <div class="field"><label>科室 / 病区</label><input class="input" id="ciDept" value="${esc(c.department)}"></div>
          <div class="field"><label>床号</label><input class="input" id="ciBed" value="${esc(c.bed_no)}"></div>
          <div class="field"><label>入院日期</label><input class="input" id="ciAdmission" type="date" value="${esc(c.admission_date)}"></div>
          <div class="field full"><label>备注</label><input class="input" id="ciNote" value="${esc(c.note)}"></div>
        </div>`,
      footer: `<button class="btn" data-action="close-modal">取消</button><button class="btn btn-primary" id="ciSave">保存</button>`,
      onMount(mask) {
        mask.querySelector("#ciSave").addEventListener("click", async () => {
          try {
            await apiJson(`/api/cases/${state.caseId}`, "PATCH", {
              case_code: mask.querySelector("#ciCode").value.trim(),
              patient_name: mask.querySelector("#ciName").value.trim(),
              inpatient_no: mask.querySelector("#ciInpatient").value.trim(),
              department: mask.querySelector("#ciDept").value.trim(),
              bed_no: mask.querySelector("#ciBed").value.trim(),
              admission_date: mask.querySelector("#ciAdmission").value,
              note: mask.querySelector("#ciNote").value.trim(),
            });
            closeModal();
            toast("患者信息已保存");
            await refreshCaseData();
          } catch (err) {
            toast(err.message, "err");
          }
        });
      },
    });
  }

  function openManualIssueModal() {
    if (!state.workspace) return;
    const docs = state.workspace.documents || [];
    const defaultDoc = state.selectedDocId || "";
    openModal({
      title: "人工新增问题项",
      body: `
        <div class="modal-note">用于记录自动规则没有覆盖、人工读出来的问题；与自动规则问题一样可标记处理并打印。</div>
        <div class="form-grid">
          <div class="field"><label>严重程度</label>
            <select class="input" id="miSeverity"><option>警告</option><option>严重</option><option>提示</option></select>
          </div>
          <div class="field"><label>关联文书</label>
            <select class="input" id="miDoc">
              <option value="">（不指定文书）</option>
              ${docs.map((d) => `<option value="${d.id}" ${String(d.id) === String(defaultDoc) ? "selected" : ""}>${esc(d.doc_type_code || "未分类")} · ${esc(d.title)}</option>`).join("")}
            </select>
          </div>
          <div class="field full"><label>问题说明（必填）</label><textarea class="input" id="miDesc" placeholder="如：护理记录中的血压值与体温单不一致"></textarea></div>
          <div class="field full"><label>修改建议（可选）</label><input class="input" id="miSuggestion"></div>
        </div>`,
      footer: `<button class="btn" data-action="close-modal">取消</button><button class="btn btn-primary" id="miSave">新增问题项</button>`,
      onMount(mask) {
        mask.querySelector("#miSave").addEventListener("click", async () => {
          const description = mask.querySelector("#miDesc").value.trim();
          if (!description) {
            toast("请填写问题说明", "err");
            return;
          }
          const docId = parseInt(mask.querySelector("#miDoc").value, 10) || null;
          let pageId = null;
          if (docId && docId === state.selectedDocId && state.docDetail) {
            const page = (state.docDetail.pages || []).find((p) => p.page_index === state.pageIndex);
            pageId = page ? page.id : null;
          }
          try {
            await apiJson(`/api/cases/${state.caseId}/issues`, "POST", {
              description,
              document_id: docId,
              page_id: pageId,
              severity: mask.querySelector("#miSeverity").value,
              suggestion: mask.querySelector("#miSuggestion").value.trim(),
            });
            closeModal();
            toast("已新增问题项");
            await refreshCaseData({ overview: false });
          } catch (err) {
            toast(err.message, "err");
          }
        });
      },
    });
  }

  function openRemarkModal(issue) {
    openModal({
      title: "问题备注",
      body: `<div class="field"><label>备注内容</label><textarea class="input" id="rmText" placeholder="例如：已与责任护士确认，回 HIS 补记录">${esc(issue.remark || "")}</textarea></div>`,
      footer: `<button class="btn" data-action="close-modal">取消</button><button class="btn btn-primary" id="rmSave">保存备注</button>`,
      onMount(mask) {
        mask.querySelector("#rmSave").addEventListener("click", async () => {
          try {
            await apiJson(`/api/issues/${issue.id}`, "PATCH", { action: "remark", remark: mask.querySelector("#rmText").value.trim() });
            closeModal();
            toast("备注已保存");
            await refreshCaseData({ overview: false });
          } catch (err) {
            toast(err.message, "err");
          }
        });
      },
    });
  }

  function openReviewCorrectedModal(review) {
    openModal({
      title: "复核：已修正",
      body: `<div class="field"><label>备注（如修正了什么内容，可选）</label><textarea class="input" id="rvNote"></textarea></div>`,
      footer: `<button class="btn" data-action="close-modal">取消</button><button class="btn btn-primary" id="rvSave">确认已修正</button>`,
      onMount(mask) {
        mask.querySelector("#rvSave").addEventListener("click", async () => {
          const note = mask.querySelector("#rvNote").value.trim();
          closeModal();
          await resolveReview(review.id, "corrected", note);
        });
      },
    });
  }

  function openCheckIssueModal(ruleNo) {
    openModal({
      title: "登记人工检查发现的问题",
      body: `
        <div class="modal-note">检查项：<b>${esc(ruleNo)}</b>。保存后会新增一条人工问题项，并把人检查项标为“发现问题”。</div>
        <div class="form-grid">
          <div class="field"><label>严重程度</label><select class="input" id="ckSeverity"><option>警告</option><option>严重</option><option>提示</option></select></div>
          <div class="field full"><label>问题说明（必填）</label><textarea class="input" id="ckDesc" placeholder="请填写发现的问题"></textarea></div>
        </div>`,
      footer: `<button class="btn" data-action="close-modal">取消</button><button class="btn btn-primary" id="ckSave">保存</button>`,
      onMount(mask) {
        mask.querySelector("#ckSave").addEventListener("click", async () => {
          const description = mask.querySelector("#ckDesc").value.trim();
          if (!description) {
            toast("请填写问题说明", "err");
            return;
          }
          try {
            await apiJson(`/api/documents/${state.selectedDocId}/checks`, "POST", {
              rule_no: ruleNo,
              status: "issue_found",
              description,
              severity: mask.querySelector("#ckSeverity").value,
              page_index: state.pageIndex,
            });
            closeModal();
            toast("已登记问题并关联到人工检查项");
            await refreshCaseData();
          } catch (err) {
            toast(err.message, "err");
          }
        });
      },
    });
  }

  function openFieldModal(field) {
    openModal({
      title: "修改字段值",
      body: `
        <div class="modal-note">字段：<b>${esc(field.field_label || field.field_code)}</b>（${esc(field.field_code)} 第 ${(field.row_index || 0) + 1} 行）。留空表示清空；保存后自动重跑本地规则。</div>
        <div class="field"><label>新的原值</label><input class="input" id="fdRaw" value="${esc(field.raw_text || "")}"></div>`,
      footer: `<button class="btn" data-action="close-modal">取消</button><button class="btn btn-primary" id="fdSave">保存并重跑规则</button>`,
      onMount(mask) {
        mask.querySelector("#fdSave").addEventListener("click", async () => {
          try {
            await withBusy("正在保存字段值并重跑本地规则…", () => apiJson(`/api/fields/${field.id}`, "PATCH", { raw_text: mask.querySelector("#fdRaw").value }));
            closeModal();
            toast("字段值已保存并重跑本地规则");
            await refreshCaseData();
          } catch (err) {
            toast(err.message, "err");
          }
        });
      },
    });
  }

  function showGuideModal() {
    openModal({
      title: "护理病例校对审核系统 · 使用引导",
      wide: true,
      body: `
        <ol class="guide-list">
          <li><strong>打开即用（无需登录）：</strong>进入即可新建、导入和校对病例；操作留痕默认署名“本机操作人”并同步记录 Windows 用户名。</li>
          <li><strong>标准业务流（先录后查）：</strong>在 HIS 完成护理文书录入 → 通过 Microsoft Print to PDF 导出（或手机拍照）→ 新建/选择患者组 → 导入文书，系统自动完成文本层判定 / 本地 OCR 与规则校对。</li>
          <li><strong>四类结论与一次校对：</strong>系统自动区分 <strong>不合格</strong>（L1 可信命中）、<strong>待人工复核</strong>（低置信 / L2 提示 / 缺应有文书 / AI 提示）、<strong>无法校对</strong>、<strong>未发现已配置规则问题</strong>（不等同于绝对合格）。</li>
          <li><strong>原文定位与识别校正：</strong>点击问题项或复核项自动跳转原页并高亮；点击页面上的文字块可在线修正 OCR 文字并重跑本地规则（保留人工处理标记）。</li>
          <li><strong>回 HIS 修改与打印归档：</strong>可打印 / 导出 A4 清单（支持隐去姓名 / 住院号）；回 HIS 修改后，选中文书点“标记已在 HIS 修改”。</li>
          <li><strong>默认纯离线：</strong>大模型 / 多模态辅助默认关闭，软件不发起任何网络请求；可在桌面版“系统设置”中经知情确认后开启，且只生成“AI 提示”进入复核清单。</li>
        </ol>
        <div class="modal-note" style="margin-top:12px;margin-bottom:0;">网页版只监听本机 <span class="mono">127.0.0.1</span>，与桌面版共用同一数据目录；关闭启动窗口即停止服务。</div>`,
      footer: `<button class="btn btn-primary" data-action="close-modal">我知道了</button>`,
    });
  }

  async function savePrintSettings() {
    const body = {
      show_name: document.getElementById("setShowName").checked,
      show_inpatient_no: document.getElementById("setShowInpatient").checked,
      show_bed_no: document.getElementById("setShowBed").checked,
      print_orientation: document.getElementById("setOrientation").value,
    };
    try {
      await apiJson("/api/settings", "PATCH", body);
      toast("打印设置已保存");
      state.settings = (await api("/api/settings"));
      renderSettings();
    } catch (err) {
      toast(err.message, "err");
    }
  }

  async function saveLlmSettings() {
    const enabledEl = document.getElementById("setLlmEnabled");
    const maskEl = document.getElementById("setLlmMask");
    const timeoutEl = document.getElementById("setLlmTimeout");
    if (!enabledEl) return;
    const wasEnabled = !!(state.settings && state.settings.llm && state.settings.llm.enabled);
    const enabled = enabledEl.checked;
    if (enabled && !wasEnabled) {
      const ok = await confirmDialog(
        "开启大模型辅助——知情确认",
        "开启后，校对时会把脱敏后的患者摘要与评价标准条款发送到所配置的模型接口；模型输出只作为“AI 提示”复核项进入复核清单，不自动判定合格或不合格。<br><br>确认开启吗？",
        "确认开启"
      );
      if (!ok) {
        enabledEl.checked = false;
        return;
      }
    }
    const body = {
      llm_enabled: enabled,
      llm_mask: maskEl ? maskEl.checked : true,
      llm_timeout: parseInt(timeoutEl ? timeoutEl.value : "60", 10) || 60,
    };
    try {
      await apiJson("/api/settings", "PATCH", body);
      toast(enabled ? "大模型辅助已开启" : "大模型辅助已关闭");
      await loadOverview();
      state.settings = await api("/api/settings");
      state.logs = (await api("/api/logs?limit=40")).logs || [];
      renderSettings();
    } catch (err) {
      toast(err.message, "err");
    }
  }

  async function testLlm() {
    try {
      const res = await withBusy("正在测试大模型连接（大模型输出会实时显示）…", () => apiJson("/api/ai/test", "POST", {}));
      if (res.ok) {
        openModal({
          title: "模型连接测试成功",
          body: `<div class="modal-note">模型：${esc(res.provider || "")} / ${esc(res.model || "")}，耗时 ${esc(res.elapsed)} 秒</div><pre class="code-box">${esc(res.text || "")}</pre>`,
          footer: `<button class="btn btn-primary" data-action="close-modal">关闭</button>`,
        });
      } else {
        openModal({
          title: "模型连接测试失败",
          body: `<div class="modal-warn">${esc(res.error || "未知错误")}</div>`,
          footer: `<button class="btn btn-primary" data-action="close-modal">关闭</button>`,
        });
      }
    } catch (err) {
      toast(err.message, "err");
    }
  }

  async function backupNow() {
    try {
      const res = await withBusy("正在备份数据库与原始文件…", () => apiJson("/api/backups", "POST", {}));
      toast(`备份完成：${res.backup.path || ""}`);
      await loadSettingsData();
      renderSettings();
    } catch (err) {
      toast(err.message, "err");
    }
  }

  async function verifyBackup(path) {
    try {
      const res = await apiJson("/api/backups/verify", "POST", { path });
      toast(res.ok ? "校验通过：备份完整" : `校验未通过：${(res.errors || []).slice(0, 2).join("；")}`, res.ok ? "ok" : "err");
    } catch (err) {
      toast(err.message, "err");
    }
  }

  async function restoreBackup(path) {
    const ok = await confirmDialog(
      "从备份恢复",
      `恢复会用该备份覆盖当前数据库、原始文书文件与规则/模板/词典。<br><br>恢复前系统会自动再备份一次当前数据，但当前未备份的改动将被替换。<br><div class="mono xs" style="margin-top:6px;">${esc(path)}</div>`,
      "确认恢复",
      true
    );
    if (!ok) return;
    try {
      const res = await withBusy("正在校验备份并恢复数据…", () => apiJson("/api/backups/restore", "POST", { path }));
      toast("恢复完成" + (res.result && res.result.auto_backup ? `；恢复前数据已备份到 ${res.result.auto_backup}` : ""));
      state.rules = null;
      state.templates = null;
      await loadOverview();
      await loadSettingsData();
      renderSettings();
    } catch (err) {
      toast(err.message, "err");
    }
  }

  // ------------------------------------------------------------------ 事件委托
  mainEl.addEventListener("click", async (e) => {
    const el = e.target.closest("[data-action]");
    if (!el || !mainEl.contains(el)) return;
    if (el.tagName === "A") e.preventDefault();
    const action = el.dataset.action;
    const id = parseInt(el.dataset.id, 10);
    try {
      if (action === "show-guide") {
        showGuideModal();
      } else if (action === "close-modal") {
        closeModal();
      } else if (action === "retry-route") {
        await handleRoute();
      } else if (action === "back-home") {
        navigate("#/workbench");
      } else if (action === "open-case") {
        closeModal();
        state.selectedDocId = null;
        state.pageIndex = 1;
        state.workspace = null;
        state.highlightIssueId = null;
        state.highlightBBox = null;
        navigate(`#/case/${id}`);
      } else if (action === "new-case") {
        openNewCaseModal();
      } else if (action === "open-import") {
        await openImportModal();
      } else if (action === "load-demo") {
        await loadDemo();
      } else if (action === "quick-proofread") {
        await quickProofread(id);
      } else if (action === "proofread-case") {
        await proofreadCase();
      } else if (action === "proofread-doc") {
        await proofreadCase(state.selectedDocId);
      } else if (action === "batch-proofread") {
        await batchProofread();
      } else if (action === "print-case") {
        openPrint([id]);
      } else if (action === "batch-print") {
        openPrint(Array.from(state.selectedCaseIds));
      } else if (action === "export-case") {
        exportCase(el.dataset.fmt || "xlsx");
      } else if (action === "apply-filters") {
        const input = document.getElementById("keywordInput");
        if (input) state.filters.keyword = input.value.trim();
        await loadCases();
        render();
      } else if (action === "select-doc") {
        if (id === state.selectedDocId) return;
        state.selectedDocId = id;
        state.pageIndex = 1;
        state.selectedBlockId = null;
        state.highlightBBox = null;
        state.highlightIssueId = null;
        showBusy("正在加载文书…");
        try {
          state.docDetail = await api(`/api/documents/${id}`);
        } finally {
          hideBusy();
        }
        render();
      } else if (action === "page-prev" || action === "page-next") {
        const pages = (state.docDetail && state.docDetail.pages) || [];
        const idx = pages.findIndex((p) => p.page_index === state.pageIndex);
        const next = pages[idx + (action === "page-next" ? 1 : -1)];
        if (next) {
          state.pageIndex = next.page_index;
          state.selectedBlockId = null;
          state.highlightBBox = null;
          render();
        }
      } else if (action === "select-block") {
        state.selectedBlockId = state.selectedBlockId === id ? null : id;
        render();
      } else if (action === "save-block") {
        await saveBlock(id);
      } else if (action === "tab") {
        state.rightTab = el.dataset.tab || "issues";
        render();
      } else if (action === "issue-filter") {
        state.issueFilter = el.dataset.value || "all";
        render();
      } else if (action === "locate-issue") {
        const issue = currentIssue(id);
        await locateItem(issue, issue ? issue.id : undefined);
      } else if (action === "issue-mark") {
        await markIssue(id, el.dataset.mark || "done");
      } else if (action === "issue-remark") {
        const issue = currentIssue(id);
        if (issue) openRemarkModal(issue);
      } else if (action === "issue-copy") {
        const issue = currentIssue(id);
        const text = issue ? issue.original_text || issue.description || "" : "";
        const ok = text ? await copyText(text) : false;
        toast(ok ? "已复制原文到剪贴板" : "复制失败，请手动选择文本", ok ? "ok" : "err");
      } else if (action === "locate-review") {
        const review = currentReview(id);
        await locateItem(review, review ? `r${review.id}` : undefined);
      } else if (action === "review-resolve") {
        const outcome = el.dataset.outcome || "verified";
        const review = currentReview(id);
        if (outcome === "corrected" && review) openReviewCorrectedModal(review);
        else await resolveReview(id, outcome);
      } else if (action === "check-record") {
        await recordCheck(el.dataset.ruleNo, el.dataset.status);
      } else if (action === "check-issue") {
        openCheckIssueModal(el.dataset.ruleNo);
      } else if (action === "edit-field") {
        const field = ((state.docDetail && state.docDetail.fields) || []).find((f) => f.id === id);
        if (field) openFieldModal(field);
      } else if (action === "confirm-field") {
        await confirmField(id);
      } else if (action === "edit-profile") {
        openProfileModal();
      } else if (action === "edit-case-info") {
        openCaseInfoModal();
      } else if (action === "add-manual-issue") {
        openManualIssueModal();
      } else if (action === "expected") {
        await expectedConfirm(parseInt(el.dataset.docTypeId, 10), el.dataset.status);
      } else if (action === "his-toggle") {
        await toggleHis(id, el.dataset.done === "1");
      } else if (action === "void-case") {
        if (!state.caseId) return;
        const ok = await confirmDialog("作废患者组", "作废后该患者组不再显示在列表中，原始文件与记录会保留，可在桌面版“管理 → 回收站与清理”中恢复。<br><br>确定要作废当前患者组吗？", "作废患者组", true);
        if (!ok) return;
        await apiJson(`/api/cases/${state.caseId}/void`, "POST", {});
        toast("患者组已作废");
        await loadOverview();
        state.workspace = null;
        navigate("#/workbench");
      } else if (action === "apply-rule-filter") {
        const input = document.getElementById("ruleKeywordInput");
        if (input) state.ruleKeyword = input.value.trim();
        renderRules();
      } else if (action === "save-print-settings") {
        await savePrintSettings();
      } else if (action === "save-llm-settings") {
        await saveLlmSettings();
      } else if (action === "test-llm") {
        await testLlm();
      } else if (action === "reload-ai-calls") {
        state.aiCalls = await api("/api/ai/calls?limit=500");
        renderAiCalls();
      } else if (action === "ai-call-detail") {
        await showAiCallDetail(id);
      } else if (action === "open-ai-logs") {
        navigate("#/ai");
      } else if (action === "backup-now") {
        await backupNow();
      } else if (action === "backup-verify") {
        await verifyBackup(el.dataset.path);
      } else if (action === "backup-restore") {
        await restoreBackup(el.dataset.path);
      }
    } catch (err) {
      toast(err.message, "err");
    }
  });

  mainEl.addEventListener("change", async (e) => {
    const el = e.target.closest("[data-change]");
    if (!el) return;
    const kind = el.dataset.change;
    try {
      if (kind === "case-select") {
        const id = parseInt(el.dataset.id, 10);
        if (el.checked) state.selectedCaseIds.add(id);
        else state.selectedCaseIds.delete(id);
        renderWorkbenchHome();
      } else if (kind === "filter-conclusion") {
        state.filters.conclusion = el.value;
        await loadCases();
        renderWorkbenchHome();
      } else if (kind === "filter-delivery") {
        state.filters.delivery = el.value;
        await loadCases();
        renderWorkbenchHome();
      } else if (kind === "filter-sort") {
        state.filters.sort = el.value;
        await loadCases();
        renderWorkbenchHome();
      } else if (kind === "doc-type") {
        const docId = parseInt(el.dataset.id, 10);
        await apiJson(`/api/documents/${docId}`, "PATCH", { doc_type_code: el.value || null });
        toast("文书类型已保存；请点击“校对当前文书”重新执行规则");
        await refreshCaseData({ overview: false });
      } else if (kind === "page-select") {
        state.pageIndex = parseInt(el.value, 10) || 1;
        state.selectedBlockId = null;
        state.highlightBBox = null;
        render();
      } else if (kind === "toggle-blocks") {
        state.showBlocks = el.checked;
        render();
      } else if (kind === "rule-tier") {
        state.ruleTier = el.value;
        renderRules();
      }
    } catch (err) {
      toast(err.message, "err");
    }
  });

  mainEl.addEventListener("keydown", async (e) => {
    if (e.key !== "Enter") return;
    const target = e.target;
    if (!target || !target.id) return;
    if (target.id === "keywordInput") {
      e.preventDefault();
      state.filters.keyword = target.value.trim();
      await loadCases();
      renderWorkbenchHome();
    } else if (target.id === "ruleKeywordInput") {
      e.preventDefault();
      state.ruleKeyword = target.value.trim();
      renderRules();
    }
  });

  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = btn.dataset.nav;
      navigate(target === "workbench" ? "#/workbench" : `#/${target}`);
    });
  });

  document.querySelector(".top-right").addEventListener("click", (e) => {
    const btn = e.target.closest('[data-action="show-guide"]');
    if (btn) showGuideModal();
  });

  modalRoot.addEventListener("click", (e) => {
    const btn = e.target.closest('[data-action="close-modal"]');
    if (btn) closeModal();
    const openCaseBtn = e.target.closest('[data-action="open-case"]');
    if (openCaseBtn) {
      const id = parseInt(openCaseBtn.dataset.id, 10);
      closeModal();
      state.selectedDocId = null;
      state.pageIndex = 1;
      state.workspace = null;
      navigate(`#/case/${id}`);
    }
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") closeModal();
  });

  window.addEventListener("hashchange", () => {
    handleRoute();
  });

  // ------------------------------------------------------------------ 启动
  (async function boot() {
    try {
      await loadOverview();
    } catch (err) {
      mainEl.innerHTML = `<div class="error-block"><div style="font-weight:700;margin-bottom:6px;">无法连接本地服务</div><div>${esc(err.message)}</div></div>`;
      return;
    }
    await handleRoute();
  })();
})();
