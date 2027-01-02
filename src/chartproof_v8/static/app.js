(function () {
  "use strict";

  const mainEl = document.getElementById("main");
  const toastEl = document.getElementById("toast");
  const modalRoot = document.getElementById("modalRoot");
  const busyEl = document.getElementById("busy");
  const busyText = document.getElementById("busyText");

  const DOC_TYPES = [
    ["TW", "电子体温单"], ["DC", "待产记录"], ["TZ", "生命体征记录单"], ["BZ", "危重护理记录单"],
    ["XT", "血糖记录单"], ["FM", "分娩记录"], ["CY", "催产引产记录"], ["XSE", "出生记录"],
    ["HC", "分娩安全核查记录"], ["CC", "产程记录"], ["YZ", "医嘱单"], ["HL", "护理记录单"],
  ];
  const DOC_NAMES = Object.fromEntries(DOC_TYPES);
  const SEV_CLASS = { "高": "sev-high", "中": "sev-mid", "低": "sev-low" };
  const SEV_BADGE = { "高": "badge-danger", "中": "badge-warn", "低": "badge-info" };
  const FINDING_STATUS = { pending: "待确认", accepted: "已确认问题", dismissed: "已忽略（误报）" };
  const FB_STATUS = { pending: "待处理", processed: "已处理", dismissed: "已忽略" };
  const FB_TYPES = ["误报", "漏检", "判定不准", "规则缺失", "其他"];
  const CASE_PAGE_SIZE = { list: 15, card: 24 };

  const state = {
    view: "cases",
    caseId: null,
    overview: null,
    cases: [],
    caseView: (function () { try { return localStorage.getItem("v8.caseView") === "list" ? "list" : "card"; } catch (e) { return "card"; } })(),
    casePage: 1,
    caseKeyword: "",
    caseFilter: "all",
    lastAuditBanner: null,
    caseData: null,
    selectedDocId: null,
    pageIndex: 1,
    pageDetail: null,
    imageStamp: 0,
    zoom: 100,
    focusDoc: false,
    fullscreen: false,
    highlightFindingId: null,
    findingFilter: "all",
    docFindingFilter: "all",
    findingFolds: new Map(),
    rcCases: [],
    rcCaseIds: [],
    rcNurses: [],
    rcStatuses: { accepted: true, pending: false, dismissed: false },
    rcExportTab: "unexported",
    rcUnexportedOnly: true,
    rcMarkingExport: false,
    rcKeyword: "",
    rcCaseView: (function () { try { return localStorage.getItem("v8.rcCaseView") === "card" ? "card" : "list"; } catch (e) { return "list"; } })(),
    rcPreview: null,
    feedback: [],
    feedbackFilter: "",
    skills: [],
    skillsTotal: 0,
    skillsDocType: "",
    skillsEnabled: "",
    kb: [],
    kbTotal: 0,
    kbKeyword: "",
    kbDocType: "",
    kbEnabled: "",
    kbPage: 1,
    kbPageSize: 25,
    llmCalls: null,
    settings: null,
    aiBaselineSeq: 0,
    busyCancellable: false,
    busyQueued: false,
    stopBatch: false,
    currentAuditTaskId: null,
    busyBatch: false,
  };
  let aiLiveTimer = null;
  let routeSeq = 0;
  let caseLoadSeq = 0;
  let pageLoadSeq = 0;
  let modalEditor = null;
  let pendingNotice = null;
  // 反馈可能含病例信息，只在本页内存中临时保留，不写浏览器存储。
  const feedbackDrafts = new Map();
  let confirmCloseCallback = null;
  const toastQueue = [];

  // ------------------------------------------------------------------ 工具
  function genTaskId() {
    try {
      if (window.crypto && typeof window.crypto.randomUUID === "function") return window.crypto.randomUUID();
    } catch (e) { /* ignore */ }
    return `task-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
  }
  function esc(v) {
    return String(v === null || v === undefined ? "" : v).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }
  function fmtTime(v) {
    if (!v) return "—";
    return String(v).replace("T", " ").slice(0, 19);
  }
  function fmtShortTime(v) {
    if (!v) return "";
    const s = String(v).replace("T", " ");
    return s.length >= 16 ? s.slice(5, 16) : s.slice(0, 16);
  }
  function localNowIso() {
    const d = new Date();
    const pad = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  }
  function icon(name, size = 18) {
    return `<svg class="ui-icon" aria-hidden="true" width="${size}" height="${size}" viewBox="0 0 24 24"><use href="/static/icons.svg#${name}"></use></svg>`;
  }
  function fmtDate(v) {
    if (!v) return "—";
    return String(v).slice(0, 10);
  }
  function normalize(s) {
    // 与后端 evidence.py normalize_quote 保持一致：统一日历日期格式、保留小数点为 ·，防止 36.5 变成 365 或相邻数字粘连
    return String(s || "")
      .replace(/【D(-?\d+)_\d+】/g, "【D$1】")
      .replace(/(?<!\d)((?:19|20)\d{2}[-/.年]\d{1,2}[-/.月]\d{2})(?=\d{2}[:：]\d{2}(?!\d))/g, "$1 ")
      .replace(/(?<!\d)((?:19|20)\d{2})[-/.年](\d{1,2})[-/.月](\d{1,2})日?(?!\d)/g, (m, y, mo, d) => {
        const mi = parseInt(mo, 10);
        const di = parseInt(d, 10);
        return mi >= 1 && mi <= 12 && di >= 1 && di <= 31
          ? `${y}-${String(mi).padStart(2, "0")}-${String(di).padStart(2, "0")}`
          : m;
      })
      .replace(/【([^】\n]{1,80})】/g, "¦$1¦")
      .replace(/(?<=\d)\.(?=\d)/g, "·")
      .replace(/(?<=\d)[\s|｜，,、;；]+(?=\d)/g, "¦")
      .replace(/[\s，。；：、（）()【】\[\],.;:!?！？"'“”‘’|｜]/g, "");
  }
  function toast(msg, type) {
    const text = String(msg || "").trim();
    if (!text) return;
    if (toast._showing && toast._current === text && !toastEl.classList.contains("hidden")) return;
    toastQueue.push({ text, type: type || "" });
    if (!toast._showing) showNextToast();
  }
  function showNextToast() {
    const item = toastQueue.shift();
    if (!item) {
      toast._showing = false;
      toast._current = "";
      return;
    }
    toast._showing = true;
    toast._current = item.text;
    toastEl.textContent = item.text;
    document.getElementById("announcer").textContent = item.text;
    toastEl.className = "toast" + (item.type === "err" ? " err" : "");
    clearTimeout(toast._timer);
    toast._timer = setTimeout(() => {
      toastEl.classList.add("hidden");
      toast._current = "";
      toast._showing = false;
      if (toastQueue.length) setTimeout(showNextToast, 180);
    }, item.type === "err" ? 8000 : 3800);
  }
  function showErrorModal(title, message) {
    openModal({
      notice: true,
      title: title || "操作失败",
      body: `<div class="modal-warn" style="white-space:pre-wrap;">${esc(String(message || "未知错误"))}</div><div class="muted xs">错误明细已写入数据目录 logs/v8.log，可在“模型日志与设置”页底部查看最近运行日志。</div>`,
      footer: `<button class="btn btn-primary" data-action="close-modal">知道了</button>`,
    });
  }
  function showNoticeModal(title, lines, kind) {
    const list = (lines || []).filter(Boolean);
    if (!list.length) return;
    const cls = kind === "err" ? "modal-warn" : "modal-note";
    openModal({
      notice: true,
      title: title || "提示",
      body: `<div class="${cls}" style="white-space:pre-wrap;line-height:1.7;">${list.map((x) => esc(String(x))).join("\n")}</div>`,
      footer: `<button class="btn btn-primary" data-action="close-modal">知道了</button>`,
    });
  }
  function resetBusyProgress() {
    const box = document.getElementById("busyProgress");
    if (!box) return;
    box.classList.add("hidden");
    box.classList.remove("indeterminate");
    box.removeAttribute("aria-valuenow");
    box.removeAttribute("aria-valuetext");
    const fill = document.getElementById("busyProgressFill");
    if (fill) fill.style.width = "0%";
    const label = document.getElementById("busyProgressText");
    if (label) label.textContent = "";
  }
  function updateBusyProgress(progress) {
    const box = document.getElementById("busyProgress");
    const fill = document.getElementById("busyProgressFill");
    const label = document.getElementById("busyProgressText");
    if (!box || !fill || !label) return;
    if (!progress || typeof progress !== "object") {
      resetBusyProgress();
      return;
    }
    const stage = String(progress.stage || "");
    const currentRaw = Number(progress.current ?? progress.index ?? progress.batch_index ?? 0);
    const totalRaw = Number(progress.total ?? progress.batch_total ?? 0);
    const current = Number.isFinite(currentRaw) ? currentRaw : 0;
    const total = Number.isFinite(totalRaw) ? totalRaw : 0;
    const queued = progress.queued === true || String(progress.state || "") === "queued";
    const clamp = (value) => Math.max(0, Math.min(total, value));
    let text = "";
    let pct = null;
    if (stage === "import" && total > 0) {
      const index = Number(progress.index ?? progress.current ?? 0);
      const safeIndex = Number.isFinite(index) ? Math.max(0, Math.min(total, index)) : 0;
      const processedRaw = Number(progress.processed);
      const processed = Number.isFinite(processedRaw) ? clamp(processedRaw) : Math.max(0, safeIndex - 1);
      pct = Math.round((processed / total) * 100);
      const phase = String(progress.phase || "");
      if (safeIndex <= 0) {
        text = progress.message || `准备解析 ${total} 份 PDF（已解析 0/${total}，0%）`;
      } else if (phase === "parsed" && processed >= total) {
        text = `已解析 ${processed}/${total} 份 PDF（${pct}%）`;
      } else {
        text = `正在处理第 ${Math.max(1, safeIndex)}/${total} 份 PDF（已解析 ${processed}/${total}，${pct}%）`;
      }
    } else if (stage === "audit" && total > 0) {
      const index = Math.max(1, Math.min(total, current || 1));
      const success = Math.max(0, Number(progress.batch_success || 0));
      const skipped = Math.max(0, Number(progress.batch_skipped || 0));
      const failed = Math.max(0, Number(progress.batch_failed || 0));
      const processedRaw = Number(progress.batch_processed);
      const processed = Number.isFinite(processedRaw) ? clamp(processedRaw) : Math.max(0, index - 1);
      pct = Math.round((processed / total) * 100);
      const counts = [`成功 ${success}`, `跳过 ${skipped}`];
      if (failed > 0) counts.push(`失败 ${failed}`);
      if (queued) {
        text = `审核队列：第 ${index}/${total} 个病例（已排队等待，尚未开始；已处理 ${processed}/${total}）`;
      } else {
        text = `审核队列：第 ${index}/${total} 个病例（${counts.join("，")}，已处理 ${processed}/${total}，${pct}%）`;
      }
    } else if (stage === "audit") {
      if (queued) {
        text = progress.message || "已进入审核队列，等待前一个审核完成…";
        pct = null;
      } else {
        text = "AI 审核中…";
      }
    } else if (total > 0) {
      const done = Math.max(0, Math.min(total, current));
      pct = Math.round((done / total) * 100);
      text = `处理进度 ${done}/${total}（${pct}%）`;
    } else {
      resetBusyProgress();
      return;
    }
    box.classList.remove("hidden");
    box.classList.toggle("indeterminate", pct === null);
    if (pct === null) {
      fill.style.width = "100%";
      box.removeAttribute("aria-valuenow");
    } else {
      fill.style.width = `${pct}%`;
      box.setAttribute("aria-valuenow", String(pct));
    }
    box.setAttribute("aria-valuetext", text);
    label.textContent = text;
  }
  // 当前窗口只有一张进度卡。批审期间可以切页和编辑，但不能让另一项操作接管它。
  const batchConflict = "批量导入或审核进行中，请在结束或停止后再操作";
  const batchControls = [
    "#homePdfUpload", "#pdfUpload", "#fbDraftBtn", "#uploadAuditNow",
    ...["audit-case", "audit-doc", "upload-pdf", "test-llm", "rc-export-one", "rc-export-all", "rc-export-combined"]
      .map((action) => `[data-action="${action}"]`),
  ].join(",");
  function syncBatchControls() {
    // 只恢复由批审禁用的按钮，不能解锁手动模式的 AI 按钮或未确认责任人的导出。
    document.querySelectorAll(batchControls).forEach((el) => {
      if (state.busyBatch && !el.disabled) {
        el.dataset.batchTitle = el.title;
        el.title = batchConflict;
        el.disabled = true;
      } else if (!state.busyBatch && el.dataset.batchTitle !== undefined) {
        el.title = el.dataset.batchTitle;
        delete el.dataset.batchTitle;
        el.disabled = false;
      }
    });
    const preview = document.getElementById("rcPreviewBtn");
    if (preview) {
      preview.disabled = state.busyBatch || !state.rcCaseIds.length;
      preview.title = state.busyBatch ? batchConflict : "";
    }
    const zone = document.getElementById("uploadZone");
    if (zone) {
      zone.classList.toggle("batch-disabled", state.busyBatch);
      zone.title = state.busyBatch ? batchConflict : "";
    }
  }
  function showBusy(text, options) {
    // 拖放、快捷操作或异步加载返回后仍需检查，必须早于修改任务号、停止标记和轮询。
    if (!busyEl.classList.contains("hidden")) throw new Error(state.busyBatch ? batchConflict : "请等待当前任务完成");
    busyText.textContent = text || "处理中…";
    resetBusyProgress();
    busyEl.classList.toggle("batch", !!(options && options.batch));
    busyEl.classList.remove("hidden");
  }
  function hideBusy() {
    resetBusyProgress();
    busyEl.classList.add("hidden");
    busyEl.classList.remove("batch");
  }
  function badge(text, cls) {
    return `<span class="badge ${cls || "badge-muted"}">${esc(text)}</span>`;
  }
  function docTypeName(code) {
    if (!code || String(code).toUpperCase() === "UNK") return "未分类";
    return DOC_NAMES[code] || code;
  }
  function docTypeOptions(selected, includeEmpty) {
    const opts = includeEmpty ? ['<option value="">（未分类）</option>'] : [];
    DOC_TYPES.forEach(([code, name]) => {
      opts.push(`<option value="${code}" ${String(selected || "").toUpperCase() === code ? "selected" : ""}>${esc(name)}（${code}）</option>`);
    });
    return opts.join("");
  }
  // 卡片颜色规则：红=存在待确认的高风险问题；绿=已全审且问题均已确认/忽略（或无问题）无需处理；
  // 橙=仍有待确认问题但暂无高风险；灰=未审核/未覆盖全部文书且无待确认问题。
  function caseRisk(c) {
    const total = Number(c.findings_total || 0);
    const pending = Number(c.findings_pending || 0);
    const highPending = Number(c.findings_high_pending || 0);
    const coverage = c.audit_coverage || "none";
    // 高风险待确认数量与全量覆盖状态分开判断：即使目标病例从未审核或仅部分审核，
    // 只要存在待确认高严重度问题，工作台高风险统计与筛选都必须能找到它。
    if (pending > 0 && highPending > 0) {
      return { key: "high", label: "高风险", desc: `存在 ${highPending} 条待确认的高严重度问题`, coverage, count: highPending };
    }
    if (!c.last_audit_at || coverage === "none") {
      if (pending > 0) {
        return { key: "low", label: "待确认", desc: `仍有 ${pending} 条待确认问题；尚未完成全量审核`, coverage, count: pending };
      }
      return { key: "unreviewed", label: "未审核", desc: "尚未完成 AI 分析" };
    }
    if (coverage !== "full") {
      const changed = coverage === "changed";
      const desc = changed ? "病例或文书有变化，请重新全量审核" : "尚未覆盖全部文书和页面，请全量审核并核对无文字层页";
      // 尚未全量覆盖但已有待确认问题：卡片用橙色提示仍需处理，同时保留覆盖状态提示。
      if (pending > 0) return { key: "low", label: "待确认", desc: `仍有 ${pending} 条待确认问题；${desc}`, coverage, count: pending };
      return { key: "unreviewed", label: changed ? "变更待审" : "部分审核", desc, coverage };
    }
    if (pending === 0 && total > 0) return { key: "done", label: "已处理", desc: "所有问题均已确认或已忽略，无需再处理", coverage };
    if (pending === 0) return { key: "done", label: "无问题", desc: "AI 分析未发现问题，无需处理", coverage };
    return { key: "low", label: "待确认", desc: `有 ${pending} 条非高严重度问题待确认`, coverage, count: pending };
  }
  function riskTag(risk) {
    let extra = "";
    if (risk.coverage && risk.coverage !== "full") {
      const coverageLabel = risk.coverage === "changed" ? "变更待审" : risk.coverage === "none" ? "未审核" : "部分审核";
      if (coverageLabel !== risk.label) extra = `<span class="case-coverage">${coverageLabel}</span>`;
    }
    const symbol = { high: "high", low: "alert", done: "check", unreviewed: "clock" }[risk.key];
    return `<span class="risk-tag" title="${esc(risk.desc)}">${symbol ? icon(symbol, 13) : ""}${esc(risk.label)}${risk.count ? ` ${risk.count} 条` : ""}</span>${extra}`;
  }
  function caseAuditBadge(c) {
    const pending = c.findings_pending || 0;
    if (pending) return badge(`待确认 ${pending}`, "badge-warn");
    if (c.last_audit_status === "no_text") return badge("无有效文字层，未审", "badge-warn");
    if (c.last_audit_status === "failed") return badge("上次审核失败", "badge-danger");
    if (c.last_audit_status === "cancelled") return badge("上次审核已取消", "badge-muted");
    if (!c.last_audit_at || c.audit_coverage === "none") return badge("尚未审核", "badge-muted");
    if (c.audit_coverage !== "full") return badge(c.audit_coverage === "changed" ? "变更待审" : "部分审核", "badge-warn");
    return badge("无待确认", "badge-ok");
  }
  function isCrossFinding(f) {
    return String(f.category || "") === "跨文书矛盾" || !f.document_id;
  }

  // 同一跨文书关联文书可能重复列同一页（旧数据尤其常见），展示/切换时按“文书+页码”去重；
  // 同一文书的不同页（如第 1 页与第 2 页）必须全部保留，不能只留第一页。
  function uniqueRelatedDocs(f) {
    const byKey = new Map();
    for (const d of (f && Array.isArray(f.related_docs) ? f.related_docs : [])) {
      if (!d) continue;
      const pageKey = d.page == null || d.page === "" ? "" : String(d.page);
      const key = d.document_id != null ? `id:${d.document_id}:${pageKey}` : `title:${d.title || ""}:${pageKey}`;
      if (!byKey.has(key)) byKey.set(key, d);
    }
    const values = Array.from(byKey.values());
    const pagedDocs = new Set(values.filter((d) => d.page != null && d.page !== "").map((d) => (d.document_id != null ? `id:${d.document_id}` : `title:${d.title || ""}`)));
    return values.filter((d) => (d.page != null && d.page !== "") || !pagedDocs.has(d.document_id != null ? `id:${d.document_id}` : `title:${d.title || ""}`));
  }

  async function api(path, options) {
    const res = await fetch(path, options || {});
    const ct = res.headers.get("content-type") || "";
    let data = null;
    if (ct.includes("application/json")) data = await res.json().catch(() => null);
    if (!res.ok) throw new Error((data && data.error) || `请求失败（${res.status}）`);
    return data;
  }
  function apiJson(path, method, body) {
    return api(path, { method: method || "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
  }
  async function downloadBinary(path, body, fallbackName) {
    const res = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
    if (!res.ok) {
      let message = `请求失败（${res.status}）`;
      try {
        const data = await res.json();
        if (data && data.error) message = data.error;
      } catch (e) { /* ignore */ }
      throw Object.assign(new Error(message), { status: res.status });
    }
    const blob = await res.blob();
    let name = fallbackName || "download";
    const cd = res.headers.get("Content-Disposition") || "";
    const m = /filename\*\s*=\s*UTF-8''([^;]+)/i.exec(cd);
    if (m) {
      try { name = decodeURIComponent(m[1]); } catch (e) { /* ignore */ }
    }
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = name;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 60000);
    return name;
  }

  // ------------------------------------------------------------------ 弹窗
  function editorValues(mask) {
    const fields = mask.querySelectorAll("input[id], textarea[id], select[id]");
    return Object.fromEntries(Array.from(fields, (el) => [el.id, el.type === "checkbox" ? el.checked : el.value]));
  }
  function hasModalEdits(baseline = modalEditor?.initial) {
    if (!modalEditor) return false;
    return Object.entries(editorValues(modalEditor.mask)).some(([key, value]) => baseline[key] !== value);
  }
  async function requestCloseModal() {
    if (confirmCloseCallback || modalEditor?.mask.inert || (!state.busyBatch && !busyEl.classList.contains("hidden"))) return;
    const editor = modalEditor;
    const stored = feedbackDrafts.get(editor?.draftId);
    // 只查看已暂存的内容时直接关闭；AI 替换仍需与空表单对照，不能覆盖暂存稿。
    if (stored && !hasModalEdits(stored.values)) { closeModal(); return; }
    if (hasModalEdits()) {
      const ok = editor.draftId
        ? await confirmDialog("暂存未保存的草稿？", "暂存后可在此标签页重新打开该反馈继续编辑。刷新或关闭标签页会清除草稿。", "暂存并关闭")
        : await confirmDialog("放弃未保存的修改？", "关闭后，本次修改将丢失。取消可继续编辑。", "放弃修改", true);
      if (!ok || editor !== modalEditor) return;
      if (editor.draftId) feedbackDrafts.set(editor.draftId, {
        values: editorValues(editor.mask), autoFields: [...editor.autoFields],
      });
    } else if (stored) {
      if (!await confirmDialog("清除暂存草稿？", "表单已清空，关闭后将删除之前暂存的内容。", "清除并关闭", true)) return;
      feedbackDrafts.delete(editor.draftId);
    }
    closeModal();
  }
  function flushNotice() {
    if (pendingNotice && !modalRoot.firstElementChild) {
      const notice = pendingNotice;
      pendingNotice = null;
      openModal(notice);
    }
  }
  function _runConfirmCloseCallback() {
    const cb = confirmCloseCallback;
    confirmCloseCallback = null;
    if (cb) {
      try { cb(); } catch (e) { /* ignore */ }
    }
  }
  function dialogControls(mask) {
    return [...mask.querySelectorAll('button, input, select, textarea, a[href], summary, [tabindex]')]
      .filter((el) => !el.disabled && el.tabIndex >= 0 && el.getClientRects().length && !el.closest("[inert]"));
  }
  function closeConfirmModal() {
    const mask = modalRoot.querySelector("[data-confirm-mask]");
    if (mask) {
      mask.remove();
      const editor = modalRoot.querySelector("[data-modal-mask]");
      if (editor) editor.inert = false;
      if (mask.returnFocus?.isConnected) mask.returnFocus.focus({ preventScroll: true });
    }
    _runConfirmCloseCallback();
    if (pendingNotice) queueMicrotask(flushNotice);
  }
  function openModal(opts) {
    // 批审可能在编辑或确认时完成；先保留用户正在操作的弹窗。
    if (opts.notice && modalRoot.firstElementChild) { pendingNotice = opts; return; }
    if (modalEditor) return;
    // 打开新的基础弹窗前先关闭旧的基础弹窗与嵌套确认框
    closeConfirmModal();
    const returnFocus = modalRoot.querySelector("[data-modal-mask]")?.returnFocus || document.activeElement;
    const wide = opts.wide ? " modal-wide" : "";
    modalRoot.innerHTML = `
      <div class="modal-mask" data-modal-mask>
        <div class="modal${wide}" role="dialog" aria-modal="true" aria-labelledby="dialogTitle">
          <div class="modal-head"><h3 id="dialogTitle">${esc(opts.title)}</h3><button class="modal-close" data-action="close-modal" aria-label="关闭">×</button></div>
          <div class="modal-body">${opts.body || ""}</div>
          ${opts.footer ? `<div class="modal-foot">${opts.footer}</div>` : ""}
        </div>
      </div>`;
    const mask = modalRoot.querySelector("[data-modal-mask]");
    mask.returnFocus = returnFocus;
    mask.querySelectorAll(".field > label:not([for])").forEach((label) => {
      const control = label.parentElement.querySelector("input[id], select[id], textarea[id]");
      if (control) label.htmlFor = control.id;
    });
    const initial = editorValues(mask);
    if (Object.keys(initial).length) modalEditor = { mask, initial, draftId: opts.draftId };
    if (opts.draftId && feedbackDrafts.has(opts.draftId)) {
      for (const [id, value] of Object.entries(feedbackDrafts.get(opts.draftId).values)) mask.querySelector(`#${id}`).value = value;
    }
    mask.addEventListener("mousedown", (e) => {
      if (e.target === mask) requestCloseModal();
    });
    if (opts.onMount) opts.onMount(mask);
    if (mask.isConnected && !mask.contains(document.activeElement)) {
      const controls = dialogControls(mask);
      (controls.find((el) => el.matches("input, textarea, select")) || controls[0])?.focus({ preventScroll: true });
    }
    if (state.busyBatch) syncBatchControls();
  }
  // 用户关闭走 requestCloseModal；保存成功后可直接关闭原表单。
  function closeModal(mask) {
    if (mask && !mask.isConnected) return;
    closeConfirmModal();
    const returnFocus = modalRoot.querySelector("[data-modal-mask]")?.returnFocus;
    modalEditor = null;
    modalRoot.innerHTML = "";
    if (returnFocus?.isConnected) returnFocus.focus({ preventScroll: true });
    flushNotice();
  }
  async function saveEditor(mask, save) {
    // 保存期间不能再次提交或输入新内容；失败时原表单仍然可编辑。
    mask.inert = true;
    try {
      const result = await save();
      closeModal(mask);
      return result;
    } finally {
      mask.inert = false;
    }
  }
  function confirmDialog(title, messageHtml, okLabel, danger) {
    // 独立叠加在当前编辑弹窗上方，取消确认时仅移除确认层，绝不销毁底层的编辑表单/AI 草稿
    closeConfirmModal();
    return new Promise((resolve) => {
      let settled = false;
      const finish = (val) => {
        if (settled) return;
        settled = true;
        resolve(val);
      };
      confirmCloseCallback = () => finish(false);
      const holder = document.createElement("div");
      holder.innerHTML = `
        <div class="modal-mask modal-confirm-mask" data-confirm-mask>
          <div class="modal" role="alertdialog" aria-modal="true" aria-labelledby="confirmTitle" aria-describedby="confirmBody">
            <div class="modal-head"><h3 id="confirmTitle">${esc(title)}</h3><button class="modal-close" data-action="close-confirm" aria-label="关闭">×</button></div>
            <div class="modal-body" id="confirmBody"><div class="${danger ? "modal-warn" : "modal-note"}">${messageHtml}</div></div>
            <div class="modal-foot"><button class="btn" id="cfmNo">取消</button><button class="btn ${danger ? "btn-danger" : "btn-primary"}" id="cfmYes">${esc(okLabel || "确定")}</button></div>
          </div>
        </div>`;
      const mask = holder.firstElementChild;
      mask.returnFocus = document.activeElement;
      const editor = modalRoot.querySelector("[data-modal-mask]");
      if (editor) editor.inert = true;
      modalRoot.appendChild(mask);
      mask.addEventListener("mousedown", (e) => {
        if (e.target === mask) closeConfirmModal();
      });
      mask.querySelector("#cfmNo").addEventListener("click", () => { finish(false); closeConfirmModal(); });
      mask.querySelector("#cfmYes").addEventListener("click", () => { finish(true); closeConfirmModal(); });
      const focusBtn = mask.querySelector(danger ? "#cfmNo" : "#cfmYes");
      if (focusBtn) focusBtn.focus();
    });
  }

  // ------------------------------------------------------------------ 大模型实时流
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
    const statusText = item.status === "running" ? "分析中" : item.status === "ok" ? "已完成" : item.status === "cancelled" ? "已取消" : "调用失败";
    const modelText = `${item.provider ? item.provider + " / " : ""}${item.model || "等待分配模型…"}`;
    meta.textContent = `大模型${statusText}：${item.label || item.call_type || ""} ｜ 模型 ${modelText}${item.error ? " ｜ " + item.error : ""}`;
    pre.textContent = item.text || (item.status === "running" ? "已发送请求，等待模型返回…" : "（无输出内容）");
    pre.scrollTop = pre.scrollHeight;
  }
  // 只展示当前窗口自己的审核任务（或非审核阶段的全局导入进度），
  // 避免另一个标签页正在审核时，本窗口排队任务把别人的进度显示成自己的并误取消对方。
  function busyProgressFor(snap) {
    const tasks = Array.isArray(snap && snap.tasks) ? snap.tasks : [];
    const ownId = state.currentAuditTaskId;
    if (ownId) {
      const own = tasks.find((t) => t && t.task_id === ownId);
      if (own) {
        const taskState = String(own.state || "");
        if (taskState === "queued") return { ...own, queued: true };
        if (taskState === "running") return own;
        return null;
      }
      const prog = snap && snap.progress;
      if (prog && prog.task_id === ownId) return prog;
      return null;
    }
    const prog = snap && snap.progress;
    if (!prog) return null;
    if (String(prog.stage || "") === "audit") return null;
    return prog;
  }
  function applyBusyProgress(prog) {
    if (!prog || typeof prog !== "object") return;
    const stage = String(prog.stage || "");
    const taskState = String(prog.state || "");
    const queued = prog.queued === true || taskState === "queued";
    // 取消按钮的动作以最新任务状态为准，不从按钮文案反推
    state.busyQueued = queued;
    if (taskState === "running" && prog.cancel_requested) busyText.textContent = "正在取消审核…";
    else if (prog.message) busyText.textContent = prog.message;
    updateBusyProgress(prog);
    const cancelBtn = document.getElementById("busyCancel");
    const cancelAllBtn = document.getElementById("busyCancelAll");
    const isAudit = stage === "audit";
    const running = isAudit && !queued && (taskState === "running" || !taskState);
    const cancellable = typeof prog.cancellable === "boolean" ? prog.cancellable : (state.busyCancellable && running);
    if (cancelBtn && state.busyCancellable) {
      cancelBtn.classList.toggle("hidden", !cancellable);
      cancelBtn.textContent = queued ? "取消排队" : (state.busyBatch ? "跳过当前病例" : "取消审核");
    }
    if (cancelAllBtn && state.busyCancellable) {
      const showAll = state.busyBatch && Number(prog.batch_total || 0) > 1;
      cancelAllBtn.classList.toggle("hidden", !showAll);
    }
  }
  async function pollAiLive() {
    try {
      const snap = await api("/api/live");
      if (!busyEl.classList.contains("hidden")) {
        const prog = busyProgressFor(snap);
        if (prog) applyBusyProgress(prog);
        renderAiLive(snap);
      }
    } catch (e) { /* ignore */ }
  }
  function startAiLivePolling() {
    if (aiLiveTimer) return;
    aiLiveTimer = setInterval(pollAiLive, 500);
  }
  function stopAiLivePolling() {
    if (aiLiveTimer) { clearInterval(aiLiveTimer); aiLiveTimer = null; }
  }
  async function withBusy(text, fn, opts) {
    const options = opts || {};
    showBusy(text, options);
    state.currentAuditTaskId = options.taskId || null;
    state.busyCancellable = !!options.cancellable;
    state.busyBatch = !!options.batch;
    if (state.busyBatch) syncBatchControls();
    state.busyQueued = false;
    state.stopBatch = false;
    const cancelBtn = document.getElementById("busyCancel");
    const cancelAllBtn = document.getElementById("busyCancelAll");
    if (cancelBtn) {
      // 仅在服务端进入可取消的审核阶段（progress.cancellable/task.cancellable=true）后显示，导入解析阶段不显示
      cancelBtn.classList.add("hidden");
      cancelBtn.disabled = false;
      cancelBtn.textContent = options.batch ? "跳过当前病例" : "取消审核";
      cancelBtn.onclick = async () => {
        if (!state.busyCancellable || state.stopBatch || !state.currentAuditTaskId) return;
        cancelBtn.disabled = true;
        const taskId = state.currentAuditTaskId;
        const queued = state.busyQueued;
        busyText.textContent = queued ? "正在取消排队中的审核…" : (options.batch ? "正在跳过当前病例…" : "正在取消审核…");
        try { await apiJson("/api/audit/cancel", "POST", { task_id: taskId }); }
        catch (e) {
          if (state.currentAuditTaskId === taskId && !state.stopBatch) cancelBtn.disabled = false;
          toast("取消请求失败，请重试", "err");
        }
      };
    }
    if (cancelAllBtn) {
      cancelAllBtn.classList.add("hidden");
      cancelAllBtn.disabled = false;
      cancelAllBtn.onclick = async () => {
        if (!state.busyBatch || state.stopBatch) return;
        state.stopBatch = true;
        cancelAllBtn.disabled = true;
        if (cancelBtn) cancelBtn.disabled = true;
        const taskId = state.currentAuditTaskId;
        busyText.textContent = "正在停止全部剩余审核…";
        if (!taskId) return;
        try { await apiJson("/api/audit/cancel", "POST", { task_id: taskId }); }
        catch (e) { toast("未能取消当前病例，已停止提交后续病例", "err"); }
      };
    }
    await new Promise((r) => setTimeout(r, 40));
    try {
      const live = await api("/api/live");
      state.aiBaselineSeq = live.seq || 0;
      const liveProg = busyProgressFor(live);
      if (liveProg) applyBusyProgress(liveProg);
      renderAiLive(live);
    } catch (e) { state.aiBaselineSeq = 0; }
    startAiLivePolling();
    try {
      return await fn();
    } finally {
      stopAiLivePolling();
      state.busyCancellable = false;
      state.busyBatch = false;
      if (options.batch) syncBatchControls();
      state.busyQueued = false;
      state.currentAuditTaskId = null;
      if (cancelBtn) {
        cancelBtn.classList.add("hidden");
        cancelBtn.onclick = null;
      }
      if (cancelAllBtn) {
        cancelAllBtn.classList.add("hidden");
        cancelAllBtn.onclick = null;
      }
      state.stopBatch = false;
      const box = document.getElementById("aiLiveBox");
      if (box) box.classList.add("hidden");
      hideBusy();
    }
  }

  // ------------------------------------------------------------------ 路由
  function parseHash() {
    const raw = location.hash.replace(/^#\/?/, "");
    const [pathPart, queryPart] = raw.split("?");
    const params = new URLSearchParams(queryPart || "");
    const parts = (pathPart || "").split("/").filter(Boolean);
    if (parts[0] === "case" && parts[1]) {
      return {
        view: "case",
        caseId: parseInt(parts[1], 10) || null,
        docId: parseInt(params.get("doc") || "", 10) || null,
        page: parseInt(params.get("page") || "", 10) || null,
        findingId: parseInt(params.get("finding") || "", 10) || null,
      };
    }
    const views = ["cases", "rectification", "feedback", "skills", "kb", "llm"];
    return { view: views.includes(parts[0]) ? parts[0] : "cases", caseId: null };
  }
  function navigate(hash) {
    if (location.hash === hash) handleRoute();
    else location.hash = hash;
  }
  async function loadOverview() {
    state.overview = await api("/api/overview");
    const feedbackCount = document.getElementById("navFeedback");
    feedbackCount.textContent = state.overview.feedback_pending || "";
    feedbackCount.classList.toggle("hidden", !state.overview.feedback_pending);
    const now = new Date();
    const today = `${now.toLocaleDateString("zh-CN", { dateStyle: "long" })}　${now.toLocaleDateString("zh-CN", { weekday: "long" })}`;
    document.getElementById("workDate").innerHTML = `${icon("calendar", 16)}${esc(today)}`;
    const mode = document.getElementById("modePill");
    if (mode) {
      const o = state.overview || {};
      if (!o.llm_enabled) {
        mode.textContent = "大模型未开启";
        mode.className = "pill pill-muted";
      } else if (o.llm_configured === false) {
        mode.textContent = "未填写 API Key";
        mode.className = "pill pill-warn";
      } else {
        mode.textContent = "大模型已开启";
        mode.className = "pill pill-ok";
      }
      mode.title = [o.llm_status, "打开模型日志与设置"].filter(Boolean).join(" · ");
      mode.ariaLabel = `${mode.textContent}，打开模型日志与设置`;
    }
  }
  async function handleRoute() {
    const seq = ++routeSeq;
    ++caseLoadSeq;
    ++pageLoadSeq;
    const route = parseHash();
    const prevView = state.view;
    const prevCaseId = state.caseId;
    state.view = route.view;
    state.caseId = route.caseId;
    mainEl.classList.toggle("case-detail-page", state.view === "case");
    if (route.view !== "case" || route.caseId !== prevCaseId || prevView !== "case") {
      state.fullscreen = false;
      state.focusDoc = false;
      state.zoom = 100;
      document.body.style.overflow = "";
      state.findingFilter = "all";
      state.docFindingFilter = "all";
      state.findingFolds.clear();
      state.lastAuditBanner = null;
    }
    if (route.view === "case" && (route.docId || route.findingId)) {
      if (route.docId) state.selectedDocId = route.docId;
      if (route.page) state.pageIndex = route.page;
      if (route.findingId) state.highlightFindingId = route.findingId;
    }
    document.querySelectorAll(".nav-item").forEach((btn) => {
      const active = btn.dataset.nav === (state.view === "case" ? "cases" : state.view);
      btn.classList.toggle("active", active);
      if (active) btn.setAttribute("aria-current", "page");
      else btn.removeAttribute("aria-current");
    });
    mainEl.innerHTML = '<div class="loading-block">正在加载…</div>';
    try {
      await loadOverview();
      if (seq !== routeSeq) return;
      if (state.view === "cases") {
        state.cases = (await api("/api/cases")).cases || [];
        if (seq !== routeSeq) return;
        renderCases();
      } else if (state.view === "rectification") {
        await loadRectification();
        if (seq !== routeSeq) return;
        renderRectification();
      } else if (state.view === "case") {
        const loaded = await loadCaseData(state.caseId, { routeSeq: seq });
        if (seq !== routeSeq || loaded === false) return;
        renderCasePage();
      } else if (state.view === "feedback") {
        await loadFeedback();
        if (seq !== routeSeq) return;
        renderFeedback();
      } else if (state.view === "skills") {
        await loadSkills();
        if (seq !== routeSeq) return;
        renderSkills();
      } else if (state.view === "kb") {
        await loadKb();
        if (seq !== routeSeq) return;
        renderKb();
      } else if (state.view === "llm") {
        await loadLlmPage();
        if (seq !== routeSeq) return;
        renderLlmPage();
      }
    } catch (err) {
      if (seq !== routeSeq) return;
      mainEl.innerHTML = `<div class="error-block"><div style="font-weight:700;margin-bottom:6px;">加载失败</div><div>${esc(err.message)}</div><div style="margin-top:12px;"><button class="btn" data-action="retry-route">重试</button></div></div>`;
    }
  }

  // ------------------------------------------------------------------ 数据加载
  async function loadCaseData(caseId, opts) {
    const options = opts || {};
    const loadSeq = ++caseLoadSeq;
    ++pageLoadSeq;
    const expectedRouteSeq = options.routeSeq != null ? options.routeSeq : routeSeq;
    const isStale = () => loadSeq !== caseLoadSeq
      || expectedRouteSeq !== routeSeq
      || state.view !== "case"
      || Number(state.caseId) !== Number(caseId);
    const data = await api(`/api/cases/${caseId}`);
    if (isStale()) return false;
    const docs = data.documents || [];
    // 旧版文书的解析说明保存在数据库中；只更新呈现文案，不重写病例。
    for (const doc of docs) doc.parse_note = (doc.parse_note || "").replace("（MVP 暂不 OCR）", "，未纳入自动审核");
    const findings = data.findings || [];
    let nextDocFilter = state.docFindingFilter;
    const docFilterOk = nextDocFilter === "all"
      || (nextDocFilter === "cross" && findings.some((f) => isCrossFinding(f)))
      || docs.some((d) => Number(d.id) === Number(nextDocFilter));
    if (!docFilterOk) nextDocFilter = "all";
    let selectedDocId = state.selectedDocId;
    let pageIndex = state.pageIndex;
    let highlightId = state.highlightFindingId;
    const targetFinding = highlightId ? findings.find((f) => Number(f.id) === Number(highlightId)) : null;
    if (!targetFinding) {
      highlightId = null;
    } else if (!selectedDocId || !docs.some((d) => d.id === selectedDocId)) {
      if (targetFinding.document_id && docs.some((d) => d.id === targetFinding.document_id)) {
        selectedDocId = targetFinding.document_id;
        pageIndex = targetFinding.page_index || 1;
      } else {
        const hitRel = uniqueRelatedDocs(targetFinding).find((d) => d && d.document_id && docs.some((doc) => doc.id === d.document_id));
        if (hitRel) {
          selectedDocId = hitRel.document_id;
          pageIndex = hitRel.page || 1;
        }
      }
    }
    if (!selectedDocId || !docs.some((d) => d.id === selectedDocId)) {
      selectedDocId = docs.length ? docs[0].id : null;
      pageIndex = 1;
    }
    let pageDetail = null;
    if (selectedDocId) {
      const doc = docs.find((d) => d.id === selectedDocId);
      const maxPage = doc ? (doc.page_count || 1) : 1;
      if (pageIndex < 1 || pageIndex > maxPage) pageIndex = 1;
      pageDetail = await api(`/api/documents/${selectedDocId}/pages/${pageIndex}`);
      if (isStale()) return false;
    }
    // 慢请求返回时若路由/病例已切换（或已有更新的加载请求），不得写入当前页面状态
    if (isStale()) return false;
    if (data.last_audit?.id !== state.caseData?.last_audit?.id) state.findingFolds.clear();
    state.caseData = data;
    state.docFindingFilter = nextDocFilter;
    state.selectedDocId = selectedDocId;
    state.pageIndex = pageIndex;
    state.highlightFindingId = highlightId;
    state.pageDetail = pageDetail;
    return true;
  }
  async function loadPageDetail(docId, pageIndex) {
    const loadSeq = ++pageLoadSeq;
    const expectedRouteSeq = routeSeq;
    const expectedCaseSeq = caseLoadSeq;
    const expectedCaseId = state.caseId;
    const isStale = () => loadSeq !== pageLoadSeq
      || expectedRouteSeq !== routeSeq
      || expectedCaseSeq !== caseLoadSeq
      || state.view !== "case"
      || Number(state.caseId) !== Number(expectedCaseId)
      || !((state.caseData && state.caseData.documents) || []).some((d) => Number(d.id) === Number(docId));
    const detail = await api(`/api/documents/${docId}/pages/${pageIndex}`);
    if (isStale()) return false;
    state.pageDetail = detail;
    state.selectedDocId = docId;
    state.pageIndex = pageIndex;
    return true;
  }
  async function loadFeedback() {
    const q = state.feedbackFilter ? `?status=${encodeURIComponent(state.feedbackFilter)}` : "";
    state.feedback = (await api("/api/feedback" + q)).feedback || [];
  }
  async function refreshAfterFeedbackChange() {
    // 护士在病例页提交或在反馈中心处理后，侧栏的待处理数也要同步。
    if (state.view !== "feedback") return loadOverview();
    await Promise.all([loadFeedback(), loadOverview()]);
    if (state.view === "feedback") renderFeedback();
  }
  async function loadSkills() {
    const p = new URLSearchParams();
    if (state.skillsDocType) p.set("doc_type", state.skillsDocType);
    if (state.skillsEnabled) p.set("enabled", state.skillsEnabled);
    const qs = p.toString();
    const data = await api("/api/skills" + (qs ? `?${qs}` : ""));
    state.skills = data.skills || [];
    state.skillsTotal = data.total || state.skills.length;
  }
  async function loadKb() {
    const p = new URLSearchParams();
    if (state.kbKeyword) p.set("keyword", state.kbKeyword);
    if (state.kbDocType) p.set("doc_type", state.kbDocType);
    if (state.kbEnabled) p.set("enabled", state.kbEnabled);
    const data = await api("/api/kb?" + p.toString());
    state.kb = data.knowledge || [];
    state.kbTotal = data.total || state.kb.length;
    state.kbPage = 1;
  }
  async function loadLlmPage() {
    const [settings, calls, logs] = await Promise.all([api("/api/settings"), api("/api/llm/calls?limit=500"), api("/api/logs?lines=150")]);
    state.settings = settings;
    state.llmCalls = calls;
    state.logsData = logs;
  }

  // ------------------------------------------------------------------ 工作台
  const CASE_FILTERS = {
    all: "全部病例", incomplete: "待全量审核", high: "高风险病例", pending: "待确认问题",
    none: "未审核", partial: "部分审核", changed: "变更待审", full: "全量已审",
  };

  function matchesCaseFilter(c, filter) {
    switch (filter) {
      case "all": return true;
      case "incomplete": return c.audit_coverage !== "full";
      case "high": return caseRisk(c).key === "high";
      case "pending": return c.findings_pending > 0;
      default: return c.audit_coverage === filter;
    }
  }

  function filteredCases() {
    const kw = state.caseKeyword.trim().toLowerCase();
    return state.cases.filter((c) => matchesCaseFilter(c, state.caseFilter) && (!kw ||
      [c.patient_name, c.inpatient_no, c.case_code, c.bed_no, c.department].some((v) => String(v || "").toLowerCase().includes(kw))));
  }

  // 概览始终基于全部病例。高风险病例可以同时处于部分审核或变更待审状态。
  function overviewHTML(cases, overview) {
    const sum = (rows, key) => rows.reduce((n, c) => n + Number(c[key] || 0), 0);
    const incomplete = cases.filter((c) => matchesCaseFilter(c, "incomplete")).length;
    const full = cases.length - incomplete;
    // 分母为零时不显示比例；仍有待审病例时不能因四舍五入显示 100%。
    const percent = cases.length ? Math.round(1000 * full / cases.length) / 10 : null;
    const share = percent === null ? "" : percent === 100 && incomplete ? "（&gt;99.9%）"
      : percent === 0 && full ? "（&lt;0.1%）" : `（${percent}%）`;
    const high = cases.filter((c) => matchesCaseFilter(c, "high"));
    const pending = cases.filter((c) => matchesCaseFilter(c, "pending"));
    const metrics = [
      ["all", cases.length, "例", `已上传文书 ${sum(cases, "documents")} 份`, "查看全部病例并清除搜索"],
      ["incomplete", incomplete, "例", `已全审 ${full} 例${share}`, "查看未审核、部分审核和变更待审的病例。百分比为已全量审核病例占全部病例的比例。"],
      ["high", high.length, "例", high.length ? `待确认高风险项 ${sum(high, "findings_high_pending")} 条` : "暂无高风险待确认项", "查看护理文书中有待确认高严重度问题的病例，不代表患者病情分级"],
      ["pending", sum(pending, "findings_pending"), "条", `涉及 ${pending.length} 个病例`, "查看有待确认问题的病例"],
      ["feedback", overview.feedback_pending || 0, "条", `累计收到反馈 ${overview.feedback_total || 0} 条`, "前往反馈中心查看待处理反馈"],
    ];
    return `<section class="metrics" aria-label="全部病例质控概览">${metrics.map(([key, value, unit, detail, hint]) => {
      const label = key === "feedback" ? "待处理反馈" : CASE_FILTERS[key];
      const pressed = key === "feedback" ? "" : `aria-pressed="${state.caseFilter === key}" aria-controls="caseListCard"`;
      return `<button class="metric metric-${key}" data-action="workbench-metric" data-filter="${key}" ${pressed} title="${hint}">
        <span class="metric-label">${label}</span><span class="metric-icon">${icon(key, 22)}</span>
        <span class="metric-value ${value > 0 ? "nonzero" : ""}"><strong>${value}</strong>${unit}</span>
        <span class="metric-detail">${detail}${icon("next", 15)}</span>
      </button>`;
    }).join("")}</section>`;
  }

  function caseAuditTimeHTML(value) {
    if (!value) return `<span class="case-time">${icon("clock", 14)}暂无审核记录</span>`;
    const time = fmtTime(value);
    const sameYear = time.slice(0, 4) === String(new Date().getFullYear());
    return `<span class="case-time${sameYear ? "" : " prior-year"}" title="最后审核 ${esc(time)}">${icon("clock", 14)}<span class="time-label">最后审核</span>${esc(time.slice(sameYear ? 5 : 0, 16))}</span>`;
  }

  function caseEntryHTML(c, cardMode) {
    const risk = caseRisk(c);
    const name = c.patient_name || "未填姓名";
    const initial = c.patient_name ? Array.from(name)[0] : "";
    const inpatientNo = esc(c.inpatient_no || "—");
    const lastAttempt = { failed: "上次审核失败", cancelled: "上次审核已取消", no_text: "无有效文字层，未审" }[c.last_audit_status];
    const stats = [["问题总数", c.findings_total, "total"], ["待确认", c.findings_pending, "pending"],
      ["已确认", c.findings_accepted, "accepted"], ["已忽略", c.findings_dismissed, "dismissed"]];
    return `<article class="case-entry ${cardMode ? "pcase" : "case-card"} risk-${risk.key}" data-risk="${risk.key}">
      <div class="case-identity">
        <span aria-hidden="true" class="case-avatar">${esc(initial) || icon("id")}</span>
        <div class="case-identity-text"><h3 class="case-name">${esc(name)}</h3><div class="case-code" title="${esc(c.case_code || "—")}">${esc(c.case_code || "—")}</div></div>
      </div>
      <div class="case-flags">${riskTag(risk)}${lastAttempt ? `<span class="case-attempt">${lastAttempt}</span>` : ""}</div>
      <div class="case-meta">
        <span>${icon("id", 16)}住院号 <b>${inpatientNo}</b></span>
        <span>${icon("files", 15)}文书 <b>${c.documents || 0}</b> 份</span>
      </div>
      <dl class="case-counts">${stats.map(([label, count, key]) => `<div class="count-${key} ${count ? "nonzero" : ""}"><dt>${label}</dt><dd>${count || 0}</dd></div>`).join("")}</dl>
      <div class="case-foot">
        ${caseAuditTimeHTML(c.last_audit_at)}
        <div class="case-actions">
          <button class="case-delete" data-action="delete-case" data-id="${c.id}" aria-label="删除病例：${esc(name)}" title="删除病例">${icon("trash", 16)}</button>
          <button class="case-open" data-action="open-case" data-id="${c.id}" aria-label="进入审核：${esc(name)}">进入审核${icon("arrow", 15)}</button>
        </div>
      </div>
    </article>`;
  }

  function pagerNumbers(page, totalPages) {
    if (totalPages <= 7) return Array.from({ length: totalPages }, (_, i) => i + 1);
    const pages = [...new Set([1, totalPages, page - 1, page, page + 1])]
      .filter((n) => n >= 1 && n <= totalPages)
      .sort((a, b) => a - b);
    const out = [];
    pages.forEach((n, i) => {
      if (i && n - pages[i - 1] > 1) out.push(null);
      out.push(n);
    });
    return out;
  }

  function casePagerHTML(total, page, totalPages) {
    if (!total) return "";
    const nums = pagerNumbers(page, totalPages).map((n) => (n === null
      ? '<span class="pager-gap">…</span>'
      : `<button class="pager-btn ${n === page ? "active" : ""}" data-action="case-page" data-page="${n}">${n}</button>`)).join("");
    return `<div class="pager">
      <span class="muted xs">共 ${total} 个病例 · 第 ${page} / ${totalPages} 页</span>
      <div class="pager-btns">
        <button class="btn btn-xs" data-action="case-page" data-page="${page - 1}" ${page <= 1 ? "disabled" : ""}>上一页</button>
        ${nums}
        <button class="btn btn-xs" data-action="case-page" data-page="${page + 1}" ${page >= totalPages ? "disabled" : ""}>下一页</button>
      </div>
    </div>`;
  }

  function renderCases() {
    const cases = filteredCases();
    const cardMode = state.caseView === "card";
    const filtered = state.caseKeyword || state.caseFilter !== "all";
    const pageSize = CASE_PAGE_SIZE[state.caseView];
    const totalPages = Math.max(1, Math.ceil(cases.length / pageSize));
    state.casePage = Math.max(1, Math.min(state.casePage, totalPages));
    const start = (state.casePage - 1) * pageSize;
    const rows = cases.slice(start, start + pageSize).map((c) => caseEntryHTML(c, cardMode)).join("");
    const options = Object.entries(CASE_FILTERS).map(([key, label]) =>
      `<option value="${key}" ${key === state.caseFilter ? "selected" : ""}>${label}</option>`).join("");
    mainEl.innerHTML = `
      <div class="workbench">
        <div class="workbench-title">
          <div class="workbench-heading">
            <h1>护理质控工作台</h1>
            <div class="case-legend" aria-label="病例卡片颜色说明">
              <span class="case-legend-chip legend-high" title="存在待确认的高严重度问题"><i></i>高风险待确认</span>
              <span class="case-legend-chip legend-low" title="仍有待确认的非高风险问题"><i></i>有待确认问题</span>
              <span class="case-legend-chip legend-done" title="所有问题均已确认或忽略，或未发现问题"><i></i>已确认/忽略</span>
              <span class="case-legend-chip legend-unreviewed" title="未审核、部分审核或变更待审"><i></i>未审核或待全审</span>
            </div>
          </div>
          <div class="workbench-actions">
            <button class="refresh-cases" data-action="refresh-cases" aria-label="刷新工作台" title="刷新工作台">${icon("refresh", 16)}<span>刷新</span></button>
            <button class="btn" data-action="new-case" title="手动新建空白病例">${icon("plus", 17)}新建病例</button>
          </div>
        </div>
        ${overviewHTML(state.cases, state.overview || {})}
        <label class="upload-zone" id="uploadZone" for="homePdfUpload">
          <input id="homePdfUpload" type="file" multiple accept=".pdf,application/pdf" aria-label="选择护理文书 PDF，可多选">
          <img src="/static/intake.svg" alt="">
          <span class="upload-copy">
            <strong>拖入护理文书 PDF，支持批量导入</strong>
            <span>自动识别患者信息。新病例自动审核，归入已有病例的文书请在病例页手动审核。</span>
          </span>
          <span class="upload-button">${icon("upload", 19)}选择文件</span>
        </label>
        <section id="caseListCard" aria-labelledby="caseListHeading">
          <div class="case-toolbar">
            <h2 id="caseListHeading">病例列表 <span>${cases.length}${filtered ? ` / ${state.cases.length}` : ""}</span></h2>
            <div class="case-tools">
              <form class="case-search" role="search" id="caseSearchForm">
                ${icon("search", 16)}
                <input id="caseSearch" type="search" aria-label="搜索姓名、住院号、病例编号、床号或科室" placeholder="姓名 / 住院号 / 编号 / 床号" title="支持姓名、住院号、病例编号、床号或科室" value="${esc(state.caseKeyword)}" autocomplete="off">
                <button type="submit" data-action="case-search">搜索</button>
              </form>
              <label class="case-select ${state.caseFilter === "all" ? "" : "selected"}">
                ${icon("filter", 15)}<select aria-label="筛选病例" id="caseFilter">${options}</select>
              </label>
              <div class="view-toggle" role="group" aria-label="切换病例展示样式">
                <button aria-pressed="${!cardMode}" data-action="case-view" data-view="list" title="列表视图">${icon("list", 16)}列表</button>
                <button aria-pressed="${cardMode}" data-action="case-view" data-view="card" title="卡片视图">${icon("grid", 16)}卡片</button>
              </div>
            </div>
          </div>
          ${filtered ? `<div class="case-result">${CASE_FILTERS[state.caseFilter]}${state.caseKeyword ? ` · 搜索“${esc(state.caseKeyword)}”` : ""} · 匹配 ${cases.length} 例
            <button data-action="case-search-reset">${icon("close", 14)}清除筛选</button></div>` : ""}
          ${cases.length ? `<div class="${cardMode ? "case-grid" : "case-list"}">${rows}</div>${casePagerHTML(cases.length, state.casePage, totalPages)}` : `
            <div class="case-empty">${icon(filtered ? "search" : "files", 32)}
              <strong>${filtered ? "没有符合条件的病例" : "暂无病例"}</strong>
              <span>${filtered ? "请更换关键词或清除筛选条件。" : "在上方导入护理文书 PDF，或手动新建病例。"}</span>
            </div>`}
        </section>
      </div>`;
    bindHomeUpload();
    if (state.busyBatch) syncBatchControls();
  }

  function searchCases(filter, keyword, focusSelector) {
    state.caseFilter = filter;
    state.caseKeyword = keyword.trim();
    state.casePage = 1;
    renderCases();
    mainEl.querySelector(focusSelector)?.focus({ preventScroll: true });
  }

  function setCaseView(view) {
    const next = view === "card" ? "card" : "list";
    if (state.caseView === next) return;
    state.caseView = next;
    state.casePage = 1;
    try { localStorage.setItem("v8.caseView", next); } catch (e) { /* ignore */ }
    renderCases();
    mainEl.querySelector(`[data-view="${next}"]`)?.focus({ preventScroll: true });
  }

  function changeCasePage(page) {
    state.casePage = page;
    renderCases();
    document.getElementById("caseListCard").scrollIntoView({ block: "start" });
  }

  function bindHomeUpload() {
    const zone = document.getElementById("uploadZone");
    if (!zone) return;
    ["dragenter", "dragover"].forEach((evt) => zone.addEventListener(evt, (e) => {
      e.preventDefault();
      e.stopPropagation();
      zone.classList.add("drag-over");
    }));
    ["dragleave", "drop"].forEach((evt) => zone.addEventListener(evt, (e) => {
      e.preventDefault();
      e.stopPropagation();
      zone.classList.remove("drag-over");
    }));
    zone.addEventListener("drop", (e) => {
      const files = Array.from((e.dataTransfer && e.dataTransfer.files) || []).filter((f) => /\.pdf$/i.test(f.name));
      if (files.length) importPdfsAndAudit(files);
      else toast("请拖入 PDF 文件", "err");
    });
  }

  function openNewCaseModal() {
    openModal({
      title: "新建病例",
      body: `
        <div class="modal-note">只需填写患者姓名或住院号（都可留空）；创建后进入病例页上传 PDF 文书。</div>
        <div class="form-grid">
          <div class="field"><label>患者姓名</label><input class="input" id="ncName" placeholder="如：测试患者"></div>
          <div class="field"><label>住院号</label><input class="input" id="ncNo" placeholder="如：1005012"></div>
          <div class="field"><label>科室</label><input class="input" id="ncDept" placeholder="如：产科"></div>
          <div class="field"><label>床号</label><input class="input" id="ncBed" placeholder="如：待09"></div>
          <div class="field"><label>入院日期</label><input class="input" id="ncAdm" type="date"></div>
        </div>`,
      footer: `<button class="btn" data-action="close-modal">取消</button><button class="btn btn-primary" id="ncSubmit">创建病例</button>`,
      onMount: (mask) => {
        mask.querySelector("#ncSubmit").addEventListener("click", async () => {
          try {
            const data = await apiJson("/api/cases", "POST", {
              patient_name: mask.querySelector("#ncName").value.trim(),
              inpatient_no: mask.querySelector("#ncNo").value.trim(),
              department: mask.querySelector("#ncDept").value.trim(),
              bed_no: mask.querySelector("#ncBed").value.trim(),
              admission_date: mask.querySelector("#ncAdm").value.trim(),
            });
            closeModal(mask);
            state.casePage = 1;
            state.caseKeyword = "";
            state.caseFilter = "all";
            state.selectedDocId = null;
            state.highlightFindingId = null;
            navigate(`#/case/${data.case.id}`);
          } catch (err) { toast(err.message, "err"); }
        });
      },
    });
  }

  // ------------------------------------------------------------------ 病例详情
  const TABLE_HEADER_KEYWORDS = ["日期", "时间", "备注", "签名", "项目", "内容", "单位", "宫缩", "胎心", "胎动", "血压", "体温", "脉搏", "呼吸", "入量", "出量", "尿量", "姓名", "床号", "性别", "年龄"];

  function stripEvidenceCitations(value) {
    let s = String(value || "").trim();
    // 摘要包时间线前缀：[2026-12-20 08:00 | BZ P1]
    s = s.replace(/^\[\s*\d{4}[-/.年]\d{1,2}[-/.月]\d{1,2}[^\]]*\]\s*/, "");
    // 文书标签前缀：[TW]、【DC】、BZ P22：
    s = s.replace(/^[\[【]\s*[A-Za-z0-9_#]+\s*(?:P\s*\d+)?\s*[\]】]\s*/, "");
    // 文书标题 + 页码前缀：待产记录2 第1页： / 2pdf 第1页： / 危重单 P22：
    s = s.replace(/^[^|；;\n：:]{1,60}?\s*(?:P\s*\d+|第\s*\d+\s*页)\s*[：:]\s*/, "");
    return s.trim();
  }

  function rowGroupBlocks(blocks, items) {
    const rows = [];
    items.forEach((item) => {
      if (!item.box || item.box.length !== 4) return;
      const mid = (item.box[1] + item.box[3]) / 2;
      const h = Math.max(item.box[3] - item.box[1], 0.004);
      let row = rows.find((r) => Math.abs(r.mid - mid) <= Math.max(h, r.h) * 1.2);
      if (!row) { row = { mid, h, items: [] }; rows.push(row); }
      row.items.push(item);
      row.h = Math.max(row.h, h);
    });
    return rows;
  }

  function matchPipeTokens(blocks, tokens) {
    const matched = [];
    blocks.forEach((b, idx) => {
      if (!Array.isArray(b.bbox) || b.bbox.length !== 4) return;
      const norm = normalize(b.text);
      if (!norm) return;
      const hit = tokens.some((tk) => norm === tk || (tk.length >= 4 && (containsTextToken(norm, tk) || containsTextToken(tk, norm))));
      if (hit) matched.push({ idx, norm, box: b.bbox.map(Number) });
    });
    let best = null;
    let bestScore = 0;
    rowGroupBlocks(blocks, matched).forEach((row) => {
      if (row.items.length > bestScore) { bestScore = row.items.length; best = row; }
    });
    return bestScore >= Math.min(2, tokens.length) && best ? best.items.map((it) => it.idx) : [];
  }

  function headerOnlyTokens(tokens, core) {
    if (!tokens.length || /\d/.test(core)) return false;
    const hasLabel = tokens.some((tk) => TABLE_HEADER_KEYWORDS.some((k) => tk === k || tk.includes(k)));
    return hasLabel && tokens.every((tk) => tk.length <= 14);
  }

  function highlightHeaderColumns(blocks, tokens, finding, hits) {
    const titleKey = normalize(finding.title || "");
    const reasonKey = normalize(finding.reason || "");
    if (!titleKey && !reasonKey) return;
    const structural = new Set(["日期", "时间", "备注", "签名", "项目", "内容", "单位"]);
    const headerItems = [];
    blocks.forEach((b, idx) => {
      if (!Array.isArray(b.bbox) || b.bbox.length !== 4) return;
      const norm = normalize(b.text);
      if (!norm) return;
      const hit = tokens.some((tk) => norm === tk || (tk.length >= 4 && norm.includes(tk)) || (norm.length >= 2 && tk.includes(norm)));
      if (!hit) return;
      // 标题点名的列优先（如“宫缩记录不完整”→宫缩列）；标题未点名再看原因，并跳过纯结构性列名避免“持续时间”误中“时间”列
      let mentioned = titleKey.includes(norm) || TABLE_HEADER_KEYWORDS.some((k) => norm.includes(k) && titleKey.includes(k));
      if (!mentioned && !structural.has(norm)) mentioned = reasonKey.includes(norm);
      if (mentioned) headerItems.push({ idx, norm, box: b.bbox.map(Number) });
    });
    // 证据只抄了表头行时：不框表头，改为标注问题涉及列在表头下方的数据单元格
    headerItems.forEach(({ box: hbox }) => {
      const hw = Math.max(hbox[2] - hbox[0], 0.001);
      const hh = Math.max(hbox[3] - hbox[1], 0.008);
      blocks.forEach((cand, idx) => {
        if (!cand || !Array.isArray(cand.bbox) || cand.bbox.length !== 4) return;
        const norm = normalize(cand.text);
        if (!norm || /^第?\d+页$/.test(norm)) return; // 跳过空白块与页脚页码
        const box = cand.bbox.map(Number);
        if (box[1] < hbox[3] + hh * 1.1) return; // 跳过表头同行及紧邻的单位/子表头行
        const overlap = Math.min(hbox[2], box[2]) - Math.max(hbox[0], box[0]);
        if (overlap <= 0) return;
        const cw = Math.max(box[2] - box[0], 0.001);
        if (overlap >= Math.min(hw, cw) * 0.35) hits.add(idx);
      });
    });
  }

  function containsTextToken(haystack, token) {
    if (!haystack || !token || !haystack.includes(token)) return false;
    // 与后端 evidence.py find_quote 一致：首尾含数字时检查数字与小数点（·）边界，避免 14 命中 140 或 5 命中 36·5
    const startDigit = /[0-9]/.test(token[0]);
    const endDigit = /[0-9]/.test(token[token.length - 1]);
    if (!startDigit && !endDigit) return true;
    let start = 0;
    while (true) {
      const pos = haystack.indexOf(token, start);
      if (pos < 0) return false;
      const before = pos > 0 ? haystack[pos - 1] : "";
      const after = haystack[pos + token.length] || "";
      const badBefore = startDigit && /[0-9·]/.test(before);
      const badAfter = endDigit && /[0-9·]/.test(after);
      if (!badBefore && !badAfter) return true;
      start = pos + 1;
    }
  }

  function matchQuoteBlocks(blocks, quote) {
    if (!quote) return [];
    const counts = new Map();
    blocks.forEach((b) => {
      const n = normalize(b && b.text);
      if (n) counts.set(n, (counts.get(n) || 0) + 1);
    });
    const minLen = Math.max(2, Math.min(4, quote.length * 0.15));
    const matched = [];
    blocks.forEach((b, idx) => {
      if (!Array.isArray(b.bbox) || b.bbox.length !== 4) return;
      const norm = normalize(b.text);
      if (!norm || norm.length < minLen) return;
      if (containsTextToken(norm, quote) || containsTextToken(quote, norm)) matched.push({ idx, norm, box: b.bbox.map(Number) });
    });
    if (!matched.length) return [];
    const rows = rowGroupBlocks(blocks, matched);
    // 优先保留含“唯一文本块”的行，避免日期等在同页重复出现的短块把无关行也高亮
    let keep = rows.filter((row) => row.items.some((it) => counts.get(it.norm) === 1));
    if (!keep.length) {
      keep = [rows.reduce((best, row) => {
        const score = row.items.reduce((s, it) => s + it.norm.length, 0);
        return !best || score > best.score ? { row, score } : best;
      }, null).row];
    }
    return keep.flatMap((row) => row.items.map((it) => it.idx));
  }

  function verticalQuoteHits(blocks, quotes) {
    if (!quotes.length) return [];
    const cols = [];
    blocks.forEach((b, idx) => {
      if (!Array.isArray(b.bbox) || b.bbox.length !== 4) return;
      const norm = normalize(b.text);
      if (norm.length !== 1) return;
      const box = b.bbox.map(Number);
      const cx = (box[0] + box[2]) / 2;
      let col = cols.find((c) => Math.abs(c.cx - cx) <= 0.012);
      if (!col) { col = { cx, items: [] }; cols.push(col); }
      col.items.push({ idx, norm, y: box[1] });
    });
    const hits = [];
    cols.forEach((col) => {
      col.items.sort((a, b) => a.y - b.y);
      quotes.forEach((q) => {
        let i = 0;
        while (i < col.items.length) {
          let text = "";
          let best = null;
          for (let j = i; j < col.items.length; j++) {
            const next = text + col.items[j].norm;
            if (next.length > q.length || !q.includes(next)) break;
            text = next;
            if (j > i) best = col.items.slice(i, j + 1);
          }
          if (best && best.length >= 3) {
            best.forEach((it) => hits.push(it.idx));
            i += best.length;
          } else {
            i += 1;
          }
        }
      });
    });
    return hits;
  }

  function findingHitBlocks(page, finding) {
    const blocks = page.blocks || [];
    const hits = new Set();
    if (!finding || !blocks.length) return hits;
    const raw = String(finding.evidence || "").trim();
    if (!raw) return hits;
    const segments = raw.split(/[；;\n]+/).map(stripEvidenceCitations).filter(Boolean);
    const quotes = [];
    segments.forEach((core) => {
      const tokens = (core.includes("|") || core.includes("｜"))
        ? core.split(/[|｜]/).map((t) => normalize(t)).filter((t) => t.length >= 2)
        : [];
      if (tokens.length >= 2) {
        if (headerOnlyTokens(tokens, core)) {
          // 表头行不能代表具体记录：改为定位问题涉及列的数据单元格，不再框表头
          highlightHeaderColumns(blocks, tokens, finding, hits);
          return;
        }
        const rowHits = matchPipeTokens(blocks, tokens);
        if (rowHits.length) { rowHits.forEach((idx) => hits.add(idx)); return; }
      }
      const quote = normalize(core);
      if (!quote) return;
      quotes.push(quote);
      matchQuoteBlocks(blocks, quote).forEach((idx) => hits.add(idx));
    });
    verticalQuoteHits(blocks, quotes).forEach((idx) => hits.add(idx));
    return hits;
  }

  function pageImageUrl(doc, pageIndex, retryStamp) {
    const ver = encodeURIComponent(String((doc && (doc.file_hash || doc.created_at || doc.id)) || 1));
    const retry = retryStamp ? `&r=${encodeURIComponent(String(retryStamp))}` : "";
    return `/api/documents/${doc.id}/pages/${pageIndex}/image?v=${ver}${retry}`;
  }

  function bindPreviewImageState(container) {
    if (!container) return;
    const img = container.querySelector(".preview-frame img");
    const statusEl = container.querySelector("[data-img-status]");
    if (!img || !statusEl) return;
    const hideStatus = () => {
      statusEl.classList.add("hidden");
      statusEl.classList.remove("loading", "error");
    };
    const showError = () => {
      statusEl.classList.remove("hidden", "loading");
      statusEl.classList.add("error");
      statusEl.innerHTML = `<div>原图加载失败（原始 PDF 可能不存在或渲染异常）</div><button class="btn btn-xs btn-primary" data-action="retry-page-image">重试加载</button>`;
    };
    if (img.complete) {
      if (img.naturalWidth > 0) hideStatus();
      else showError();
    } else {
      img.addEventListener("load", hideStatus, { once: true });
      img.addEventListener("error", showError, { once: true });
    }
  }

  function validEvidencePage(ref) {
    const doc = state.caseData.documents.find((d) => d.id === Number(ref.document_id));
    const page = Number(ref.page);
    return doc && Number.isInteger(page) && page > 0 && page <= doc.page_count;
  }
  function findingTargets(finding) {
    return [{ document_id: finding.document_id, page: finding.page_index }, ...uniqueRelatedDocs(finding)].filter(validEvidencePage);
  }
  function previewHTML(retryStamp) {
    const pd = state.pageDetail;
    if (!pd || !pd.page || !state.caseData) {
      return `<div class="panel" id="centerPanel"><div class="panel-head"><span>PDF 原文预览</span></div><div class="preview-stage"><div class="preview-empty">还没有文书可预览。<br>点击左侧“＋ 上传 PDF”添加 HIS 导出的护理文书。</div></div></div>`;
    }
    const doc = pd.document || {};
    const page = pd.page || { blocks: [] };
    const docs = state.caseData.documents || [];
    const curDoc = docs.find((d) => d.id === doc.id) || doc;
    const pageCount = curDoc.page_count || 1;
    const options = [];
    for (let i = 1; i <= pageCount; i++) options.push(`<option value="${i}" ${i === page.page_index ? "selected" : ""}>第 ${i} 页 / 共 ${pageCount} 页</option>`);
    const finding = state.highlightFindingId ? (state.caseData.findings || []).find((f) => f.id === state.highlightFindingId) : null;
    const onTarget = finding && findingTargets(finding).some((d) => Number(d.document_id) === doc.id && Number(d.page) === page.page_index);
    const hitBlocks = onTarget ? findingHitBlocks(page, finding) : new Set();
    let highlighted = false;
    const blocksHtml = (page.blocks || []).map((b, idx) => {
      const box = Array.isArray(b.bbox) && b.bbox.length === 4 ? b.bbox.map(Number) : null;
      if (!box) return "";
      const hit = hitBlocks.has(idx);
      if (hit) highlighted = true;
      const style = `left:${box[0] * 100}%;top:${box[1] * 100}%;width:${Math.max((box[2] - box[0]) * 100, 0.5)}%;height:${Math.max((box[3] - box[1]) * 100, 0.5)}%;`;
      return `<div class="block-box${hit ? " hit" : ""}" style="${style}" title="${esc(b.text)}"></div>`;
    }).join("");
    const pipelineLabel = page.pipeline === "text_pdf" ? "文本层直接提取（无需 OCR）" : "无有效文字层，未纳入自动审核";
    const relatedDocs = uniqueRelatedDocs(finding);
    const relatedBtns = finding && relatedDocs.length > 1
      ? `<span class="row" style="gap:4px;margin-left:8px;display:inline-flex;vertical-align:middle;">${relatedDocs.map((d) => {
        const available = validEvidencePage(d);
        return `<button class="btn btn-xs" data-action="switch-evidence-doc" data-doc-id="${Number(d.document_id)}" data-page="${Number(d.page)}" ${available ? "" : "disabled"} title="切换到该证据来源文书">${esc(d.title || ("文书#" + d.document_id))}${available ? " P" + Number(d.page) : " 页码待核"}</button>`;
      }).join("")}</span>`
      : "";
    const locationHint = !onTarget ? "未定位到有效文书页码，请对照原文人工核对。"
      : !highlighted ? "已打开对应页，但未找到可高亮的引文，请人工核对原图。" : "";
    const evidenceBar = finding
      ? `<div class="preview-evidence">${locationHint ? `<div class="location-hint" role="status">${locationHint}</div>` : ""}${badge(finding.severity || "低", SEV_BADGE[finding.severity] || "badge-muted")} <b>${esc(finding.title || "")}</b>　原文证据：${esc(finding.evidence || "（无原文引用）")}${relatedBtns}</div>`
      : `<div class="preview-evidence" style="background:#f8fafc;color:#475467;border-color:var(--border);">点击右侧问题条目可定位并高亮原文证据；也可点“专注看原文”或“全屏查看”放大阅读　·　解析方式：${esc(pipelineLabel)}</div>`;
    const zoom = Math.max(100, Math.min(250, Number(state.zoom) || 100));
    const imgSrc = pageImageUrl(curDoc, page.page_index, retryStamp);
    return `
      <div class="panel${state.fullscreen ? " preview-fullscreen" : ""}" id="centerPanel">
        <div class="panel-head">
          <span class="head-title" title="${esc(curDoc.title || "")}">${esc(curDoc.doc_type ? `[${curDoc.doc_type}] ` : "")}${esc(curDoc.title || "")}</span>
          <span class="row head-side" style="gap:6px;">
            <span class="muted xs parse-note" style="font-weight:400;" title="${esc(curDoc.parse_note || "")}">${esc(curDoc.parse_note || "")}</span>
            ${badge(pipelineLabel, page.pipeline === "text_pdf" ? "badge-ok" : "badge-warn")}
          </span>
        </div>
        <div class="preview-toolbar">
          <button class="btn btn-sm" data-action="page-prev" ${page.page_index <= 1 ? "disabled" : ""}>上一页</button>
          <select class="select inline-input" data-change="page-select" style="min-width:130px;">${options.join("")}</select>
          <button class="btn btn-sm" data-action="page-next" ${page.page_index >= pageCount ? "disabled" : ""}>下一页</button>
          <span class="tool-sep"></span>
          <button class="btn btn-sm" data-action="zoom-out" title="缩小" ${zoom <= 100 ? "disabled" : ""}>−</button>
          <span class="zoom-label" title="当前缩放">${zoom <= 100 ? "适应宽度" : zoom + "%"}</span>
          <button class="btn btn-sm" data-action="zoom-in" title="放大看清文字" ${zoom >= 250 ? "disabled" : ""}>＋</button>
          ${zoom > 100 ? `<button class="btn btn-sm" data-action="zoom-reset" title="恢复适应宽度">还原</button>` : ""}
          <span class="spacer"></span>
          <button class="btn btn-sm" data-action="toggle-focus" title="隐藏左右两栏，把空间留给文档">${state.focusDoc ? "退出专注" : "专注看原文"}</button>
          <button class="btn btn-sm btn-primary" data-action="toggle-fullscreen" title="全屏查看原文">${state.fullscreen ? "退出全屏" : "全屏查看"}</button>
        </div>
        <div class="preview-stage${zoom > 100 ? " zoomed" : ""}" id="previewStage">
          <div class="preview-frame" style="width:${zoom}%;">
            <img src="${imgSrc}" alt="第 ${page.page_index} 页原图" draggable="false">
            <div class="preview-img-status loading" data-img-status>正在加载第 ${page.page_index} 页原图…</div>
            <div class="overlay">${blocksHtml}</div>
          </div>
        </div>
        ${evidenceBar}
      </div>`;
  }

  function ruleReferenceHTML(f) {
    if (!f?.rule_ref) return "";
    const links = (f.rule_versions || []).filter((v) => Number.isInteger(v.snapshot_id)).map((v) =>
      `<button class="linklike rule-version" data-action="view-audit-rule" data-id="${v.snapshot_id}" data-run="${Number(f.run_id)}" title="查看本次审核使用的原文">${v.kind === "skill" ? "技能" : "知识"} ${esc(v.id)} v${esc(v.version)}</button>`);
    return `<div class="item-meta"><span>依据：${esc(f.rule_ref)}</span>${links.join("") || '<span>无可追溯版本</span>'}</div>`;
  }
  function feedbackRuleHTML(f) {
    if (!f.finding_snapshot) return "";
    try { return ruleReferenceHTML(JSON.parse(f.finding_snapshot)); } catch { return ""; }
  }
  async function viewAuditRule(button) {
    const snapshot = await api(`/api/audit-rule-snapshots/${Number(button.dataset.id)}`);
    if (!button.isConnected) return;
    openModal({ title: `审核批次 #${button.dataset.run} · ${button.textContent}`, wide: true,
      body: `<div class="modal-note">以下是当次审核使用的规则原文，不代表当前生效的版本。</div><pre class="code-box">${esc(snapshot.content)}</pre>` });
  }
  // 疑似对应的历史人工结论：程序比对优先，其次是模型声明；都只作提示，由人决定是否沿用
  function priorDecision(f) {
    if (!f || f.status !== "pending") return null;
    const all = (state.caseData && state.caseData.findings) || [];
    for (const id of [f.similar_finding_id, f.candidate_finding_id]) {
      const ref = id ? all.find((x) => Number(x.id) === Number(id)) : null;
      if (ref && (ref.status === "accepted" || ref.status === "dismissed")) return ref;
    }
    return null;
  }
  function notReportedAgain(f) {
    const last = state.caseData && state.caseData.last_audit;
    if (f.status !== "accepted" || !last || last.status !== "ok" || Number(f.run_id) >= Number(last.id)) return false;
    if (last.document_id && Number(last.document_id) !== Number(f.document_id)) return false;
    return !state.caseData.findings.some((x) => priorDecision(x)?.id === f.id);
  }
  async function adoptPrior(ids) {
    const caseId = state.caseId;
    const res = await apiJson(`/api/cases/${caseId}/findings/adopt`, "POST", { finding_ids: ids });
    if (Number(state.caseId) !== Number(caseId) || !state.caseData) return;
    state.caseData.findings = res.findings || [];
    updateFindingsList(false);
    updateCaseHeadAndDocCounts();
    toast(`已沿用上次结论 ${res.adopted.length} 条，相同写法以后不再重复出现`);
  }
  async function adoptAllPrior() {
    const list = filteredFindings().map((f) => [f, priorDecision(f)]).filter(([, p]) => p);
    if (!list.length) return;
    const rows = list.map(([f, p]) => `<li><b>${esc(f.title)}</b><br><span class="muted xs">→ 上次${p.status === "dismissed" ? "已忽略" : "已确认"}：${esc(p.title)}</span></li>`).join("");
    const ok = await confirmDialog("全部沿用上次结论？", `请快速核对下列 ${list.length} 组配对是否为同一问题，不是同一问题的请取消后单独处理。<ul class="modal-list">${rows}</ul>`, `沿用 ${list.length} 条`, false);
    if (ok) await adoptPrior(list.map(([f]) => f.id));
  }
  function findingCardHTML(f, active) {
    const sev = f.severity || "低";
    const cls = [SEV_CLASS[sev] || "sev-low", f.status !== "pending" ? "closed" : "", active ? "active" : ""].filter(Boolean).join(" ");
    const statusBadge = f.status === "accepted" ? "badge-ok" : f.status === "dismissed" ? "badge-muted" : "badge-warn";
    const isCross = isCrossFinding(f);
    const relatedTitles = Array.from(new Set(uniqueRelatedDocs(f).map((d) => d.title).filter(Boolean)));
    const crossName = relatedTitles.length ? `跨文书（${relatedTitles.slice(0, 3).join(" × ")}）` : "跨文书（综合多份文书）";
    const docName = isCross ? crossName : (f.document_title || "未命名文书");
    const prior = priorDecision(f);
    const candidateHint = prior
      ? `<div class="prior-hint"><div>疑似上次${prior.status === "dismissed" ? "已忽略" : "已确认"}的问题：「${esc(prior.title || "")}」</div><div class="muted xs">上次说明：${esc(prior.reason || "—")}</div></div>`
      : "";
    const goneHint = notReportedAgain(f)
      ? badge("最近审核未再报告", "badge-muted").replace("<span ", '<span title="最近一次覆盖该文书的审核没有再报告此问题，可能已整改，也可能是模型本次未发现，请核对原文" ')
      : "";
    return `
      <div class="item-card ${cls}" data-action="locate-finding" data-id="${f.id}" data-finding-id="${f.id}">
        <div class="item-head">
          ${badge(sev, SEV_BADGE[sev] || "badge-muted")}
          ${badge(f.category || "其他", "badge-muted")}
          ${f.evidence_verified ? '<span class="badge badge-muted" title="仅表示引文匹配原文，问题结论仍需人工复核">引文已匹配</span>' : badge("引文未匹配", "badge-warn")}
          ${f.feedback_count ? badge(`已反馈 ${f.feedback_count} 次`, "badge-info") : ""}
          ${goneHint}
          <span class="spacer"></span>
          ${badge(FINDING_STATUS[f.status] || f.status, statusBadge)}
        </div>
        <button type="button" class="item-title" aria-label="定位原文：${esc(f.title || "")}">${esc(f.title || "定位原文")}</button>
        <div class="finding-doc${isCross ? " cross" : ""}" data-finding-doc>
          <span class="fd-label">所属文书</span>
          <span class="fd-name">${esc(docName)}</span>
          ${!isCross && f.page_index ? `<span class="fd-page">第 ${f.page_index} 页</span>` : ""}
        </div>
        <div class="item-text">${esc(f.reason || "")}</div>
        ${f.evidence ? `<div class="item-quote">${esc(f.evidence)}</div>` : ""}
        ${f.suggestion ? `<div class="item-text">修改建议：${esc(f.suggestion)}</div>` : ""}
        ${candidateHint}
        ${ruleReferenceHTML(f)}
        <div class="item-actions">
          ${prior ? `<button class="btn btn-xs btn-primary" data-action="adopt-prior" data-id="${f.id}" title="确认这就是上次处理过的那条：合并到原结论，以后同样写法不再重复出现">沿用上次结论（${prior.status === "dismissed" ? "忽略" : "确认"}）</button>` : ""}
          ${f.status !== "accepted" ? `<button class="btn btn-xs btn-primary" data-action="finding-status" data-id="${f.id}" data-status="accepted">确认问题</button>` : ""}
          ${f.status !== "dismissed" ? `<button class="btn btn-xs" data-action="finding-status" data-id="${f.id}" data-status="dismissed">误报忽略</button>` : ""}
          ${f.status !== "pending" ? `<button class="btn btn-xs" data-action="finding-status" data-id="${f.id}" data-status="pending">恢复待确认</button>` : ""}
          <button class="btn btn-xs" data-action="feedback-finding" data-id="${f.id}">反馈纠偏…</button>
        </div>
      </div>`;
  }

  function matchesDocFilter(f, filter) {
    if (!filter || filter === "all") return true;
    if (filter === "cross") return isCrossFinding(f);
    return !isCrossFinding(f) && Number(f.document_id) === Number(filter);
  }

  function docFindings(docId) {
    const all = (state.caseData && state.caseData.findings) || [];
    return all.filter((f) => matchesDocFilter(f, docId));
  }

  function filteredFindings() {
    const all = (state.caseData && state.caseData.findings) || [];
    const docScoped = all.filter((f) => matchesDocFilter(f, state.docFindingFilter));
    if (state.findingFilter === "all") return docScoped;
    return docScoped.filter((f) => f.status === state.findingFilter);
  }

  function auditInfoText() {
    const data = state.caseData || {};
    const findings = data.findings || [];
    const last = data.last_audit;
    const scopeLabel = last && last.document_id ? `聚焦文书《${esc(last.document_title || "已删除文书")}》` : "全量审核";
    const coverage = last && last.pages_total ? ` ｜ 纳入 ${last.pages_included || 0}/${last.pages_total} 页` : "";
    return last && last.status === "ok"
      ? `最近审核：${scopeLabel}${coverage} ｜ 本次发现 ${last.findings_count || 0} 条 ｜ 当前累计问题 ${findings.length} 条 ｜ 模型 ${esc(last.model || "—")} ｜ 使用技能 ${(last.skills_json || []).length} 个 ｜ 知识条款 ${(last.kb_ids_json || []).length} 条`
      : last && last.status === "no_text" ? `最近审核未执行：无有效文字层，未纳入自动审核，未生成质控结论，请勿视为审核通过。`
      : last && last.status === "failed" ? `最近审核失败：${esc(last.error_message || "未知错误")}`
      : last && last.status === "cancelled" ? "最近审核已取消：本次未写入问题，可重新点击“全量智能审核”或“审核此文书”。"
      : "尚未审核：点击右上角“全量智能审核”或文书上的“审核此文书”，将按文书技能包 + 本地知识库检索后交给大模型分析。";
  }

  function findingsHeaderHTML() {
    const data = state.caseData || {};
    const docs = data.documents || [];
    const findings = data.findings || [];
    const docFilter = state.docFindingFilter || "all";
    const docScoped = findings.filter((f) => matchesDocFilter(f, docFilter));
    const crossCount = findings.filter((f) => isCrossFinding(f)).length;
    const options = [
      `<option value="all" ${docFilter === "all" ? "selected" : ""}>全部文书（${findings.length} 条）</option>`,
      ...docs.map((d) => `<option value="${d.id}" ${Number(docFilter) === Number(d.id) ? "selected" : ""}>${esc(d.title || "未命名文书")}（${docFindings(d.id).length} 条）</option>`),
    ];
    if (crossCount) options.push(`<option value="cross" ${docFilter === "cross" ? "selected" : ""}>跨文书问题（${crossCount} 条）</option>`);
    const filterButtons = [["all", "全部"], ["pending", "待确认"], ["accepted", "已确认"], ["dismissed", "已忽略"]].map(([key, label]) => {
      const count = key === "all" ? docScoped.length : docScoped.filter((f) => f.status === key).length;
      return `<button class="chip ${state.findingFilter === key ? "active" : ""}" data-action="finding-filter" data-filter="${key}">${label} ${count}</button>`;
    }).join("");
    let note = "";
    if (docFilter === "cross") {
      note = `<div class="doc-filter-note">当前只显示跨文书问题 <button class="linklike" data-action="doc-filter-all">显示全部文书</button></div>`;
    } else if (docFilter !== "all") {
      const activeDoc = docs.find((d) => Number(d.id) === Number(docFilter)) || {};
      note = `<div class="doc-filter-note">当前只显示「${esc(activeDoc.title || "所选文书")}」的问题 <button class="linklike" data-action="doc-filter-all">显示全部文书</button></div>`;
    }
    return `
      <div class="audit-info">${auditInfoText()}</div>
      <div class="doc-filter-row">
        <label class="doc-filter-label" for="findingDocFilter">按文书查看</label>
        <select class="select inline-input doc-filter-select" id="findingDocFilter" data-change="finding-doc-filter">${options.join("")}</select>
      </div>
      ${note}
      <div class="filter-chips">${filterButtons}</div>
      <div class="row-between finding-help"><span>仅匹配引文，结论需人工复核</span>${filteredFindings().some((f) => f.status === "pending") ? '<button class="linklike" data-action="next-pending">下一条待确认 ↓</button>' : ""}</div>`;
  }

  function findingsCountText() {
    const all = (state.caseData && state.caseData.findings) || [];
    const visible = filteredFindings();
    const shown = visible.length;
    const high = visible.filter((f) => f.severity === "高").length;
    const pathFiltered = (state.docFindingFilter && state.docFindingFilter !== "all") || state.findingFilter !== "all";
    const count = pathFiltered && shown !== all.length ? `显示 ${shown} / 共 ${all.length}` : String(all.length);
    return high ? `${count} · 高 ${high}` : count;
  }

  function findingFoldKey() {
    return `${state.caseId}:${state.docFindingFilter}:${state.findingFilter}`;
  }
  mainEl.addEventListener("toggle", (event) => {
    const el = event.target;
    if (el.matches("details.low-trust") && el.isConnected) state.findingFolds.set(el.dataset.fold, el.open);
  }, true);
  function findingsListHTML() {
    const list = filteredFindings();
    const emptyHint = state.docFindingFilter !== "all"
      ? "该文书下没有符合条件的问题。<br>可切换“全部文书”查看全部问题的集合。"
      : "当前筛选下没有问题。<br>如尚未审核，请点击上方“全量智能审核”或文书上的“审核此文书”。";
    if (!list.length) return `<div class="empty-hint">${emptyHint}</div>`;
    const handled = list.filter((f) => priorDecision(f));
    const rest = list.filter((f) => !priorDecision(f));
    const verified = rest.filter((f) => f.evidence_verified);
    const unverified = rest.filter((f) => !f.evidence_verified);
    const render = (arr) => arr.map((f) => findingCardHTML(f, f.id === state.highlightFindingId)).join("");
    let html = render(verified);
    if (unverified.length) {
      const high = unverified.filter((f) => f.severity === "高");
      const key = findingFoldKey();
      const foldOpen = state.findingFolds.get(key) ?? (verified.length === 0 || high.some((f) => f.status === "pending") || unverified.some((f) => f.id === state.highlightFindingId));
      html += `<details class="low-trust" data-fold="${esc(key)}" ${foldOpen ? "open" : ""}><summary>引文未匹配 · ${unverified.length} 条 ${high.length ? badge(`高严重度 ${high.length} 条`, "badge-danger") : ""}，请核对原图</summary>${render(unverified)}</details>`;
    }
    if (handled.length) {
      const high = handled.filter((f) => f.severity === "高").length;
      html = `<details class="prior-handled" open><summary>疑似上次已处理 · ${handled.length} 条 ${high ? badge(`高严重度 ${high} 条`, "badge-danger") : ""}</summary>
        <div class="row-between prior-actions"><span class="muted xs">本次换了说法再次报告。确认是同一问题后可沿用上次结论。</span><button class="btn btn-xs" data-action="adopt-prior-all">全部沿用…</button></div>${render(handled)}</details>${html}`;
    }
    return html;
  }

  function docCountBadgeHTML(docId) {
    const all = docFindings(docId);
    const pending = all.filter((f) => f.status === "pending").length;
    const accepted = all.filter((f) => f.status === "accepted").length;
    if (pending > 0) {
      const extra = accepted > 0 ? ` · ${accepted} 已确认` : "";
      return `<span class="doc-finding-count pending">${pending} 待确认${extra}</span>`;
    }
    if (accepted > 0) return `<span class="doc-finding-count ok">${accepted} 已确认</span>`;
    if (all.length > 0) return `<span class="doc-finding-count muted">0 待确认（已忽略 ${all.length}）</span>`;
    return `<span class="doc-finding-count muted">0 条问题</span>`;
  }

  function caseHeadBadgesHTML(c, findings) {
    const pending = (findings || []).filter((f) => f.status === "pending").length;
    return `${pending ? badge(`${pending} 条待确认`, "badge-warn") : ""}${pending && c.audit_coverage === "full" ? badge("全量已审", "badge-ok") : caseAuditBadge({ ...c, findings_pending: 0 })}`;
  }

  function updateCaseHeadAndDocCounts() {
    if (!state.caseData) return;
    const c = state.caseData.case || {};
    const findings = state.caseData.findings || [];
    c.findings_pending = findings.filter((f) => f.status === "pending").length;
    c.findings_accepted = findings.filter((f) => f.status === "accepted").length;
    c.findings_dismissed = findings.filter((f) => f.status === "dismissed").length;
    const headBadges = document.getElementById("caseHeadBadges");
    if (headBadges) headBadges.innerHTML = caseHeadBadgesHTML(c, findings);
    document.querySelectorAll(".doc-item[data-doc-id]").forEach((el) => {
      const did = parseInt(el.dataset.docId, 10);
      const countEl = el.querySelector(".doc-finding-count");
      if (countEl && did) {
        const holder = document.createElement("span");
        holder.innerHTML = docCountBadgeHTML(did);
        if (holder.firstElementChild) countEl.replaceWith(holder.firstElementChild);
      }
    });
  }

  // 同类型、同标题的较早文书，通常是同一份文书在 HIS 更正后重新导出的旧版
  function olderVersionOf(doc, docs) {
    const key = (d) => `${d.doc_type || ""}|${String(d.title || "").replace(/\s+|[（(]\d+[)）]$/g, "")}`;
    return docs.filter((d) => Number(d.id) < Number(doc.id) && key(d) === key(doc)).pop() || null;
  }
  function openSupersedeModal(docId, suggestedId) {
    const docs = (state.caseData && state.caseData.documents) || [];
    const doc = docs.find((d) => Number(d.id) === Number(docId));
    const others = docs.filter((d) => Number(d.id) < Number(docId)); // 只能由后上传的替换先上传的，防止旧版反过来盖掉新版
    if (!doc || !others.length) { toast("当前病例没有可替换的其他文书，请先上传更正后的新版 PDF", "err"); return; }
    others.sort((a, b) => Number(b.doc_type === doc.doc_type) - Number(a.doc_type === doc.doc_type) || b.id - a.id);
    const picked = suggestedId || others[0].id;
    openModal({
      title: "用此文书替换旧版",
      body: `<div class="modal-note">《${esc(doc.title)}》作为更正后的新版。旧版不再参与审核、统计和导出，原件保留备查；旧版上已确认、已忽略的问题转到新版，重新审核后可对照是否已整改；旧版的待确认问题会清除。</div>
        <div class="field"><label>被替换的旧版</label><select class="select" id="ssOld">${others.map((d) => `<option value="${d.id}" ${Number(d.id) === Number(picked) ? "selected" : ""}>${esc(d.title)}（${esc(docTypeName(d.doc_type))} · ${d.page_count} 页 · 上传于 ${esc(fmtTime(d.created_at))}）</option>`).join("")}</select></div>`,
      footer: `<button class="btn" data-action="close-modal">取消</button><button class="btn btn-primary" id="ssSubmit">替换旧版</button>`,
      onMount: (mask) => mask.querySelector("#ssSubmit").addEventListener("click", async () => {
        const caseId = state.caseId;
        const seq = routeSeq;
        try {
          const res = await apiJson(`/api/documents/${doc.id}/supersede`, "POST", { old_document_id: Number(mask.querySelector("#ssOld").value) });
          closeModal(mask);
          toast(`已替换旧版，保留人工结论 ${res.kept_findings} 条。请点击“审核此文书”核对是否已整改`);
          state.selectedDocId = doc.id;
          state.pageIndex = 1;
          const loaded = await loadCaseData(caseId, { routeSeq: seq });
          if (loaded) renderCasePage();
        } catch (err) { toast(err.message, "err"); }
      }),
    });
  }
  function supersededHTML(list) {
    if (!list || !list.length) return "";
    return `<details class="old-versions"><summary>历史旧版 ${list.length} 份（不参与审核）</summary>${list.map((d) => `<div class="old-version"><a href="/api/documents/${d.id}/pages/1/image" target="_blank" rel="noopener">${esc(d.title)}</a><span class="muted xs">${esc(fmtTime(d.superseded_at))} 替换</span><button class="linklike" data-action="delete-doc" data-id="${d.id}" data-old="1">删除</button></div>`).join("")}</details>`;
  }

  function renderCasePage() {
    const data = state.caseData;
    if (!data) return;
    if (!state.selectedDocId || !state.pageDetail) {
      state.fullscreen = false;
      document.body.style.overflow = "";
    }
    const c = data.case;
    const docs = data.documents || [];
    const findings = data.findings || [];
    const docItems = docs.map((d) => `
      <div class="doc-item ${d.id === state.selectedDocId ? "active" : ""}" data-doc-id="${d.id}">
        <button class="doc-select-btn" data-action="select-doc" data-id="${d.id}" title="${esc(d.parse_note || "查看该文书原文及对应问题")}">
          <div class="doc-title">${esc(d.title || "未命名文书")}</div>
          <div class="doc-sub">
            <span class="doc-type-tag${d.doc_type ? "" : " unset"}" title="自动识别的文书类别，可在下方“编辑类别”修改">${esc(docTypeName(d.doc_type))}</span>
            <span>${d.page_count || 0} 页</span>
            ${docCountBadgeHTML(d.id)}
          </div>
        </button>
        <div class="doc-actions">
          <button class="btn btn-xs btn-primary" data-action="audit-doc" data-id="${d.id}" title="只审核这份文书，不审核其他文书">审核此文书</button>
          <button class="linklike" data-action="edit-doc-type" data-id="${d.id}" title="自动识别的类别有误时，可在这里重新选择">编辑类别</button>
          <button class="linklike" data-action="move-doc" data-id="${d.id}" title="患者归属识别错了？把这份文书移动到另一个病例">移动病例</button>
          ${docs.some((x) => Number(x.id) < Number(d.id)) ? `<button class="linklike" data-action="supersede-doc" data-id="${d.id}" title="HIS 更正后重新导出的新版？用它替换旧版，并保留已处理的结论">替换旧版</button>` : ""}
          <button class="btn btn-xs btn-ghost" data-action="delete-doc" data-id="${d.id}">删除</button>
        </div>
        ${olderVersionOf(d, docs) ? `<div class="version-hint">与较早上传的《${esc(olderVersionOf(d, docs).title)}》同名同类，若是更正后的新版，请<button class="linklike" data-action="supersede-doc" data-id="${d.id}" data-old="${olderVersionOf(d, docs).id}">替换旧版</button>，否则两份会同时审核。</div>` : ""}
      </div>`).join("");
    mainEl.innerHTML = `
      <div class="case-head">
        <div class="row-between">
          <div>
            <div class="row" style="gap:6px;">
              <button class="btn btn-ghost btn-sm" data-action="back-cases">← 病例列表</button>
              <h1>${esc(c.case_code)}　${esc(c.patient_name || "（未填姓名）")}</h1>
              <span id="caseHeadBadges" class="row" style="gap:6px;">${caseHeadBadgesHTML(c, findings)}</span>
            </div>
            <div class="muted xs" style="margin-top:3px;">住院号 ${esc(c.inpatient_no || "—")} · 床号 ${esc(c.bed_no || "—")} · 科室 ${esc(c.department || "—")} · 入院日期 ${esc(c.admission_date || "—")}　<button class="linklike" data-action="edit-case-info">识别有误？编辑患者信息</button></div>
          </div>
          <div class="row">
            <button class="btn btn-primary" data-action="audit-case" title="审核本病例全部文书">全量智能审核</button>
            <input id="pdfUpload" type="file" multiple accept=".pdf,application/pdf" style="display:none">
          </div>
        </div>
      </div>
      ${state.lastAuditBanner ? `<div class="audit-result-banner">${esc(state.lastAuditBanner)}</div>` : ""}
      <div class="detail-grid${state.focusDoc ? " focus-mode" : ""}">
        <div class="panel doc-panel">
          <div class="panel-head"><span>文书 <span class="count">${docs.length}</span></span><button class="linklike" data-action="upload-pdf" title="上传 HIS 导出的护理文书 PDF（支持一次多选）">＋ 上传</button></div>
          <div class="panel-body">
            ${docs.length ? "" : `<button class="btn btn-sm btn-primary" data-action="upload-pdf" style="width:100%;margin-bottom:8px;">＋ 上传 PDF 文书</button>`}
            <div class="doc-list">
              ${docItems || '<div class="empty-hint">还没有文书。<br>上传 HIS 导出的护理文书 PDF（支持一次多选）。</div>'}
            </div>
            ${supersededHTML(data.superseded_documents)}
          </div>
        </div>
        ${previewHTML()}
        <div class="panel">
          <div class="panel-head"><span>问题清单 <span class="count" id="findingsCountLabel">${findingsCountText()}</span></span><button class="linklike" data-action="feedback-missed">＋ 反馈漏检</button></div>
          <div class="findings-header" id="findingsHeader">${findingsHeaderHTML()}</div>
          <div class="right-body" id="findingsList">${findingsListHTML()}</div>
        </div>
      </div>`;
    if (state.busyBatch) syncBatchControls();
    const centerPanel = document.getElementById("centerPanel");
    bindPreviewImageState(centerPanel);
    if (state.highlightFindingId) {
      const scrollHighlight = () => {
        const hit = centerPanel && centerPanel.querySelector(".block-box.hit");
        const stage = centerPanel && centerPanel.querySelector(".preview-stage");
        if (hit && stage) {
          const hr = hit.getBoundingClientRect();
          const sr = stage.getBoundingClientRect();
          if (hr.height && (hr.top < sr.top || hr.bottom > sr.bottom)) {
            stage.scrollTop = Math.max(0, stage.scrollTop + (hr.top - sr.top) - Math.max(16, (stage.clientHeight - hr.height) / 2));
          }
        }
        const activeCard = document.querySelector("#findingsList .item-card.active");
        if (activeCard && typeof activeCard.scrollIntoView === "function") {
          activeCard.scrollIntoView({ block: "nearest" });
        }
      };
      const previewImg = centerPanel && centerPanel.querySelector(".preview-frame img");
      if (previewImg && !(previewImg.complete && previewImg.naturalWidth > 0)) {
        previewImg.addEventListener("load", () => requestAnimationFrame(scrollHighlight), { once: true });
      }
      requestAnimationFrame(scrollHighlight);
    }
  }

  function changeZoom(direction) {
    const steps = [100, 125, 150, 175, 200, 250];
    const cur = Math.max(100, Math.min(250, Number(state.zoom) || 100));
    if (direction === "in") state.zoom = steps.find((z) => z > cur) || 250;
    else if (direction === "out") state.zoom = [...steps].reverse().find((z) => z < cur) || 100;
    else state.zoom = 100;
    updatePreviewPanel(false);
  }

  function toggleFocusDoc() {
    state.focusDoc = !state.focusDoc;
    const grid = document.querySelector(".detail-grid");
    if (grid) grid.classList.toggle("focus-mode", state.focusDoc);
    updatePreviewPanel(true);
  }

  function toggleFullscreen(force) {
    state.fullscreen = typeof force === "boolean" ? force : !state.fullscreen;
    document.body.style.overflow = state.fullscreen ? "hidden" : "";
    updatePreviewPanel(false);
  }

  function updatePreviewPanel(keepStageScroll, retryStamp) {
    const old = document.getElementById("centerPanel");
    if (!old) {
      renderCasePage();
      return;
    }
    const stage = old.querySelector(".preview-stage");
    const oldScroll = stage ? stage.scrollTop : 0;
    const holder = document.createElement("div");
    holder.innerHTML = previewHTML(retryStamp);
    const fresh = holder.firstElementChild;
    if (!fresh) return;
    old.replaceWith(fresh);
    bindPreviewImageState(fresh);
    if (keepStageScroll) {
      const ns = fresh.querySelector(".preview-stage");
      if (ns) ns.scrollTop = oldScroll;
    }
    const scrollToHit = () => {
      const hit = fresh.querySelector(".block-box.hit");
      const stage = fresh.querySelector(".preview-stage");
      if (!hit || !stage) return;
      const hr = hit.getBoundingClientRect();
      const sr = stage.getBoundingClientRect();
      if (!hr.height) return;
      if (hr.top < sr.top || hr.bottom > sr.bottom) {
        stage.scrollTop = Math.max(0, stage.scrollTop + (hr.top - sr.top) - Math.max(16, (stage.clientHeight - hr.height) / 2));
      }
    };
    const previewImg = fresh.querySelector(".preview-frame img");
    if (previewImg && !(previewImg.complete && previewImg.naturalWidth > 0)) {
      previewImg.addEventListener("load", () => requestAnimationFrame(scrollToHit), { once: true });
    } else {
      requestAnimationFrame(scrollToHit);
    }
    document.querySelectorAll(".doc-item").forEach((el) => {
      el.classList.toggle("active", Number(el.dataset.docId) === Number(state.selectedDocId));
    });
  }

  function openDocTypeModal(docId) {
    const docs = (state.caseData && state.caseData.documents) || [];
    const doc = docs.find((d) => Number(d.id) === Number(docId));
    if (!doc) { toast("文书不存在，请刷新页面后重试", "err"); return; }
    openModal({
      title: "编辑文书类别",
      body: `
        <div class="modal-note">系统自动识别该文书的类别为 <strong>${esc(docTypeName(doc.doc_type))}</strong>。如识别不准确，可在这里重新选择；保存后只修改类别标记，不会改动文书内容。</div>
        <div class="field"><label>文书</label><input class="input" value="${esc(doc.title || "未命名文书")}" disabled></div>
        <div class="field" style="margin-top:10px;"><label>文书类别</label><select class="select" id="dtSelect">${docTypeOptions(doc.doc_type, true)}</select></div>`,
      footer: `<button class="btn" data-action="close-modal">取消</button><button class="btn btn-primary" id="dtSave">保存类别</button>`,
      onMount: (mask) => {
        mask.querySelector("#dtSave").addEventListener("click", async () => {
          const targetCaseId = state.caseId;
          const targetRouteSeq = routeSeq;
          try {
            await apiJson(`/api/documents/${doc.id}`, "PATCH", { doc_type: mask.querySelector("#dtSelect").value || null });
            closeModal(mask);
            toast("文书类别已更新");
            const loaded = await loadCaseData(targetCaseId, { routeSeq: targetRouteSeq });
            if (loaded) renderCasePage();
          } catch (err) { toast(err.message, "err"); }
        });
      },
    });
  }

  async function openMoveDocModal(docId) {
    const docs = (state.caseData && state.caseData.documents) || [];
    const doc = docs.find((d) => Number(d.id) === Number(docId));
    if (!doc) { toast("文书不存在，请刷新页面后重试", "err"); return; }
    let cases = [];
    try {
      cases = (await api("/api/cases")).cases || [];
    } catch (err) { toast(err.message, "err"); return; }
    const targets = cases.filter((c) => Number(c.id) !== Number(state.caseId));
    if (!targets.length) {
      toast("没有其他病例可移动，请先在首页手动新建目标病例或上传对应患者文书", "err");
      return;
    }
    const cur = (state.caseData && state.caseData.case) || {};
    openModal({
      title: "移动文书到其他病例",
      body: `<div class="modal-note">文书《${esc(doc.title || "未命名文书")}》当前归属病例 <strong>${esc(cur.case_code || "")} ${esc(cur.patient_name || "")}</strong>。如患者归属识别有误，可移动到其他病例；该文书直接关联的问题会一并迁移，旧病例中依赖该文书的跨文书结论会清理。</div>
        <div class="field"><label>目标病例</label><select class="select" id="mdTarget">${targets.map((c) => `<option value="${c.id}">${esc(c.case_code || "")} ${esc(c.patient_name || "（未填姓名）")}（住院号 ${esc(c.inpatient_no || "—")} · ${c.documents || 0} 份文书）</option>`).join("")}</select></div>`,
      footer: `<button class="btn" data-action="close-modal">取消</button><button class="btn btn-primary" id="mdSubmit">移动</button>`,
      onMount: (mask) => {
        mask.querySelector("#mdSubmit").addEventListener("click", async () => {
          const target = parseInt(mask.querySelector("#mdTarget").value, 10);
          const targetCaseId = state.caseId;
          const targetRouteSeq = routeSeq;
          try {
            await apiJson(`/api/documents/${doc.id}`, "PATCH", { case_id: target });
            closeModal(mask);
            toast("文书已移动到目标病例");
            if (state.view === "case" && Number(state.caseId) === Number(targetCaseId) && Number(state.selectedDocId) === Number(doc.id)) {
              state.selectedDocId = null;
              state.highlightFindingId = null;
            }
            const loaded = await loadCaseData(targetCaseId, { routeSeq: targetRouteSeq });
            if (loaded) renderCasePage();
          } catch (err) { toast(err.message, "err"); }
        });
      },
    });
  }

  function updateFindingsList(resetScroll) {
    const header = document.getElementById("findingsHeader");
    if (header) header.innerHTML = findingsHeaderHTML();
    const countLabel = document.getElementById("findingsCountLabel");
    if (countLabel) countLabel.textContent = findingsCountText();
    const holder = document.getElementById("findingsList");
    if (holder) {
      const keep = holder.scrollTop;
      const fold = holder.querySelector("details.low-trust");
      if (fold) state.findingFolds.set(fold.dataset.fold, fold.open);
      holder.innerHTML = findingsListHTML();
      holder.scrollTop = resetScroll ? 0 : keep;
    }
  }

  async function selectDocument(docId, pageIndex) {
    const docs = (state.caseData && state.caseData.documents) || [];
    const doc = docs.find((d) => d.id === docId);
    const page = pageIndex || 1;
    if (!doc) return;
    const loaded = await loadPageDetail(docId, page);
    if (!loaded) return;
    state.highlightFindingId = null;
    state.docFindingFilter = doc.id;
    updatePreviewPanel(false);
    updateFindingsList(true);
  }

  async function gotoPage(pageIndex) {
    if (!state.selectedDocId) return;
    const docs = (state.caseData && state.caseData.documents) || [];
    const doc = docs.find((d) => d.id === state.selectedDocId);
    if (!doc) return;
    const max = doc.page_count || 1;
    const target = Math.max(1, Math.min(max, pageIndex));
    if (target === state.pageIndex) return;
    const loaded = await loadPageDetail(state.selectedDocId, target);
    if (!loaded) return;
    state.highlightFindingId = null;
    updatePreviewPanel(false);
    updateFindingsList(false);
  }

  async function locateFinding(findingId) {
    const f = ((state.caseData && state.caseData.findings) || []).find((x) => x.id === findingId);
    if (!f) return;
    let viewChanged = false;
    const target = findingTargets(f)[0];
    const targetDocId = Number(target?.document_id);
    const targetPage = Number(target?.page);
    if (targetDocId && targetPage) {
      viewChanged = Number(targetDocId) !== Number(state.selectedDocId) || Number(targetPage) !== Number(state.pageIndex);
      if (viewChanged) {
        const loaded = await loadPageDetail(targetDocId, targetPage);
        if (!loaded) return;
      } else {
        ++pageLoadSeq;
      }
    } else {
      ++pageLoadSeq;
      toast(`该${isCrossFinding(f) ? "跨文书" : ""}问题未定位到有效文书页码，请对照证据人工核对`);
    }
    state.highlightFindingId = f.id;
    updatePreviewPanel(!viewChanged);
    document.querySelectorAll("#findingsList .item-card").forEach((el) => {
      el.classList.toggle("active", Number(el.dataset.id) === Number(f.id));
    });
  }

  async function nextPendingFinding() {
    const list = filteredFindings();
    const ordered = [...list.filter((f) => f.evidence_verified), ...list.filter((f) => !f.evidence_verified)];
    const start = ordered.findIndex((f) => f.id === state.highlightFindingId) + 1;
    const next = [...ordered.slice(start), ...ordered.slice(0, start)].find((f) => f.status === "pending");
    if (!next) return;
    const card = mainEl.querySelector(`[data-finding-id="${next.id}"]`);
    const fold = card?.closest("details");
    if (fold) fold.open = true;
    card?.querySelector(".item-title")?.focus();
    await locateFinding(next.id);
  }

  async function setFindingStatus(id, status) {
    try {
      const res = await apiJson(`/api/findings/${id}`, "PATCH", { status });
      const findings = (state.caseData && state.caseData.findings) || [];
      const idx = findings.findIndex((x) => x.id === id);
      if (idx >= 0 && res.finding) findings[idx] = res.finding;
      const restoreFocus = document.activeElement?.closest?.("[data-finding-id]")?.dataset.findingId === String(id);
      updateFindingsList(false);
      if (restoreFocus) {
        const title = mainEl.querySelector(`[data-finding-id="${id}"] .item-title`);
        (title || mainEl.querySelector('[data-action="next-pending"], .filter-chips .active'))?.focus({ preventScroll: true });
      }
      updateCaseHeadAndDocCounts();
      toast("已更新问题状态");
    } catch (err) { toast(err.message, "err"); }
  }

  function openCaseInfoModal() {
    const c = state.caseData && state.caseData.case;
    if (!c) return;
    openModal({
      title: "编辑患者信息",
      body: `
        <div class="modal-note">这些信息由 PDF 自动识别，识别有误可在这里修改。修改后如需按新信息重新质检，请点击“全量智能审核”或文书上的“审核此文书”。</div>
        <div class="form-grid">
          <div class="field"><label>患者姓名</label><input class="input" id="ciName" value="${esc(c.patient_name || "")}"></div>
          <div class="field"><label>住院号</label><input class="input" id="ciNo" value="${esc(c.inpatient_no || "")}"></div>
          <div class="field"><label>科室</label><input class="input" id="ciDept" value="${esc(c.department || "")}"></div>
          <div class="field"><label>床号</label><input class="input" id="ciBed" value="${esc(c.bed_no || "")}"></div>
          <div class="field"><label>入院日期</label><input class="input" id="ciAdm" type="date" value="${esc((c.admission_date || "").slice(0, 10))}"></div>
        </div>`,
      footer: `<button class="btn" data-action="close-modal">取消</button><button class="btn btn-primary" id="ciSave">保存</button>`,
      onMount: (mask) => {
        mask.querySelector("#ciSave").addEventListener("click", async () => {
          const targetCaseId = c.id;
          const targetRouteSeq = routeSeq;
          try {
            await apiJson(`/api/cases/${c.id}`, "PATCH", {
              patient_name: mask.querySelector("#ciName").value.trim(),
              inpatient_no: mask.querySelector("#ciNo").value.trim(),
              department: mask.querySelector("#ciDept").value.trim(),
              bed_no: mask.querySelector("#ciBed").value.trim(),
              admission_date: mask.querySelector("#ciAdm").value.trim(),
            });
            closeModal(mask);
            toast("患者信息已保存");
            const loaded = await loadCaseData(targetCaseId, { routeSeq: targetRouteSeq });
            if (loaded) renderCasePage();
          } catch (err) { toast(err.message, "err"); }
        });
      },
    });
  }

  async function importPdfsAndAudit(files) {
    if (!files || !files.length) return;
    if (state.busyBatch) { toast(batchConflict, "err"); return; }
    const fd = new FormData();
    Array.from(files).forEach((f) => fd.append("files", f, f.name));
    try {
      const res = await withBusy("正在解析 PDF、自动识别患者信息并建立病例（新病例自动质检；归并到已有病例的文书由你选择审核）…", async () => {
        const resp = await fetch("/api/import", { method: "POST", body: fd });
        const data = await resp.json().catch(() => null);
        if (!resp.ok) {
          const detail = ((data && data.errors) || []).map((e) => `${e.name}：${e.error}`).join("\n");
          throw new Error((data && data.error) || detail || `导入失败（${resp.status}）`);
        }
        if (!data) throw new Error("导入失败：服务返回内容为空");
        if (!(data.cases || []).length && !(data.warnings || []).length && (data.errors || []).length) {
          return { data, auditErrors: [], cancelled: false, skipped: 0 };
        }
        const auditErrors = [];
        let skipped = 0;
        let cancelled = false;
        let skippedCurrent = 0;
        let successCount = 0;
        let skipCount = 0;
        let failedCount = 0;
        let processedCount = 0;
        const newCases = (data.cases || []).filter((entry) => entry.created_case);
        let audited = 0;
        for (const entry of data.cases || []) {
          // 归并到已有病例时不自动全量审核，避免消耗大量 tokens，由用户在病例页选择审核哪份文书
          if (!entry.created_case) { skipped += 1; continue; }
          if (state.stopBatch) break;
          audited += 1;
          // 点击后仅锁定本例的跳过按钮，下一例仍可继续单独跳过。
          const skipButton = document.getElementById("busyCancel");
          if (skipButton) skipButton.disabled = false;
          const taskId = genTaskId();
          state.currentAuditTaskId = taskId;
          document.getElementById("busyCancelAll").classList.toggle("hidden", newCases.length < 2);
          updateBusyProgress({
            stage: "audit", batch_index: audited, batch_total: newCases.length,
            batch_success: successCount, batch_skipped: skipCount, batch_failed: failedCount, batch_processed: processedCount,
          });
          busyText.textContent = `正在智能审核第 ${audited}/${newCases.length} 个新病例：${entry.case.case_code || ""} ${entry.case.patient_name || ""}（模型可能耗时 1-2 分钟；“跳过当前病例”将继续审核其余病例，“停止全部”终止队列）…`;
          try {
            const auditedRes = await apiJson(`/api/cases/${entry.case.id}/audit`, "POST", {
              task_id: taskId,
              batch_index: audited,
              batch_total: newCases.length,
              batch_success: successCount,
              batch_skipped: skipCount,
              batch_failed: failedCount,
              batch_processed: processedCount,
            });
            if (auditedRes && auditedRes.cancelled) {
              cancelled = true;
              skippedCurrent += 1;
              skipCount += 1;
              processedCount += 1;
              auditErrors.push(`${entry.case.case_code || ""} ${entry.case.patient_name || ""}：${state.stopBatch ? "已停止全部剩余审核" : "已跳过当前病例，继续审核其余病例"}`);
              if (state.stopBatch) break;
              continue;
            }
            if (auditedRes && auditedRes.result && auditedRes.result.no_text) {
              skipCount += 1;
              processedCount += 1;
              auditErrors.push(`${entry.case.case_code || ""} ${entry.case.patient_name || ""}：${auditedRes.result.message || "无有效文字层，未纳入自动审核"}`);
              continue;
            }
            successCount += 1;
            processedCount += 1;
          } catch (err) {
            if (String(err.message || "").includes("审核已取消")) {
              cancelled = true;
              skippedCurrent += 1;
              skipCount += 1;
              processedCount += 1;
              auditErrors.push(`${entry.case.case_code || ""} ${entry.case.patient_name || ""}：${state.stopBatch ? "已停止全部剩余审核" : "已跳过当前病例，继续审核其余病例"}`);
              if (state.stopBatch) break;
              continue;
            }
            failedCount += 1;
            processedCount += 1;
            auditErrors.push(`${entry.case.case_code || ""} ${entry.case.patient_name || ""}：${err.message}`);
          } finally {
            if (state.currentAuditTaskId === taskId) state.currentAuditTaskId = null;
          }
        }
        return { data, auditErrors, skipped, cancelled, skippedCurrent, stopped: state.stopBatch, auditSuccess: successCount, auditSkipped: skipCount, auditFailed: failedCount, auditProcessed: processedCount };
      }, { cancellable: true, batch: true });
      const data = res.data;
      const errs = data.errors || [];
      const warnings = data.warnings || [];
      const duplicates = data.duplicates || [];
      if (data.cases && data.cases.length) {
        const docCount = data.cases.reduce((n, c) => n + ((c.documents || []).length), 0);
        await loadOverview();
        state.cases = (await api("/api/cases")).cases || [];
        state.casePage = 1;
        state.caseKeyword = "";
        state.caseFilter = "all";
        const bits = [`已导入 ${docCount} 份 PDF，自动建立/归并 ${data.cases.length} 个病例`];
        if (duplicates.length) bits.push(`跳过重复 ${duplicates.length} 份`);
        if (res.skipped) bits.push("归并到已有病例的文书未自动审核，请选择“审核此文书”或“全量智能审核”");
        if (res.auditProcessed) {
          const auditBits = [`审核成功 ${res.auditSuccess || 0} 个`];
          if (res.auditSkipped) auditBits.push(`跳过 ${res.auditSkipped} 个`);
          if (res.auditFailed) auditBits.push(`失败 ${res.auditFailed} 个`);
          bits.push(`新病例审核：${auditBits.join("、")}`);
        }
        if (res.stopped) bits.push("已停止剩余病例审核");
        else if (res.cancelled) bits.push(`已跳过 ${res.skippedCurrent} 个病例`);
        if (state.view === "cases") {
          if (data.cases.length === 1) {
            const firstNew = (data.cases[0].documents || [])[0];
            state.selectedDocId = firstNew ? firstNew.id : null;
            state.pageIndex = 1;
            state.highlightFindingId = null;
            state.findingFilter = "all";
            state.docFindingFilter = "all";
            state.lastAuditBanner = null;
            navigate(`#/case/${data.cases[0].case.id}`);
          } else {
            renderCases();
          }
        } else if (state.view === "case" || state.view === "rectification") {
          // 仅病例和整改页需要更新审核结果，不重绘其他页面未保存的输入。
          await handleRoute();
        }
        toast(bits.join("；"));
      } else if (warnings.length && !errs.length) {
        await loadOverview();
        state.cases = (await api("/api/cases")).cases || [];
        state.casePage = 1;
        state.caseKeyword = "";
        state.caseFilter = "all";
        if (state.view === "cases") renderCases();
      } else if (errs.length) {
        toast("导入失败，请查看错误明细", "err");
      }
      const noticeLines = [];
      if (errs.length) {
        noticeLines.push("【导入失败的文件】");
        errs.forEach((e) => noticeLines.push(`• ${e.name}：${e.error}`));
      }
      if (warnings.length) {
        noticeLines.push("【导入提醒】");
        warnings.forEach((w) => noticeLines.push(`• ${w.name}：${w.message}`));
      }
      const realAuditErrors = res.auditErrors.length - (res.skippedCurrent || 0);
      if (res.auditErrors.length) {
        noticeLines.push("【智能审核未完成】");
        res.auditErrors.forEach((e) => noticeLines.push(`• ${e}`));
      }
      if (noticeLines.length) {
        const hasFailure = !!errs.length || realAuditErrors > 0;
        showNoticeModal(hasFailure ? "导入/审核结果（有失败项）" : "导入完成（有提醒）", noticeLines, hasFailure ? "err" : "note");
      }
    } catch (err) {
      toast(err.message, "err");
      showErrorModal("导入失败", err.message);
    }
  }

  async function uploadPdfs(files) {
    if (!files || !files.length || !state.caseId) return;
    if (state.busyBatch) { toast(batchConflict, "err"); return; }
    const caseId = state.caseId;
    const fd = new FormData();
    Array.from(files).forEach((file) => fd.append("files", file, file.name));
    try {
      const res = await withBusy("正在解析 PDF、识别姓名与病案号并核对患者归属（文字型 PDF 不调用 OCR）…", async () => {
        const resp = await fetch(`/api/cases/${caseId}/documents`, { method: "POST", body: fd });
        const data = await resp.json().catch(() => null);
        if (!resp.ok) throw new Error((data && data.error) || `上传失败（${resp.status}）`);
        if (!data) throw new Error("上传失败：服务返回内容为空");
        return data;
      });
      const attached = res.documents || [];
      const reassigned = res.reassigned || [];
      const warnings = res.warnings || [];
      const errors = res.errors || [];
      const stillOnCase = () => state.view === "case" && Number(state.caseId) === Number(caseId);
      if (attached.length) {
        toast(`已上传 ${attached.length} 份 PDF 到原病例${errors.length ? `，${errors.length} 个失败` : ""}`);
      } else if (reassigned.length) {
        toast(`已识别并分离 ${reassigned.length} 份其他患者的文书，未归入当前病例`);
      }
      if (stillOnCase()) {
        if (attached.length) {
          state.selectedDocId = attached[0].id;
          state.pageIndex = 1;
          state.docFindingFilter = "all";
        }
        const loaded = await loadCaseData(caseId);
        if (loaded && stillOnCase()) renderCasePage();
      }

      // 合并上传成功、失败、重复跳过提醒和其他患者文书去向到一个结果弹窗，避免互相覆盖
      const sections = [];
      if (attached.length) {
        const names = attached.map((d) => esc(d.title || d.original_name || "新文书")).join("、");
        const promptText = attached.length === 1
          ? `新文书《${names}》已归入当前病例。是否立即对该文书执行单文书聚焦审核？`
          : `已成功上传 ${attached.length} 份新文书（${names}）到当前病例。全量审核将包含本次新上传及病例中已有的全部文书。`;
        sections.push(`<div class="modal-note">${promptText}</div>`);
      }
      if (reassigned.length) {
        const curCase = stillOnCase() && state.caseData ? state.caseData.case : null;
        const curName = curCase && curCase.patient_name ? esc(curCase.patient_name) : `病例 #${caseId}`;
        const items = reassigned.map((r) => {
          const identity = r.identity || {};
          const c = r.case || {};
          const doc = r.document || {};
          const name = identity.patient_name || c.patient_name || "未识别姓名";
          const no = identity.inpatient_no || c.inpatient_no || "未识别病案号";
          const action = r.created_case ? "已新建独立病例记录" : "已归入对应患者的已有病例记录";
          return `<li><strong>${esc(doc.title || doc.original_name || "未命名文书")}</strong>：识别为患者 <strong>${esc(name)}</strong>（病案号 ${esc(no)}），与当前患者${curName}不一致，${action} <strong>${esc(c.case_code || "")}</strong>。</li>`;
        }).join("");
        sections.push(`<div class="modal-warn">以下文书未归入当前病例，已单独保存（可在工作台进入对应病例查看）：</div><ul class="modal-list">${items}</ul>`);
      }
      if (warnings.length) {
        const items = warnings.map((w) => `<li>${esc(w.name || "文件")}：${esc(w.message || w.error || "已跳过")}</li>`).join("");
        sections.push(`<div class="modal-note"><strong>上传提醒（未重复上传）</strong></div><ul class="modal-list">${items}</ul>`);
      }
      if (errors.length) {
        const items = errors.map((e) => `<li>${esc(e.name || "文件")}：${esc(e.error || "上传失败")}</li>`).join("");
        sections.push(`<div class="modal-warn"><strong>上传失败</strong></div><ul class="modal-list">${items}</ul>`);
      }

      const title = errors.length
        ? "上传结果（部分失败）"
        : (attached.length ? "上传完成，是否立即审核？" : "上传结果提醒");
      const footer = attached.length
        ? `<button class="btn" data-action="close-modal">稍后审核</button><button class="btn btn-primary" id="uploadAuditNow">${attached.length === 1 ? "立即审核该文书" : "审核整个病例（含已有文书）"}</button>`
        : `<button class="btn btn-primary" data-action="close-modal">知道了</button>`;
      openModal({
        title,
        wide: sections.length > 1 || reassigned.length > 0,
        body: sections.join("") || '<div class="modal-note">没有新增文书。</div>',
        footer,
        onMount: (mask) => {
          const btn = mask.querySelector("#uploadAuditNow");
          if (btn) {
            btn.addEventListener("click", async () => {
              closeModal(mask);
              await runCaseAudit(attached.length === 1 ? attached[0].id : null, caseId);
            });
          }
        },
      });
    } catch (err) {
      toast(err.message, "err");
      showErrorModal("上传失败", err.message);
    }
  }

  async function runCaseAudit(documentId, targetCaseId) {
    if (state.busyBatch) { toast(batchConflict, "err"); return; }
    const caseId = Number(targetCaseId || state.caseId);
    if (!caseId) return;
    const docId = documentId ? Number(documentId) : null;
    const stillOnCase = () => state.view === "case" && Number(state.caseId) === caseId;
    let doc = null;
    if (docId) {
      if (stillOnCase() && state.caseData) {
        doc = (state.caseData.documents || []).find((d) => Number(d.id) === docId) || null;
      }
      if (!doc) {
        try {
          const detail = await api(`/api/cases/${caseId}`);
          doc = (detail.documents || []).find((d) => Number(d.id) === docId) || null;
        } catch (err) {
          toast(err.message || "病例信息加载失败", "err");
          return;
        }
      }
      if (!doc) { toast("文书不存在，请刷新页面后重试", "err"); return; }
    }
    const docTitle = doc ? (doc.title || "未命名文书") : "";
    const taskId = genTaskId();
    try {
      const res = await withBusy(
        doc
          ? `正在聚焦审核《${docTitle}》并调用大模型（实时输出见下方）…`
          : "正在组装全量病例摘要、技能包与知识库条款并调用大模型（实时输出见下方）…",
        () => apiJson(`/api/cases/${caseId}/audit`, "POST", { ...(doc ? { document_id: doc.id } : {}), task_id: taskId }),
        { cancellable: true, taskId }
      );
      if (res && res.cancelled) {
        toast("已取消本次审核");
        return;
      }
      const r = res.result || {};
      if (r.no_text) {
        const msg = r.message || "无有效文字层，未纳入自动审核，请人工核对原图。";
        toast(msg, "err");
        state.lastAuditBanner = `审核未执行：${msg}（没有任何文字页被纳入审核，请勿视为审核通过）`;
        if (stillOnCase()) {
          const loaded = await loadCaseData(caseId);
          if (loaded && stillOnCase()) renderCasePage();
        }
        return;
      }
      const newCount = r.new_findings_count != null ? r.new_findings_count : (r.findings_count || 0);
      const matchedCount = r.matched_findings_count || 0;
      const removedCount = r.removed_findings_count || 0;
      const runCount = r.run_findings_count != null ? r.run_findings_count : newCount;
      const totalCount = r.findings_count || 0;
      const coverage = r.pages_total ? ` ｜ 纳入 ${r.pages_included || 0}/${r.pages_total} 页` : "";
      const scopeText = doc ? `《${docTitle}》审核完成` : "全量审核完成";
      const omitted = (r.kb_omitted || []).length;
      const changedText = `${doc ? `本次该文书发现 ${runCount} 条` : `本次发现 ${runCount} 条`}（新增 ${newCount}${matchedCount ? ` / 命中已有 ${matchedCount}` : ""}${removedCount ? ` / 清理已消失 ${removedCount}` : ""}${r.suppressed_findings_count ? ` / 已忽略不再提示 ${r.suppressed_findings_count}` : ""}）${omitted ? `，知识条款过长，有 ${omitted} 条未送审` : ""}`;
      toast(`${scopeText}：${changedText}，当前病例累计 ${totalCount} 条问题${coverage}`);
      if (stillOnCase()) {
        state.lastAuditBanner = `${scopeText} ｜ 模型 ${r.model || "—"}${coverage} ｜ ${changedText} ｜ 当前病例累计 ${totalCount} 条问题`;
        state.highlightFindingId = null;
        state.findingFilter = "all";
        state.docFindingFilter = doc ? doc.id : "all";
        if (doc) state.selectedDocId = doc.id;
        state.pageIndex = 1;
        const loaded = await loadCaseData(caseId);
        if (loaded && stillOnCase()) renderCasePage();
      } else {
        try { await loadOverview(); } catch (e) { /* ignore */ }
      }
    } catch (err) {
      if (String(err.message || "").includes("审核已取消")) {
        toast("已取消本次审核");
        return;
      }
      toast(err.message, "err");
      showErrorModal(doc ? `《${docTitle}》智能审核失败` : "全量智能审核失败", err.message);
    }
  }

  // ------------------------------------------------------------------ 反馈中心
  function renderFeedback() {
    const items = state.feedback || [];
    const filters = [["", "全部"], ["pending", "待处理"], ["processed", "已处理"], ["dismissed", "已忽略"]];
    const chips = filters.map(([key, label]) => `<button class="chip ${state.feedbackFilter === key ? "active" : ""}" data-action="feedback-filter" data-filter="${key}">${label}</button>`).join("");
    const cards = items.map((f) => `
      <div class="feedback-card">
        <div class="fb-head">
          ${badge(f.code || `#${f.id}`, "badge-muted")}
          ${badge(FB_STATUS[f.status] || f.status, f.status === "pending" ? "badge-warn" : f.status === "processed" ? "badge-ok" : "badge-muted")}
          ${f.feedback_type ? badge(f.feedback_type, "badge-info") : ""}
          ${f.doc_type ? badge(docTypeName(f.doc_type), "badge-muted") : ""}
          ${f.case_code ? badge(`病例 ${f.case_code}`, "badge-muted") : ""}
          <span class="spacer"></span>
          <span class="muted xs">${esc(fmtTime(f.created_at))}</span>
        </div>
        <div style="font-weight:600;margin-bottom:3px;">${esc(f.content || "")}</div>
        ${f.expected ? `<div class="item-text">期望：${esc(f.expected)}</div>` : ""}
        ${f.finding_title ? `<div class="item-quote" style="margin-top:6px;">关联问题：${esc(f.finding_title)}<br>${esc(f.finding_reason || "")}${f.finding_evidence ? `<br><span class="muted xs">证据：${esc(f.finding_evidence)}</span>` : ""}</div>` : ""}
        ${feedbackRuleHTML(f)}
        ${f.resolution_id ? `<div class="item-text" style="margin-top:6px;">已处理：${esc(f.resolution_target === "skill" ? "技能包" : "知识库")} ${esc(f.resolution_id)} v${esc(f.resolution_version || 1)}　${esc(f.resolution_summary || "")}</div>` : ""}
        <div class="item-actions">
          ${f.status === "pending" ? `<button class="btn btn-xs btn-primary" data-action="process-feedback" data-id="${f.id}">处理 / AI 生成纠偏草稿</button><button class="btn btn-xs" data-action="dismiss-feedback" data-id="${f.id}">忽略</button>` : ""}
          ${f.status !== "pending" ? `<button class="btn btn-xs" data-action="process-feedback" data-id="${f.id}">查看 / 再次处理</button><button class="btn btn-xs" data-action="reopen-feedback" data-id="${f.id}">重新打开</button>` : ""}
          <button class="btn btn-xs" data-action="feedback-manual-draft" data-id="${f.id}">手动转技能/知识</button>
        </div>
      </div>`).join("");
    mainEl.innerHTML = `
      <div class="page-head">
        <div><h1 class="page-title">反馈中心</h1><div class="page-sub">护士长反馈 → AI 生成技能/知识修改草稿 → 确认保存并生成新版本，让系统越用越好用。</div></div>
        <div class="row"><button class="btn btn-primary" data-action="new-feedback">＋ 新增反馈</button></div>
      </div>
      <div class="tabs">${chips}</div>
      ${cards || '<div class="card"><div class="empty-hint">暂无反馈。可以在病例的问题条目上点击“反馈纠偏…”，或点击右上角“＋ 新增反馈”。</div></div>'}`;
  }

  function openFeedbackModal(opts) {
    const o = opts || {};
    const docType = o.docType || "";
    openModal({
      title: o.finding ? `问题反馈：${o.finding.title || ""}` : `反馈漏检 · ${state.caseData.case.case_code}`,
      body: `
        ${o.finding?.feedback_count ? `<div class="modal-warn">此问题已反馈 ${o.finding.feedback_count} 次。请先核对是否重复，有新信息时再补充。</div>` : ""}
        <div class="modal-note">反馈会进入反馈中心；处理后可由大模型生成知识条目/审核技能修改草稿，确认保存后写入本地 Markdown 并保留版本历史。</div>
        <div class="form-grid">
          <div class="field"><label>反馈类型</label><select class="select" id="fbType">${FB_TYPES.map((t) => `<option ${t === (o.feedbackType || "误报") ? "selected" : ""}>${t}</option>`).join("")}</select></div>
          <div class="field"><label>文书类型</label><select class="select" id="fbDocType">${docTypeOptions(docType, true)}</select></div>
        </div>
        <div class="field" style="margin-top:10px;"><label>反馈内容（哪里不对/缺了什么/应如何判断）</label><textarea class="textarea" id="fbContent" rows="4" placeholder="${o.finding ? "请说明判定依据或需改进的地方" : "请说明遗漏的问题、文书和页码"}">${esc(o.content || "")}</textarea></div>
        <div class="field" style="margin-top:10px;"><label>期望结果（可选）</label><textarea class="textarea" id="fbExpected" rows="2" placeholder="如：该情况应提示缺少镇痛后疼痛评分 / 此类记录可忽略"></textarea></div>`,
      footer: `<button class="btn" data-action="close-modal">取消</button><button class="btn btn-primary" id="fbSubmit">提交反馈</button>`,
      onMount: (mask) => {
        mask.querySelector("#fbSubmit").addEventListener("click", async () => {
          const content = mask.querySelector("#fbContent").value.trim();
          if (!content) { toast("请填写反馈内容", "err"); return; }
          try {
            await saveEditor(mask, () => apiJson("/api/feedback", "POST", {
              case_id: o.caseId || null,
              finding_id: o.findingId || null,
              doc_type: mask.querySelector("#fbDocType").value || null,
              feedback_type: mask.querySelector("#fbType").value,
              content,
              expected: mask.querySelector("#fbExpected").value.trim(),
            }));
            if (o.finding && state.caseId === o.caseId) {
              const row = state.caseData.findings.find((f) => f.id === o.findingId);
              if (row) {
                row.feedback_count = (row.feedback_count || 0) + 1;
                updateFindingsList(false);
                mainEl.querySelector(`[data-action="feedback-finding"][data-id="${row.id}"]`)?.focus({ preventScroll: true });
              }
            }
            toast("反馈已提交，可在反馈中心处理");
            await refreshAfterFeedbackChange();
          } catch (err) { toast(err.message, "err"); }
        });
      },
    });
  }

  function openNewFeedbackModal() {
    openModal({
      title: "新增反馈",
      body: `
        <div class="form-grid">
          <div class="field"><label>关联病例（可选）</label><select class="select" id="nfCase"><option value="">不关联病例</option>${(state.cases || []).map((c) => `<option value="${c.id}">${esc(c.case_code)} ${esc(c.patient_name || "")}</option>`).join("")}</select></div>
          <div class="field"><label>文书类型（可选）</label><select class="select" id="nfDocType">${docTypeOptions("", true)}</select></div>
          <div class="field"><label>反馈类型</label><select class="select" id="nfType">${FB_TYPES.map((t) => `<option>${t}</option>`).join("")}</select></div>
        </div>
        <div class="field" style="margin-top:10px;"><label>反馈内容</label><textarea class="textarea" id="nfContent" rows="5" placeholder="例如：分娩镇痛后如果没有记录疼痛评分，应提示缺失复评记录"></textarea></div>
        <div class="field" style="margin-top:10px;"><label>期望结果（可选）</label><textarea class="textarea" id="nfExpected" rows="2"></textarea></div>`,
      footer: `<button class="btn" data-action="close-modal">取消</button><button class="btn btn-primary" id="nfSubmit">提交反馈</button>`,
      onMount: (mask) => {
        mask.querySelector("#nfSubmit").addEventListener("click", async () => {
          const content = mask.querySelector("#nfContent").value.trim();
          if (!content) { toast("请填写反馈内容", "err"); return; }
          try {
            await saveEditor(mask, () => apiJson("/api/feedback", "POST", {
              case_id: parseInt(mask.querySelector("#nfCase").value, 10) || null,
              doc_type: mask.querySelector("#nfDocType").value || null,
              feedback_type: mask.querySelector("#nfType").value,
              content,
              expected: mask.querySelector("#nfExpected").value.trim(),
            }));
            toast("反馈已提交");
            await refreshAfterFeedbackChange();
          } catch (err) { toast(err.message, "err"); }
        });
      },
    });
  }

  async function openFeedbackProcessor(feedbackId, manualOnly) {
    let fb = (state.feedback || []).find((x) => x.id === feedbackId);
    if (!fb) return;
    let skills = [];
    let kb = [];
    try {
      const [sres, kres] = await Promise.all([api("/api/skills"), api("/api/kb")]);
      skills = sres.skills || [];
      kb = kres.knowledge || [];
    } catch (e) { /* ignore */ }
    const docType = fb.doc_type || "";
    const body = `
      <div class="card" style="margin-bottom:10px;box-shadow:none;">
        <div class="row" style="margin-bottom:4px;">${badge(fb.code, "badge-muted")} ${badge(fb.feedback_type || "其他", "badge-info")} ${fb.doc_type ? badge(docTypeName(fb.doc_type), "badge-muted") : ""} ${fb.case_code ? badge(`病例 ${fb.case_code}`, "badge-muted") : ""} ${badge(FB_STATUS[fb.status] || fb.status, "badge-warn")}</div>
        <div style="font-weight:600;white-space:pre-wrap;">${esc(fb.content || "")}</div>
        ${fb.expected ? `<div class="item-text">期望：${esc(fb.expected)}</div>` : ""}
        ${fb.finding_title ? `<div class="item-quote">关联问题：${esc(fb.finding_title)}<br>${esc(fb.finding_reason || "")}${fb.finding_evidence ? `<br><span class="muted xs">证据：${esc(fb.finding_evidence)}</span>` : ""}</div>` : ""}
        ${fb.resolution_id ? `<div class="item-text">上次处理：${esc(fb.resolution_target === "skill" ? "技能包" : "知识库")} ${esc(fb.resolution_id)} v${esc(fb.resolution_version || 1)}　${esc(fb.resolution_summary || "")}</div>` : ""}
      </div>
      <div class="row" style="margin-bottom:10px;">
        <button class="btn btn-primary" id="fbDraftBtn" ${manualOnly ? "disabled" : ""}>${manualOnly ? "手动填写（不调用大模型）" : "AI 生成修改草稿"}</button>
        <span class="muted xs">${manualOnly ? "可直接编辑下方内容保存" : "将把反馈、现有技能与相关知识条目发给大模型生成草稿，随后可编辑确认"}</span>
      </div>
      <div class="form-grid">
        <div class="field"><label>保存到</label><select class="select" id="draftTarget"><option value="skill">更新/新建技能包</option><option value="knowledge">新增/更新知识库条目</option></select></div>
        <div class="field"><label>目标条目 ID（留空=新建）</label><input class="input" id="draftTargetId" list="targetIdList" placeholder="如 skill-BZ / QS-51"><datalist id="targetIdList"></datalist></div>
        <div class="field"><label>标题 / 技能名称</label><input class="input" id="draftTitle" placeholder="如：分娩镇痛疼痛评分审核要点"></div>
        <div class="field" id="draftCategoryWrap"><label>知识条目分类</label><input class="input" id="draftCategory" placeholder="如：专科经验 / 危重护理记录单"></div>
        <div class="field"><label>适用文书类型（逗号分隔，通用填 *）</label><input class="input" id="draftDocTypes" value="${esc(docType || "*")}" placeholder="BZ,CC 或 *"></div>
        <div class="field"><label>标签（逗号分隔，可选）</label><input class="input" id="draftTags" placeholder="疼痛评估,分娩镇痛"></div>
      </div>
      <div class="field" style="margin-top:10px;"><label>修改说明（摘要）</label><input class="input" id="draftSummary" placeholder="一句话说明本次纠偏要点"></div>
      <div class="field" style="margin-top:10px;"><label>Markdown 正文（可直接编辑；保存后生成新版本；仅已启用的技能/知识条目参与审核）</label><textarea class="textarea" id="draftContent" rows="12" placeholder="手动编写 Markdown 正文，或预览并采用 AI 草稿……"></textarea></div>
      <div class="row" style="margin-top:10px;">
        <button class="btn btn-primary" id="fbApplyBtn">保存</button>
        <button class="btn" id="fbDiscardBtn">丢弃草稿</button>
        ${fb.status === "pending" ? `<button class="btn" id="fbDismissBtn">忽略此反馈</button>` : ""}
        <span class="muted xs">${feedbackDrafts.has(fb.id) ? "已恢复暂存草稿。" : ""}暂存仅在当前标签页有效，刷新后清除。</span>
      </div>`;
    openModal({
      title: `处理反馈 ${fb.code}`,
      draftId: fb.id,
      wide: true,
      body,
      onMount: (mask) => {
        const targetSel = mask.querySelector("#draftTarget");
        const idInput = mask.querySelector("#draftTargetId");
        const datalist = mask.querySelector("#targetIdList");
        const catWrap = mask.querySelector("#draftCategoryWrap");
        const updateList = () => {
          const list = targetSel.value === "skill" ? skills : kb;
          datalist.innerHTML = list.map((e) => `<option value="${esc(e.id)}">${esc(e.name || e.title || e.id)}</option>`).join("");
          catWrap.style.display = targetSel.value === "skill" ? "none" : "";
        };
        // 仅跟随目标更新尚未编辑的字段。清空 ID 时撤销自动填充，不改手写、暂存或已采用的 AI 内容。
        const defaults = { draftTitle: "", draftDocTypes: docType || "*", draftCategory: "", draftTags: "" };
        const autoFields = new Set(feedbackDrafts.get(fb.id)?.autoFields ?? Object.keys(defaults));
        modalEditor.autoFields = autoFields;
        for (const id of Object.keys(defaults)) {
          mask.querySelector(`#${id}`).addEventListener("input", () => autoFields.delete(id));
        }
        const updateMetadata = () => {
          const list = targetSel.value === "skill" ? skills : kb;
          const existing = list.find((e) => e.id === idInput.value.trim());
          const values = existing ? {
            draftTitle: existing.name || existing.title || "",
            draftDocTypes: (existing.doc_types || ["*"]).join(","),
            draftCategory: existing.category || "",
            draftTags: (existing.tags || []).join(","),
          } : defaults;
          for (const id of autoFields) mask.querySelector(`#${id}`).value = values[id];
        };
        targetSel.addEventListener("change", () => { idInput.value = ""; updateList(); updateMetadata(); });
        updateList();
        idInput.addEventListener("input", updateMetadata);
        mask.querySelector("#fbDraftBtn").addEventListener("click", async () => {
          try {
            const res = await withBusy("正在调用大模型生成纠偏草稿（实时输出见下方）…", () =>
              apiJson(`/api/feedback/${fb.id}/draft`, "POST", {})
            );
            if (!mask.isConnected) return;
            const d = res.draft || {};
            const replacing = hasModalEdits();
            const ok = await confirmDialog("AI 草稿预览",
              `${replacing ? "<b>采用后将替换当前表单的全部内容，取消可保留原稿。</b><br>" : ""}
              ${d.target === "knowledge" ? "知识库" : "技能包"} · ${esc(d.target_id || "新建")} · ${esc(d.title)}<br>
              适用文书：${esc((d.doc_types || []).join(", ") || "*")}　${esc(d.category || "")}　${esc((d.tags || []).join(", "))}<br>
              ${esc(d.summary || "")}<pre class="code-box draft-preview">${esc(d.content)}</pre>采用后仍需核对并保存，才会写入技能包或知识库。`,
              replacing ? "替换当前草稿" : "填入草稿", replacing);
            if (!ok || !mask.isConnected) return;
            targetSel.value = d.target === "knowledge" ? "knowledge" : "skill";
            updateList();
            idInput.value = d.target_id || "";
            mask.querySelector("#draftTitle").value = d.title || "";
            mask.querySelector("#draftCategory").value = d.category || "";
            mask.querySelector("#draftDocTypes").value = (d.doc_types || ["*"]).join(",");
            mask.querySelector("#draftTags").value = (d.tags || []).join(",");
            mask.querySelector("#draftSummary").value = d.summary || "";
            mask.querySelector("#draftContent").value = d.content || "";
            // 采用 AI 预览后，已有内容同样需要保护，空字段仍允许目标条目补全。
            autoFields.clear();
            for (const id of Object.keys(defaults)) {
              if (!mask.querySelector(`#${id}`).value.trim()) autoFields.add(id);
            }
            toast("已生成草稿，请核对后点击“保存”");
          } catch (err) { toast(err.message, "err"); }
        });
        mask.querySelector("#fbDiscardBtn").addEventListener("click", async () => {
          if ((hasModalEdits() || feedbackDrafts.has(fb.id)) && !await confirmDialog("丢弃草稿？", "本次编辑和该反馈的暂存草稿将被清除，反馈本身不会被删除。", "丢弃草稿", true)) return;
          feedbackDrafts.delete(fb.id);
          closeModal(mask);
        });
        mask.querySelector("#fbApplyBtn").addEventListener("click", async () => {
          const content = mask.querySelector("#draftContent").value.trim();
          if (!content) { toast("草稿正文不能为空", "err"); return; }
          const draft = {
            target: targetSel.value,
            target_id: idInput.value.trim(),
            title: mask.querySelector("#draftTitle").value.trim(),
            category: mask.querySelector("#draftCategory").value.trim(),
            doc_types: mask.querySelector("#draftDocTypes").value.split(",").map((x) => x.trim()).filter(Boolean),
            tags: mask.querySelector("#draftTags").value.split(",").map((x) => x.trim()).filter(Boolean),
            summary: mask.querySelector("#draftSummary").value.trim(),
            content,
          };
          if (draft.target_id) {
            const ok = await confirmDialog(
              "覆盖已有条目",
              `将用下方完整正文替换 <b>${esc(draft.target_id)}</b> 的当前内容，是否继续？如需新建，请取消并清空目标条目 ID。`,
              "继续覆盖",
              true
            );
            if (!ok) return;
          }
          try {
            const res = await saveEditor(mask, () => apiJson(`/api/feedback/${fb.id}/apply`, "POST", { draft }));
            feedbackDrafts.delete(fb.id);
            toast(`已保存${res.result.target === "skill" ? "技能包" : "知识库条目"} ${res.result.id} v${res.result.version}${res.result.warning ? "；" + res.result.warning : ""}`);
            state.skills = [];
            await refreshAfterFeedbackChange();
          } catch (err) { toast(err.message, "err"); }
        });
        const dis = mask.querySelector("#fbDismissBtn");
        if (dis) dis.addEventListener("click", async () => {
          if ((hasModalEdits() || feedbackDrafts.has(fb.id)) && !await confirmDialog("忽略反馈并丢弃草稿？", "本次编辑和该反馈的暂存草稿将被清除。", "忽略并丢弃", true)) return;
          try {
            await saveEditor(mask, () => apiJson(`/api/feedback/${fb.id}`, "PATCH", { status: "dismissed" }));
            feedbackDrafts.delete(fb.id);
            await refreshAfterFeedbackChange();
          } catch (err) { toast(err.message, "err"); }
        });
      },
    });
  }

  // ------------------------------------------------------------------ 技能包
  function renderSkills() {
    const items = state.skills || [];
    const cards = items.map((s) => `
      <div class="mini-card">
        <div class="mc-title">${esc(s.name || s.id)} ${badge(`v${s.version}`, "badge-muted")} ${s.enabled ? badge("启用", "badge-ok") : badge("停用", "badge-muted")}</div>
        <div class="row">${(s.doc_types || []).map((c) => badge(c === "*" ? "全局通用" : docTypeName(c), "badge-info")).join("")}<span class="muted xs mono">${esc(s.id)}</span></div>
        <div class="mc-body">${esc((s.body || "").slice(0, 180))}</div>
        <div class="muted xs">更新：${esc(fmtTime(s.updated_at))}</div>
        <div class="mc-foot">
          <button class="btn btn-primary btn-xs" data-action="edit-skill" data-id="${esc(s.id)}">编辑</button>
          <button class="btn btn-xs" data-action="toggle-skill" data-id="${esc(s.id)}" data-enabled="${s.enabled ? "1" : "0"}">${s.enabled ? "停用" : "启用"}</button>
          <button class="btn btn-xs" data-action="skill-history" data-id="${esc(s.id)}">历史版本</button>
        </div>
      </div>`).join("");
    const docFilterOpts = [`<option value="" ${!state.skillsDocType ? "selected" : ""}>全部文书类型</option>`, ...DOC_TYPES.map(([code, name]) => `<option value="${code}" ${state.skillsDocType === code ? "selected" : ""}>${esc(name)}（${code}）</option>`)].join("");
    const enabledFilterOpts = [
      ["", "全部状态"],
      ["true", "仅已启用"],
      ["false", "仅已停用"],
    ].map(([val, label]) => `<option value="${val}" ${state.skillsEnabled === val ? "selected" : ""}>${label}</option>`).join("");
    mainEl.innerHTML = `
      <div class="page-head">
        <div><h1 class="page-title">技能包</h1><div class="page-sub">按文书类型维护审核 Prompt 技能：怎么查、检查重点、可以忽略、重点检查、输出要求。共 ${state.skillsTotal || items.length} 个，当前显示 ${items.length} 个。</div></div>
        <div class="row"><button class="btn btn-primary" data-action="new-skill">＋ 新建技能</button></div>
      </div>
      <div class="card" style="margin-bottom:12px;">
        <div class="row">
          <select class="select inline-input" id="skillsDocType" data-change="skills-doc-type" style="min-width:210px;">${docFilterOpts}</select>
          <select class="select inline-input" id="skillsEnabledFilter" data-change="skills-enabled">${enabledFilterOpts}</select>
          <span class="muted xs">筛选某个文书类型时，会同时显示“全局通用”技能</span>
        </div>
      </div>
      <div class="grid-cards">${cards || '<div class="card"><div class="empty-hint">当前筛选下暂无技能包</div></div>'}</div>`;
  }

  function versionRowsHTML(versions) {
    return versions.map((v) => `
      <div class="version-item">
        <div class="row-between"><span>${badge(`v${v.version}`, v.is_current ? "badge-ok" : "badge-muted")} ${v.is_current ? "当前版本" : "历史版本"} · ${v.enabled ? "启用" : "停用"}　${esc(fmtTime(v.updated_at))}</span>
        <span class="row">${v.is_current ? "" : `<button class="btn btn-xs" data-ver-view="${v.version}">查看</button><button class="btn btn-xs" data-ver-restore="${v.version}">回滚到此版本</button>`}</span></div>
        <pre class="code-box hidden" data-ver-pre="${v.version}">${esc(v.content)}</pre>
      </div>`).join("");
  }
  function bindVersionHistory(mask, kind, entry, versions) {
    mask.querySelectorAll("[data-ver-view]").forEach((btn) => btn.addEventListener("click", () => {
      mask.querySelector(`[data-ver-pre="${btn.dataset.verView}"]`)?.classList.toggle("hidden");
    }));
    mask.querySelectorAll("[data-ver-restore]").forEach((btn) => btn.addEventListener("click", async () => {
      const target = versions.find((v) => v.version === Number(btn.dataset.verRestore));
      if (!entry.id || !target || target.is_current) return;
      const label = (enabled) => enabled ? "启用" : "停用";
      const ok = await confirmDialog(`回滚到 v${target.version}？`,
        `<b>${esc(entry.name || entry.title || entry.id)}</b><br>当前 v${entry.version}（${label(entry.enabled)}） → 目标 v${target.version}（${label(target.enabled)}）。<br>` +
        `将按目标版本的内容和启停状态生成新版本，保留原有历史。${hasModalEdits() ? "<br><b>当前未保存的修改将丢失。</b>" : ""}`,
        "确认回滚", true);
      if (!ok || !mask.isConnected) return;
      try {
        await saveEditor(mask, () => apiJson(`/api/${kind}/${encodeURIComponent(entry.id)}/restore`, "POST", {
          version: target.version, expected_version: entry.version,
        }));
        toast("已回滚并生成新版本");
        if (kind === "skills") { await loadSkills(); if (state.view === kind) renderSkills(); }
        else { await loadKb(); if (state.view === kind) renderKb(); }
      } catch (err) { toast(err.message, "err"); }
    }));
  }
  async function openSkillEditor(entryId, focusHistory) {
    let skill = { id: "", name: "", doc_types: ["*"], enabled: true, body: "", version: 0 };
    let versions = [];
    if (entryId) {
      try {
        const data = await api(`/api/skills/${encodeURIComponent(entryId)}`);
        skill = data.skill;
        versions = data.versions || [];
      } catch (err) { toast(err.message, "err"); return; }
    }
    openModal({
      title: entryId ? `编辑技能：${skill.name || entryId}` : "新建技能",
      wide: true,
      body: `
        <div class="form-grid">
          <div class="field"><label>技能名称</label><input class="input" id="skName" value="${esc(skill.name || "")}" placeholder="如：产程记录审核技能"></div>
          <div class="field"><label>适用文书代码（逗号分隔，通用填 *）</label><input class="input" id="skDocTypes" value="${esc((skill.doc_types || ["*"]).join(","))}"></div>
        </div>
        <div class="row" style="margin:8px 0;"><label class="checkbox"><input type="checkbox" id="skEnabled" ${skill.enabled !== false ? "checked" : ""}> 启用此技能（停用后审核不加载）</label><span class="muted xs mono">${esc(skill.id || "新建后自动分配 ID")}</span></div>
        <div class="field"><label>技能正文（Markdown：怎么查 / 检查重点 / 可以忽略 / 需要重点检查 / 输出要求）</label><textarea class="textarea" id="skBody" rows="16">${esc(skill.body || "")}</textarea></div>
        <div class="row" style="margin-top:10px;"><button class="btn btn-primary" id="skSave">保存（生成新版本）</button>${entryId && !skill.builtin ? `<button class="btn btn-danger btn-sm" id="skDelete">删除此技能</button>` : ""}${entryId && skill.builtin ? `<span class="muted xs">内置技能不可删除，可取消启用后停用</span>` : ""}</div>
        ${entryId ? `<details style="margin-top:12px;" ${focusHistory ? "open" : ""}><summary style="cursor:pointer;font-weight:700;">历史版本（${versions.length}）</summary><div id="skVersions">${versionRowsHTML(versions)}</div></details>` : ""}`,
      onMount: (mask) => {
        const delBtn = mask.querySelector("#skDelete");
        if (delBtn) delBtn.addEventListener("click", async () => {
          const ok = await confirmDialog("删除技能", `确定删除自定义技能 <b>${esc(skill.name || entryId)}</b>？删除后不可恢复。`, "删除", true);
          if (!ok) return;
          try {
            await apiJson(`/api/skills/${encodeURIComponent(entryId)}`, "DELETE");
            closeModal(mask);
            toast("技能已删除");
            await loadSkills();
            if (state.view === "skills") renderSkills();
          } catch (err) { toast(err.message, "err"); }
        });
        mask.querySelector("#skSave").addEventListener("click", async () => {
          const body = {
            name: mask.querySelector("#skName").value.trim() || "审核技能",
            doc_types: mask.querySelector("#skDocTypes").value.split(",").map((x) => x.trim()).filter(Boolean),
            enabled: mask.querySelector("#skEnabled").checked,
            body: mask.querySelector("#skBody").value,
          };
          if (!body.doc_types.length) body.doc_types = ["*"];
          try {
            await saveEditor(mask, () => entryId
              ? apiJson(`/api/skills/${encodeURIComponent(entryId)}`, "PUT", body)
              : apiJson("/api/skills", "POST", body));
            toast("技能已保存并生成新版本");
            await loadSkills();
            if (state.view === "skills") renderSkills();
          } catch (err) { toast(err.message, "err"); }
        });
        bindVersionHistory(mask, "skills", skill, versions);
      },
    });
  }

  // ------------------------------------------------------------------ 知识库
  function renderKb() {
    const items = state.kb || [];
    const pageSize = Math.max(10, Number(state.kbPageSize) || 25);
    const totalPages = Math.max(1, Math.ceil(items.length / pageSize));
    const curPage = Math.max(1, Math.min(totalPages, Number(state.kbPage) || 1));
    state.kbPage = curPage;
    const startIdx = (curPage - 1) * pageSize;
    const pageItems = items.slice(startIdx, startIdx + pageSize);
    const enabledCount = items.filter((e) => e.enabled).length;
    const rows = pageItems.map((e) => `
      <tr>
        <td class="mono xs">${esc(e.id)}</td>
        <td><b>${esc(e.title || e.name)}</b><div class="muted xs">${esc((e.body || "").slice(0, 100))}</div>${(e.tags || []).length ? `<div class="muted xs">标签：${(e.tags || []).map((t) => esc(t)).join("、")}</div>` : ""}</td>
        <td class="xs">${esc(e.category || "")}</td>
        <td class="xs">${(e.doc_types || []).map((c) => c === "*" ? "通用" : esc(c)).join(", ")}</td>
        <td>${badge(`v${e.version}`, "badge-muted")} ${e.enabled ? badge("启用", "badge-ok") : badge("停用", "badge-muted")}</td>
        <td class="xs">${esc(fmtTime(e.updated_at))}</td>
        <td class="nowrap">
          <button class="btn btn-xs btn-primary" data-action="edit-kb" data-id="${esc(e.id)}">编辑</button>
          <button class="btn btn-xs" data-action="toggle-kb" data-id="${esc(e.id)}" data-enabled="${e.enabled ? "1" : "0"}">${e.enabled ? "停用" : "启用"}</button>
          <button class="btn btn-xs" data-action="kb-history" data-id="${esc(e.id)}">历史</button>
        </td>
      </tr>`).join("");
    const kbEnabledOpts = [
      ["", "全部状态"],
      ["true", "仅已启用"],
      ["false", "仅已停用"],
    ].map(([val, label]) => `<option value="${val}" ${state.kbEnabled === val ? "selected" : ""}>${label}</option>`).join("");
    const pagerHtml = totalPages > 1
      ? `<div class="pager">
          <span class="muted xs">第 ${curPage} / ${totalPages} 页 · 共 ${items.length} 条（本页 ${startIdx + 1}–${startIdx + pageItems.length}）</span>
          <div class="pager-btns">
            <button class="pager-btn" data-action="kb-page" data-page="${curPage - 1}" ${curPage <= 1 ? "disabled" : ""}>上一页</button>
            ${Array.from({ length: totalPages }, (_, i) => i + 1).map((p) => `<button class="pager-btn ${p === curPage ? "active" : ""}" data-action="kb-page" data-page="${p}">${p}</button>`).join("")}
            <button class="pager-btn" data-action="kb-page" data-page="${curPage + 1}" ${curPage >= totalPages ? "disabled" : ""}>下一页</button>
          </div>
        </div>`
      : "";
    mainEl.innerHTML = `
      <div class="page-head">
        <div><h1 class="page-title">知识库</h1><div class="page-sub">本地 Markdown 知识条目，参与 RAG 检索并注入审核 Prompt。共 ${state.kbTotal || items.length} 条，当前筛选 ${items.length} 条（其中启用 ${enabledCount} 条、停用 ${items.length - enabledCount} 条）。</div></div>
        <div class="row"><button class="btn btn-primary" data-action="new-kb">＋ 新增知识条目</button></div>
      </div>
      <div class="card" style="margin-bottom:12px;">
        <div class="row">
          <input class="input" id="kbKeyword" style="max-width:300px;" placeholder="按 ID / 标题 / 内容 / 标签搜索…" value="${esc(state.kbKeyword)}">
          <select class="select inline-input" id="kbDocType" data-change="kb-doc-type">${["", ...DOC_TYPES.map(([code]) => code)].map((c) => `<option value="${c}" ${state.kbDocType === c ? "selected" : ""}>${c ? esc(docTypeName(c)) : "全部文书类型"}</option>`).join("")}</select>
          <select class="select inline-input" id="kbEnabledFilter" data-change="kb-enabled">${kbEnabledOpts}</select>
          <button class="btn btn-primary btn-sm" data-action="kb-search">搜索</button>
          <button class="btn btn-sm" data-action="kb-reset">重置</button>
        </div>
      </div>
      <div class="card">
        <div class="table-wrap">
          <table class="tbl">
            <thead><tr><th>ID</th><th>标题 / 内容</th><th>分类</th><th>适用文书</th><th>版本 / 状态</th><th>更新时间</th><th>操作</th></tr></thead>
            <tbody>${rows || '<tr><td colspan="7" class="empty-row">没有匹配的知识条目。</td></tr>'}</tbody>
          </table>
        </div>
        ${pagerHtml}
      </div>`;
  }

  async function openKbEditor(entryId, focusHistory) {
    let entry = { id: "", title: "", category: "专科经验", doc_types: ["*"], tags: [], enabled: true, body: "", version: 0 };
    let versions = [];
    if (entryId) {
      try {
        const data = await api(`/api/kb/${encodeURIComponent(entryId)}`);
        entry = data.entry;
        versions = data.versions || [];
      } catch (err) { toast(err.message, "err"); return; }
    }
    openModal({
      title: entryId ? `编辑知识条目：${entry.title || entryId}` : "新增知识条目",
      wide: true,
      body: `
        <div class="form-grid">
          <div class="field"><label>标题</label><input class="input" id="kbTitle" value="${esc(entry.title || "")}"></div>
          <div class="field"><label>分类</label><input class="input" id="kbCategory" value="${esc(entry.category || "")}" placeholder="如：危重护理记录单 / 专科经验"></div>
          <div class="field"><label>适用文书代码（逗号分隔，通用填 *）</label><input class="input" id="kbDocTypes" value="${esc((entry.doc_types || ["*"]).join(","))}"></div>
          <div class="field"><label>标签（逗号分隔）</label><input class="input" id="kbTags" value="${esc((entry.tags || []).join(","))}"></div>
        </div>
        <div class="row" style="margin:8px 0;"><label class="checkbox"><input type="checkbox" id="kbEnabled" ${entry.enabled !== false ? "checked" : ""}> 启用此条目（停用后不参与 RAG 检索）</label><span class="muted xs mono">${esc(entry.id || "新建后自动分配 ID")}</span></div>
        <div class="field"><label>正文（Markdown）</label><textarea class="textarea" id="kbBody" rows="14">${esc(entry.body || "")}</textarea></div>
        <div class="row" style="margin-top:10px;"><button class="btn btn-primary" id="kbSave">保存（生成新版本）</button>${entryId && !entry.builtin ? `<button class="btn btn-danger btn-sm" id="kbDelete">删除此知识条目</button>` : ""}${entryId && entry.builtin ? `<span class="muted xs">内置知识条目不可删除，可取消启用后停用</span>` : ""}</div>
        ${entryId ? `<details style="margin-top:12px;" ${focusHistory ? "open" : ""}><summary style="cursor:pointer;font-weight:700;">历史版本（${versions.length}）</summary><div id="kbVersions">${versionRowsHTML(versions)}</div></details>` : ""}`,
      onMount: (mask) => {
        const delBtn = mask.querySelector("#kbDelete");
        if (delBtn) delBtn.addEventListener("click", async () => {
          const ok = await confirmDialog("删除知识条目", `确定删除知识条目 <b>${esc(entry.title || entryId)}</b>？删除后不可恢复。`, "删除", true);
          if (!ok) return;
          try {
            await apiJson(`/api/kb/${encodeURIComponent(entryId)}`, "DELETE");
            closeModal(mask);
            toast("知识条目已删除");
            await loadKb();
            if (state.view === "kb") renderKb();
          } catch (err) { toast(err.message, "err"); }
        });
        mask.querySelector("#kbSave").addEventListener("click", async () => {
          const body = {
            title: mask.querySelector("#kbTitle").value.trim() || "知识条目",
            category: mask.querySelector("#kbCategory").value.trim() || "专科经验",
            doc_types: mask.querySelector("#kbDocTypes").value.split(",").map((x) => x.trim()).filter(Boolean),
            tags: mask.querySelector("#kbTags").value.split(",").map((x) => x.trim()).filter(Boolean),
            enabled: mask.querySelector("#kbEnabled").checked,
            body: mask.querySelector("#kbBody").value,
          };
          if (!body.doc_types.length) body.doc_types = ["*"];
          try {
            await saveEditor(mask, () => entryId
              ? apiJson(`/api/kb/${encodeURIComponent(entryId)}`, "PUT", body)
              : apiJson("/api/kb", "POST", body));
            toast("知识条目已保存并生成新版本");
            await loadKb();
            if (state.view === "kb") renderKb();
          } catch (err) { toast(err.message, "err"); }
        });
        bindVersionHistory(mask, "kb", entry, versions);
      },
    });
  }

  // ------------------------------------------------------------------ 模型日志与设置
  function providerRowHTML(p) {
    const hasKey = !!p.has_key;
    const effort = String(p.reasoning_effort || "").trim();
    const efforts = ["", "none", "low", "medium", "high"];
    if (effort && !efforts.includes(effort)) efforts.push(effort);
    const effortOptions = efforts.map((v) => `<option value="${esc(v)}" ${effort === v ? "selected" : ""}>${v ? esc(v) : "默认（不发送该参数）"}</option>`).join("");
    return `
      <div class="provider-row" data-provider-row data-key="${esc(p.key || "")}">
        <div class="provider-head">
          <span class="badge badge-muted mono">${esc(p.key || "")}</span>
          ${hasKey ? badge("密钥已配置", "badge-ok") : badge("未填密钥", "badge-warn")}
          <span class="spacer"></span>
          <button class="btn btn-xs btn-ghost" data-action="provider-remove">删除此模型</button>
        </div>
        <div class="provider-fields">
          <div class="field"><label>显示名称</label><input class="input provider-name" value="${esc(p.name || "")}" placeholder="如：SenseNova（商汤）"></div>
          <div class="field"><label>模型 ID</label><input class="input provider-model" value="${esc(p.model || "")}" placeholder="如：deepseek-flash"></div>
          <div class="field"><label>推理强度（reasoning_effort，可选）</label><select class="select provider-reasoning-effort">${effortOptions}</select></div>
          <div class="field"><label>接口类型</label><input class="input" value="OpenAI 兼容 Chat Completions" disabled></div>
          <div class="field provider-span2"><label>Base URL（OpenAI 兼容接口）</label><input class="input provider-base-url" value="${esc(p.base_url || "")}" placeholder="https://.../v1"></div>
          <div class="field provider-span2"><label>API Key ${hasKey ? "（已配置，留空表示不修改）" : "（未配置，填写后即可调用）"}</label><input class="input provider-api-key" type="password" autocomplete="new-password" placeholder="${hasKey ? "已配置；如需更换请重新输入" : "请输入 API Key"}"></div>
        </div>
        ${hasKey ? `<div class="row" style="margin-top:6px;"><button class="btn btn-xs" data-action="provider-clear-key">清除已保存密钥</button></div>` : ""}
      </div>`;
  }

  function callMaskBadge(call) {
    if (call.call_type === "test") return badge("脱敏不适用", "badge-muted");
    if (call.mask_enabled === true) return badge("已开启脱敏", "badge-ok");
    if (call.mask_enabled === false) return badge("未开启脱敏", "badge-danger");
    return badge("脱敏状态未知", "badge-muted");
  }

  function renderLlmPage() {
    const s = state.settings || {};
    const callsData = state.llmCalls || {};
    const settings = s.settings || {};
    const rows = (callsData.calls || []).map((c) => `
      <tr>
        <td class="nowrap xs">${esc(fmtTime(c.started_at))}</td>
        <td>${badge(c.type_label || c.call_type || "—", "badge-info")} ${callMaskBadge(c)}</td>
        <td class="xs">${esc(c.model || "—")}</td>
        <td class="xs">${esc(c.case_code || "—")}</td>
        <td>${badge(c.status === "ok" ? "成功" : c.status === "failed" ? "失败" : c.status === "cancelled" ? "已取消" : "进行中", c.status === "ok" ? "badge-ok" : c.status === "failed" ? "badge-danger" : c.status === "cancelled" ? "badge-muted" : "badge-warn")}</td>
        <td class="mono xs">${c.prompt_tokens || 0}</td>
        <td class="mono xs">${c.completion_tokens || 0}</td>
        <td class="mono xs"><b>${c.total_tokens || 0}</b></td>
        <td class="mono xs">${c.duration_ms != null ? (c.duration_ms / 1000).toFixed(1) + "s" : "—"}</td>
        <td class="xs">${esc(c.error_message || "")}</td>
        <td><button class="btn btn-xs" data-action="llm-call-detail" data-id="${c.id}">详情</button></td>
      </tr>`).join("");
    const sum = callsData.summary || {};
    const providerConfigs = s.all_provider_configs || [];
    const llmReady = !!settings.llm_enabled && (s.providers || []).length > 0;
    const statusLabel = !settings.llm_enabled ? "大模型辅助未开启" : (llmReady ? (s.status || "大模型已开启") : "未配置可用 API Key");
    const statusBadgeCls = llmReady ? "badge-purple" : (settings.llm_enabled ? "badge-warn" : "badge-muted");
    const providerSummary = providerConfigs.map((p) => `${esc(p.name)}（${esc(p.model)}${p.has_key ? "" : "，未填密钥"}）`).join("　") || "未配置模型，请在上方新增";
    const sourceText = s.provider_source === "custom" ? "本机自定义配置（config/llm_defaults.json）" : s.provider_source === "env" ? "环境变量配置（CHART_PROOF_V8_LLM_DEFAULTS）" : "内置默认云端模型";
    mainEl.innerHTML = `
      <div class="page-head">
        <div><h1 class="page-title">模型日志与设置</h1><div class="page-sub">配置模型接口与 API Key、查看调用日志与 token 消耗，并调整脱敏与超时选项。</div></div>
        <div class="row"><button class="btn" data-action="llm-reload">刷新</button></div>
      </div>
      <div class="card" style="margin-bottom:12px;">
        <div class="card-title">模型接口与 API Key <span class="muted xs">云端默认模型已内置；按需填写自己的 API Key</span></div>
        <div class="modal-note">系统已内置云端默认模型清单（不含任何密钥）。请为需要使用的模型填写 API Key 并保存；审核时会按列表中已配置密钥的模型顺序自动调用与切换。API Key 仅保存在本机数据目录 <span class="mono">config/llm.key</span>，不会显示在页面、写入数据库、调用日志或备份中。</div>
        <div class="provider-list" id="providerConfigList">${providerConfigs.map((p) => providerRowHTML(p)).join("") || '<div class="empty-hint">还没有模型配置，请点击下方“新增自定义模型”。</div>'}</div>
        <div class="row" style="margin-top:10px;">
          <button class="btn btn-sm" data-action="provider-add">＋ 新增自定义模型</button>
          <button class="btn btn-primary btn-sm" data-action="save-llm-providers">保存模型与 API Key</button>
          <button class="btn btn-sm" data-action="reset-llm-providers">恢复默认云端模型</button>
        </div>
        <div class="muted xs" style="margin-top:6px;">当前配置来源：${esc(sourceText)}　·　本机模型配置文件：<span class="mono">${esc(s.provider_config_path || "")}</span></div>
      </div>
      <div class="card" style="margin-bottom:12px;">
        <div class="card-title">大模型设置 <span id="llmStatusBadgeWrap">${badge(statusLabel, statusBadgeCls)}</span></div>
        <div class="kv" style="margin-bottom:10px;">
          <div class="k">可用模型</div><div class="v">${providerSummary}</div>
          <div class="k">数据目录</div><div class="v mono xs">${esc(s.data_dir || "")}</div>
          <div class="k">密钥位置</div><div class="v xs">本机 <span class="mono">${esc(s.key_file || "config/llm.key")}</span>（或环境变量）；不写入数据库与调用日志</div>
        </div>
        <div class="row" style="gap:16px;margin-bottom:10px;">
          <label class="checkbox"><input type="checkbox" id="setLlmEnabled" ${settings.llm_enabled ? "checked" : ""}> 启用大模型辅助</label>
          <label class="checkbox"><input type="checkbox" id="setLlmMask" ${settings.mask !== false ? "checked" : ""}> 发送前脱敏患者标识</label>
          <label class="checkbox" id="setLlmShiftWrap"><input type="checkbox" id="setLlmShift" ${settings.shift_dates !== false ? "checked" : ""} ${settings.mask === false ? "disabled" : ""}> 日期保序平移（【D0】【D1】…）<span id="setLlmShiftHint" class="muted xs">${settings.mask === false ? "（需开启脱敏后生效）" : ""}</span></label>
          <div class="field" style="width:150px;"><label>单次超时（秒）</label><input class="input" id="setLlmTimeout" type="number" min="10" max="600" value="${esc(settings.timeout || 120)}"></div>
          <div class="field" style="width:190px;"><label>输出 max_tokens 上限</label><input class="input" id="setLlmMaxTokens" type="number" min="1024" max="131072" value="${esc(settings.max_tokens || 131072)}"></div>
        </div>
        <div class="modal-warn" id="setLlmMaskWarning">关闭脱敏会同时停用日期平移。模型请求和本地调用日志可能包含患者姓名、住院号及真实日期。</div>
        <div class="row">
          <button class="btn btn-primary" data-action="save-llm-settings">保存设置</button>
          <button class="btn" data-action="test-llm">测试连接</button>
        </div>
      </div>
      <div class="stat-grid">
        <div class="stat-card"><div class="stat-num">${sum.calls || 0}</div><div class="stat-label">调用次数（成功 ${sum.ok || 0} / 失败 ${sum.failed || 0}${sum.cancelled ? ` / 取消 ${sum.cancelled}` : ""}）</div></div>
        <div class="stat-card primary"><div class="stat-num">${sum.total_tokens || 0}</div><div class="stat-label">累计消耗 tokens（合计）</div></div>
        <div class="stat-card"><div class="stat-num">${sum.prompt_tokens || 0}</div><div class="stat-label">输入 Prompt tokens</div></div>
        <div class="stat-card"><div class="stat-num">${sum.completion_tokens || 0}</div><div class="stat-label">输出 Completion tokens</div></div>
      </div>
      <div class="card">
        <div class="card-title">调用日志 <span class="muted xs">（最近 ${(callsData.calls || []).length} 条；上方统计为全部调用累计）</span></div>
        <div class="table-wrap">
          <table class="tbl">
            <thead><tr><th>时间</th><th>类型</th><th>模型</th><th>病例</th><th>状态</th><th>Prompt</th><th>Completion</th><th>Total</th><th>耗时</th><th>错误</th><th></th></tr></thead>
            <tbody>${rows || '<tr><td colspan="11" class="empty-row">暂无调用记录。完成一次智能审核或测试连接后，这里会显示模型、耗时与 token 消耗。</td></tr>'}</tbody>
          </table>
        </div>
      </div>
      <div class="card" style="margin-top:12px;">
        <div class="card-title">最近运行日志 <span class="muted xs mono">${esc((state.logsData && state.logsData.path) || "")}</span></div>
        <pre class="code-box">${esc(((state.logsData && state.logsData.lines) || []).join("\n") || "暂无日志")}</pre>
      </div>`;
    state.llmProvidersDirty = false;
    const providerListEl = document.getElementById("providerConfigList");
    if (providerListEl) {
      const markDirty = () => { state.llmProvidersDirty = true; };
      providerListEl.addEventListener("input", markDirty);
      providerListEl.addEventListener("change", markDirty);
    }
    const maskCheckbox = document.getElementById("setLlmMask");
    if (state.busyBatch) syncBatchControls();
    const shiftCheckbox = document.getElementById("setLlmShift");
    const shiftHint = document.getElementById("setLlmShiftHint");
    if (maskCheckbox && shiftCheckbox) {
      const syncShift = () => {
        shiftCheckbox.disabled = !maskCheckbox.checked;
        document.getElementById("setLlmMaskWarning").hidden = maskCheckbox.checked;
        if (shiftHint) shiftHint.textContent = maskCheckbox.checked ? "" : "（需开启脱敏后生效）";
      };
      maskCheckbox.addEventListener("change", syncShift);
      syncShift();
    }
  }

  async function showLlmCallDetail(id) {
    try {
      const d = await api(`/api/llm/calls/${id}`);
      const c = d.call || {};
      const tr = d.transcript || {};
      openModal({
        title: `调用详情 #${c.id}`,
        wide: true,
        body: `
          <div class="kv" style="margin-bottom:10px;">
            <div class="k">时间 / 耗时</div><div class="v">${esc(fmtTime(c.started_at))} → ${esc(fmtTime(c.finished_at))}${c.duration_ms != null ? `（${(c.duration_ms / 1000).toFixed(1)} 秒）` : ""}</div>
            <div class="k">类型 / 模型</div><div class="v">${esc(c.type_label || c.call_type || "")} ｜ ${esc(c.model || "—")}</div>
            <div class="k">状态</div><div class="v">${esc(c.status || "")}${c.error_message ? "　" + esc(c.error_message) : ""}</div>
            <div class="k">Token 用量</div><div class="v">输入 ${c.prompt_tokens || 0} ｜ 输出 ${c.completion_tokens || 0} ｜ 合计 ${c.total_tokens || 0}</div>
          </div>
          <div class="card-title">请求（不含密钥） ${callMaskBadge(c)}</div>
          <pre class="code-box">${esc(tr.prompt || "（无请求内容留存）")}</pre>
          <div class="card-title" style="margin-top:10px;">响应</div>
          <pre class="code-box">${esc(tr.answer || "（无响应内容留存）")}</pre>`,
        footer: `<button class="btn btn-primary" data-action="close-modal">关闭</button>`,
      });
    } catch (err) { toast(err.message, "err"); }
  }

  async function saveLlmSettings() {
    try {
      const mask = document.getElementById("setLlmMask");
      const changes = {
        llm_enabled: document.getElementById("setLlmEnabled").checked,
        shift_dates: document.getElementById("setLlmShift").checked,
        timeout: parseInt(document.getElementById("setLlmTimeout").value, 10) || 120,
        max_tokens: parseInt((document.getElementById("setLlmMaxTokens") || {}).value, 10) || 131072,
      };
      // 未更改开关时不回写，避免另一窗口重新开启脱敏后被旧页面静默关闭。
      if (mask.checked !== mask.defaultChecked) {
        changes.mask = mask.checked;
        if (!changes.mask) {
          const ok = await confirmDialog("确认关闭患者信息脱敏？",
            "关闭后，审核和反馈草稿中的患者姓名、住院号、床号和真实日期等信息可能直接发送给配置的模型服务，并随请求和响应保存在本地调用日志中。请确认已获授权，且符合院内数据管理要求。",
            "确认关闭脱敏", true);
          if (!mask.isConnected) return;
          if (!ok) {
            mask.checked = true;
            mask.dispatchEvent(new Event("change"));
            return;
          }
          changes.confirm_disable_mask = true;
        }
      }
      const saved = await apiJson("/api/settings", "PATCH", changes);
      mask.defaultChecked = saved.settings.mask !== false;
      if (mask.isConnected) {
        mask.checked = mask.defaultChecked;
        mask.dispatchEvent(new Event("change"));
      }
      toast("设置已保存");
      // 只局部刷新状态徽标与顶栏，不重绘上方模型列表，避免丢弃未保存的模型修改
      try {
        await loadOverview();
        await loadLlmPage();
      } catch (e) { /* 忽略刷新失败，不影响保存结果 */ }
      const s = state.settings || {};
      const cfg = s.settings || {};
      const provs = s.all_provider_configs || [];
      const hasAnyKey = provs.some((p) => p.has_key) || (s.providers || []).length > 0;
      const label = !cfg.llm_enabled ? "大模型辅助未开启" : (hasAnyKey ? (s.status || "大模型已开启") : "未配置可用 API Key");
      const cls = hasAnyKey && cfg.llm_enabled ? "badge-purple" : (cfg.llm_enabled ? "badge-warn" : "badge-muted");
      const wrap = document.getElementById("llmStatusBadgeWrap");
      if (wrap) wrap.innerHTML = badge(label, cls);
    } catch (err) { toast(err.message, "err"); }
  }

  function collectProviderConfigs() {
    const rows = Array.from(document.querySelectorAll("#providerConfigList [data-provider-row]"));
    if (!rows.length) throw new Error("至少需要保留一个模型配置");
    const providers = [];
    const keys = {};
    rows.forEach((row) => {
      const key = row.dataset.key || "";
      const name = row.querySelector(".provider-name").value.trim();
      const model = row.querySelector(".provider-model").value.trim();
      const baseUrl = row.querySelector(".provider-base-url").value.trim();
      if (!model || !baseUrl) throw new Error("请完整填写每个模型的 Base URL 和模型 ID");
      if (!/^https?:\/\//i.test(baseUrl)) throw new Error("Base URL 需要以 http:// 或 https:// 开头");
      const effortEl = row.querySelector(".provider-reasoning-effort");
      const reasoningEffort = effortEl ? effortEl.value : "";
      providers.push({ key, name: name || model, base_url: baseUrl, model, reasoning_effort: reasoningEffort });
      const apiKey = row.querySelector(".provider-api-key").value.trim();
      if (apiKey) keys[key] = apiKey;
    });
    return { providers, keys };
  }

  function addProviderRow() {
    const list = document.getElementById("providerConfigList");
    if (!list) return;
    const used = new Set(Array.from(list.querySelectorAll("[data-provider-row]")).map((el) => el.dataset.key || ""));
    let n = 1;
    let key = "";
    do { key = `custom-${n++}`; } while (used.has(key));
    const holder = document.createElement("div");
    holder.innerHTML = providerRowHTML({ key, name: "", base_url: "", model: "", reasoning_effort: "", has_key: false });
    const row = holder.firstElementChild;
    const empty = list.querySelector(".empty-hint");
    if (empty) empty.remove();
    list.appendChild(row);
    state.llmProvidersDirty = true;
    const first = row.querySelector(".provider-name");
    if (first) first.focus();
  }

  async function saveLlmProviders(silent) {
    try {
      const payload = collectProviderConfigs();
      await apiJson("/api/llm/providers", "PUT", payload);
    } catch (err) {
      toast(err.message, "err");
      return false;
    }
    state.llmProvidersDirty = false;
    if (!silent) toast("模型与 API Key 已保存");
    // 刷新概览/缓存失败不影响已保存成功的事实；静默保存（测试前自动保存）绝不重绘页面吞掉用户输入
    try {
      await loadOverview();
      await loadLlmPage();
    } catch (e) { /* ignore refresh error */ }
    if (!silent && !state.llmProvidersDirty) {
      renderLlmPage();
    }
    return true;
  }

  async function clearProviderKey(key) {
    try {
      await apiJson("/api/llm/providers", "PUT", { clear_keys: [key] });
      toast("已清除该模型的 API Key");
      // 仅局部更新对应行的密钥状态，保留其他行尚未保存的修改
      const safeKey = String(key || "").replace(/["\\]/g, "");
      const row = document.querySelector(`[data-provider-row][data-key="${safeKey}"]`);
      if (row) {
        const headBadges = row.querySelectorAll(".provider-head .badge");
        if (headBadges.length > 1) {
          headBadges[1].className = "badge badge-warn";
          headBadges[1].textContent = "未填密钥";
        }
        const keyInput = row.querySelector(".provider-api-key");
        if (keyInput) {
          keyInput.value = "";
          keyInput.placeholder = "请输入 API Key";
          const label = keyInput.closest(".field") && keyInput.closest(".field").querySelector("label");
          if (label) label.textContent = "API Key （未配置，填写后即可调用）";
        }
        const clearBtn = row.querySelector('[data-action="provider-clear-key"]');
        if (clearBtn) {
          const wrapper = clearBtn.parentElement;
          if (wrapper) wrapper.remove();
          else clearBtn.remove();
        }
      }
      if (state.settings && Array.isArray(state.settings.all_provider_configs)) {
        const item = state.settings.all_provider_configs.find((p) => p.key === key);
        if (item) item.has_key = false;
      }
      try { await loadOverview(); } catch (e) { /* ignore */ }
    } catch (err) { toast(err.message, "err"); }
  }

  async function resetLlmProviders() {
    const ok = await confirmDialog("恢复默认云端模型", "将删除本机自定义模型清单，恢复内置的云端默认模型列表（已保存的 API Key 不会删除）；页面上尚未保存的模型修改也会一并重置。确定继续吗？", "恢复默认", false);
    if (!ok) return;
    try {
      await apiJson("/api/llm/providers", "PUT", { reset_providers: true });
      toast("已恢复默认云端模型列表");
      await loadOverview();
      await loadLlmPage();
      renderLlmPage();
    } catch (err) { toast(err.message, "err"); }
  }

  async function testLlm() {
    if (state.busyBatch) { toast(batchConflict, "err"); return; }
    try {
      // 如果用户在模型配置区填了新 API Key 或修改了 Base URL / 模型 ID / 推理强度但尚未点保存，测试连接前先自动保存，避免测到旧配置
      const pendingKey = Array.from(document.querySelectorAll("#providerConfigList .provider-api-key")).some((el) => el.value.trim());
      if (pendingKey || state.llmProvidersDirty) {
        const saved = await saveLlmProviders(true);
        if (!saved) return;
      }
      const res = await withBusy("正在测试大模型连接（实时输出见下方）…", () => apiJson("/api/settings/test", "POST", {}));
      if (res.ok) {
        openModal({
          title: "模型连接成功",
          body: `<div class="modal-note">模型：${esc(res.provider || "")} / ${esc(res.model || "")}，耗时 ${esc(res.elapsed)} 秒，tokens ${esc((res.usage || {}).total_tokens || 0)}</div><pre class="code-box">${esc(res.text || "")}</pre>`,
          footer: `<button class="btn btn-primary" data-action="close-modal">关闭</button>`,
        });
      } else {
        openModal({
          title: "模型连接失败",
          body: `<div class="modal-warn">${esc(res.error || "未知错误")}</div>`,
          footer: `<button class="btn btn-primary" data-action="close-modal">关闭</button>`,
        });
      }
    } catch (err) { toast(err.message, "err"); }
  }

  // ------------------------------------------------------------------ 整改文档
  const RC_UNKNOWN_SIGNER = "未识别签名";
  const RC_PENDING_SIGNER = "待确认责任人";
  const RC_STATUS_OPTIONS = [
    ["accepted", "已确认问题", "默认纳入"],
    ["pending", "待确认问题", "可选纳入"],
    ["dismissed", "已忽略（误报）", "一般无需纳入"],
  ];
  const RC_SOURCE_LABELS = {
    row: "行签名列",
    header_first_record: "表头（首条胎心记录签名）",
    bottom: "底部签名",
    row_fallback: "行签名列（兜底）",
    bottom_fallback: "底部签名（兜底）",
    cross_doc_row: "跨文书行签名",
    cross_doc_bottom: "跨文书底部签名",
    manual: "人工指定",
    unknown: "未识别",
    unlocated: "证据未定位",
  };
  function rcSelectedStatuses() {
    return RC_STATUS_OPTIONS.map(([key]) => key).filter((key) => state.rcStatuses[key]);
  }
  function rcCaseCount(c, statuses) {
    const map = { accepted: "findings_accepted", pending: "findings_pending", dismissed: "findings_dismissed" };
    return (statuses || []).reduce((sum, key) => sum + Number(c[map[key]] || 0), 0);
  }
  function rcCaseExportedCount(c, statuses) {
    const map = {
      accepted: "findings_accepted_exported",
      pending: "findings_pending_exported",
      dismissed: "findings_dismissed_exported",
    };
    return (statuses || []).reduce((sum, key) => sum + Number(c[map[key]] || 0), 0);
  }
  function rcCaseExportedAt(c, statuses) {
    const byStatus = c && c.rectification_exported_at_by_status;
    if (byStatus && typeof byStatus === "object") {
      let best = "";
      for (const key of statuses || []) {
        const ts = String(byStatus[key] || "");
        if (ts > best) best = ts;
      }
      return best;
    }
    return String((c && c.rectification_exported_at) || "");
  }
  function rcCaseExportState(c, statuses) {
    const total = rcCaseCount(c, statuses);
    const exported = Math.min(total, rcCaseExportedCount(c, statuses));
    const unexported = Math.max(0, total - exported);
    const exportedAt = exported > 0 ? rcCaseExportedAt(c, statuses) : "";
    const otherExported = Number(c.findings_exported_total || 0) > exported;
    if (total > 0) {
      if (unexported === 0) return { state: "exported", tab: "exported", total, exported, unexported: 0, exportedAt, otherExported };
      if (exported > 0) return { state: "partial", tab: "unexported", total, exported, unexported, exportedAt, otherExported };
      return { state: "unexported", tab: "unexported", total, exported: 0, unexported: total, exportedAt: "", otherExported };
    }
    return { state: "none", tab: "none", total: 0, exported: 0, unexported: 0, exportedAt: "", otherExported };
  }
  function rcExportTabCounts(statuses) {
    const counts = { unexported: 0, exported: 0, none: 0, all: (state.rcCases || []).length };
    for (const c of state.rcCases || []) {
      const tab = rcCaseExportState(c, statuses).tab;
      if (tab === "unexported") counts.unexported += 1;
      else if (tab === "exported") counts.exported += 1;
      else counts.none += 1;
    }
    return counts;
  }
  function rcSelectAllLabel() {
    if ((state.rcKeyword || "").trim()) return "全选当前结果";
    if (state.rcExportTab === "unexported") return "全选未导出";
    if (state.rcExportTab === "exported") return "全选已导出";
    return "全选全部可导出";
  }
  const RC_ROSTER_RANK = { matched: 0, ambiguous: 1, unmatched: 2, unknown: 3, unlocated: 3 };
  const RC_SEV_RANK = { 高: 0, 中: 1, 低: 2 };
  const RC_STATUS_TIME_LABELS = { accepted: "确认时间", dismissed: "忽略时间", pending: "生成时间" };
  // 整改文档排序与导入后的病例列表保持一致（最新导入的病例在前，与后端一致）；
  // 同一病例内按严重度/文书/页码/问题 ID，确认时间不影响顺序
  function rcSortFindings(list) {
    return [...(list || [])].sort((a, b) => {
      const ca = Number(a.case_id || 0);
      const cb = Number(b.case_id || 0);
      if (ca !== cb) return cb - ca;
      const ra = RC_SEV_RANK[a.severity] ?? 9;
      const rb = RC_SEV_RANK[b.severity] ?? 9;
      if (ra !== rb) return ra - rb;
      const ka = [Number(a.document_id || 0), Number(a.page_index || 0), Number(a.id || 0)];
      const kb = [Number(b.document_id || 0), Number(b.page_index || 0), Number(b.id || 0)];
      for (let i = 0; i < ka.length; i++) if (ka[i] !== kb[i]) return ka[i] - kb[i];
      return 0;
    });
  }
  function rcIsPendingGroup(g) {
    if (!g) return false;
    const name = String(g.signer || "").trim();
    return !!(g.unknown || g.roster_status === "unknown" || g.roster_status === "unlocated" || name === RC_UNKNOWN_SIGNER || name === RC_PENDING_SIGNER);
  }
  function rcCanExport(g) {
    return !!g && g.roster_status === "matched" && !rcIsPendingGroup(g) &&
      (state.rcNurses || []).some((n) => Number(n.id) === Number(g.roster_id) && n.name === g.signer);
  }
  async function loadRectification() {
    // 返回时病例可能已重审、改判或移动，不复用旧责任人预览。
    state.rcPreview = null;
    const [casesRes, nursesRes] = await Promise.all([api("/api/cases"), api("/api/nurses")]);
    state.rcCases = casesRes.cases || [];
    state.rcNurses = nursesRes.nurses || [];
    const existing = new Set(state.rcCases.filter((c) => rcCaseCount(c, rcSelectedStatuses()) > 0).map((c) => Number(c.id)));
    state.rcCaseIds = (state.rcCaseIds || []).map((x) => Number(x)).filter((id) => existing.has(id));
  }
  function rcNormalizePreview() {
    const preview = state.rcPreview;
    if (!preview) return;
    const merged = new Map();
    (preview.groups || []).forEach((g, index) => {
      const name = String(g.signer || "").trim() || RC_UNKNOWN_SIGNER;
      const pending = rcIsPendingGroup({ ...g, signer: name });
      // 未识别签名/待确认责任人不按姓名合并：每个病例/文书各自一个分组，分别指定责任人
      const key = pending
        ? `pending:${g.group_key || `${name}:${index}`}`
        : g.roster_id != null
          ? `nurse:${g.roster_id}`
          : `name:${name.replace(/\s+/g, "")}`;
      if (!merged.has(key)) {
        merged.set(key, {
          ...g,
          group_key: g.group_key || key,
          signer: name,
          unknown: name === RC_UNKNOWN_SIGNER,
          roster_status: g.roster_status || (name === RC_UNKNOWN_SIGNER ? "unknown" : name === RC_PENDING_SIGNER ? "unlocated" : "unmatched"),
          match_types: [...(g.match_types || [])],
          ocr_names: [...(g.ocr_names || [])],
          candidates: [...(g.candidates || [])],
          match_note: g.match_note || "",
          findings: [],
          sources: [],
        });
      }
      const target = merged.get(key);
      target.findings.push(...(g.findings || []));
      target.sources = Array.from(new Set([...(target.sources || []), ...(g.sources || [])]));
      target.ocr_names = Array.from(new Set([...(target.ocr_names || []), ...(g.ocr_names || [])]));
      target.match_types = Array.from(new Set([...(target.match_types || []), ...(g.match_types || [])]));
      if (target.roster_id == null && g.roster_id != null) target.roster_id = g.roster_id;
      if ((RC_ROSTER_RANK[g.roster_status] ?? 9) < (RC_ROSTER_RANK[target.roster_status] ?? 9)) {
        target.roster_status = g.roster_status;
      }
      if (!target.candidates.length && (g.candidates || []).length) target.candidates = [...g.candidates];
      const notes = String(target.match_note || "").split("；").filter(Boolean);
      String(g.match_note || "").split("；").filter(Boolean).forEach((n) => { if (!notes.includes(n)) notes.push(n); });
      target.match_note = notes.join("；");
      if (name === RC_UNKNOWN_SIGNER) target.roster_status = "unknown";
      else if (name === RC_PENDING_SIGNER) target.roster_status = "unlocated";
    });
    const groups = Array.from(merged.values()).filter((g) => (g.findings || []).length > 0).map((g) => {
      const cases = new Set(g.findings.map((f) => f.case_id));
      const scores = g.findings
        .filter((f) => !["unknown", "unlocated", "manual", "row_fallback", "bottom_fallback"].includes(String(f.signer_source || "")))
        .map((f) => Number(f.signer_score || 0));
      const confidence = scores.length ? scores.reduce((a, b) => a + b, 0) / scores.length : Number(g.confidence || 0);
      const isUnknown = g.signer === RC_UNKNOWN_SIGNER;
      const isPending = isUnknown || g.signer === RC_PENDING_SIGNER;
      return {
        ...g,
        findings: rcSortFindings(g.findings),
        unknown: isUnknown,
        roster_status: isUnknown ? "unknown" : g.signer === RC_PENDING_SIGNER ? "unlocated" : g.roster_status,
        match_types: isPending ? [] : g.match_types,
        candidates: isPending ? [] : g.candidates,
        ocr_names: isPending ? [] : g.ocr_names.filter((n) => n && n !== RC_UNKNOWN_SIGNER && n !== RC_PENDING_SIGNER),
        finding_count: g.findings.length,
        case_count: cases.size,
        confidence: Math.round(confidence * 1000) / 1000,
        sources: g.sources.filter((s) => (s !== "unknown" && s !== "unlocated") || isPending),
      };
    });
    groups.sort((a, b) => {
      const ra = RC_ROSTER_RANK[a.roster_status] ?? 9;
      const rb = RC_ROSTER_RANK[b.roster_status] ?? 9;
      if (ra !== rb) return ra - rb;
      if (b.finding_count !== a.finding_count) return b.finding_count - a.finding_count;
      return a.signer.localeCompare(b.signer, "zh-CN");
    });
    preview.groups = groups;
    preview.summary = {
      ...(preview.summary || {}),
      case_count: new Set(groups.flatMap((g) => g.findings.map((f) => f.case_id))).size,
      finding_count: groups.reduce((n, g) => n + g.finding_count, 0),
      group_count: groups.length,
      unknown_findings: groups.filter((g) => g.unknown).reduce((n, g) => n + g.finding_count, 0),
      unlocated_findings: groups.filter((g) => g.roster_status === "unlocated").reduce((n, g) => n + g.finding_count, 0),
      unmatched_findings: groups.filter((g) => g.roster_status === "ambiguous" || g.roster_status === "unmatched").reduce((n, g) => n + g.finding_count, 0),
      roster_count: (state.rcNurses || []).length,
    };
  }
  // 初次预览和每次改派后均从剩余分组计数，避免按提示文案的前缀猜测问题是否已解决。
  function rcPreviewWarnings(preview) {
    const unresolved = (preview.groups || []).filter((g) => !rcCanExport(g));
    const count = (groups) => groups.reduce((sum, g) => sum + g.findings.length, 0);
    const unknown = count(unresolved.filter((g) => g.unknown || g.roster_status === "unknown"));
    const unlocated = count(unresolved.filter((g) => g.roster_status === "unlocated"));
    const unmatched = count(unresolved) - unknown - unlocated;
    const warnings = [];
    if (unknown) {
      warnings.push(`${unknown} 条问题未识别到责任人签名（如电子体温单无签名栏或 OCR 未识别），请对照原图分别指定责任人。`);
      if (preview.ocr_errors?.length) warnings.push("部分签名识别失败，详见技术详情。");
      else if (preview.summary?.ocr_available === false) warnings.push("当前无法使用签名识别，请手动指定责任人。");
    }
    if (unlocated) warnings.push(`${unlocated} 条问题的证据无法定位到具体记录行，已归入“待确认责任人”，请逐项确认。`);
    if (unmatched) warnings.push(`${unmatched} 条问题暂未对应到护士名单，请在分组中核对或新建护士。`);
    if (unresolved.length && !state.rcNurses.length) warnings.push("尚未维护护士名单，请先添加护士。");
    return warnings;
  }
  function rcMatchBadge(g) {
    if (g.roster_status === "unknown") return badge("未识别签名", "badge-warn");
    if (g.roster_status === "unlocated") return badge("待确认责任人", "badge-warn");
    if (g.roster_status === "matched") {
      const types = g.match_types || [];
      if (types.includes("fuzzy") && !types.includes("exact") && !types.includes("alias")) return badge("模糊匹配", "badge-warn");
      if (types.includes("manual") && !types.includes("exact") && !types.includes("alias") && !types.includes("fuzzy")) return badge("已指定护士", "badge-ok");
      return badge("名单匹配", "badge-ok");
    }
    if (g.roster_status === "ambiguous") return badge("需确认对应护士", "badge-warn");
    return badge("名单中未找到", "badge-warn");
  }
  function rcGroupHtml(g, idx) {
    const nurses = state.rcNurses || [];
    const status = g.roster_status || (g.unknown ? "unknown" : "unmatched");
    const needsAction = status !== "matched";
    const candidates = Array.isArray(g.candidates) ? g.candidates : [];
    const combinedGroup = Boolean(g.combined_signer) || (g.ocr_names || []).some((n) => rcIsCombinedRosterName(n, nurses));
    const candidateBtns = candidates.length
      ? `<div class="rc-candidates"><span class="muted xs">${status === "ambiguous" ? "可能是：" : "对应到："}</span>${candidates.map((c) => `<button class="btn btn-xs rc-candidate-btn" data-action="rc-assign-nurse" data-idx="${idx}" data-nurse-id="${c.id}" title="${combinedGroup ? `仅把本组责任人指定为${esc(c.name)}（双人签名不记为单人别名）` : `指定本组责任人为${esc(c.name)}`}">${esc(c.name)}</button>`).join("")}</div>`
      : "";
    const pageSigners = needsAction && Array.isArray(g.page_signers) ? g.page_signers : [];
    const pageSignerBtns = pageSigners.length
      ? `<div class="rc-candidates"><span class="muted xs">相关页面的签名护士：</span>${pageSigners.map((c) => `<button class="btn btn-xs rc-candidate-btn" data-action="rc-assign-nurse" data-idx="${idx}" data-nurse-id="${c.id}" title="指定本组责任人为${esc(c.name)}">${esc(c.name)}</button>`).join("")}</div>`
      : "";
    const selectOptions = nurses.length
      ? `<select class="select rc-merge-select" data-change="rc-assign-select" data-idx="${idx}" title="${combinedGroup ? "仅指定本组责任人（双人签名不记为单人别名）" : "指定本组责任人"}">
          <option value="">${needsAction ? "对应到名单护士…" : "调整责任人…"}</option>
          ${nurses.map((n) => `<option value="${n.id}" ${Number(g.roster_id) === Number(n.id) ? "disabled" : ""}>${esc(n.name)}${Number(g.roster_id) === Number(n.id) ? "（当前）" : ""}</option>`).join("")}
        </select>`
      : "";
    const newBtn = needsAction ? `<button class="btn btn-sm" data-action="rc-new-nurse" data-idx="${idx}" title="把本组责任人新建到护士名单">＋ 新建护士</button>` : "";
    const ocrNames = (g.ocr_names || []).filter((n) => n && n !== g.signer);
    const noteParts = [];
    if (g.match_note) noteParts.push(g.match_note);
    else if (status === "matched" && ocrNames.length) noteParts.push(`OCR 识别为“${ocrNames.join("、")}”，已对应到名单“${g.signer}”`);
    else if (status === "unmatched") noteParts.push(`OCR 识别为“${g.signer}”，名单中未找到对应护士，请对应到名单中的护士或新建护士`);
    else if (status === "ambiguous") noteParts.push(`OCR 识别为“${ocrNames[0] || g.signer}”，请从候选中确认对应护士`);
    else if (status === "unknown") noteParts.push("未识别到签名，请指定责任人");
    else if (status === "unlocated") noteParts.push("证据无法定位到具体记录行，未自动判定责任人，请逐项确认责任人");
    const noteHtml = noteParts.length ? `<div class="rc-group-note muted xs">${esc(noteParts.join("；"))}</div>` : "";
    const confidenceBadge = g.confidence
      ? badge(`OCR ${Math.round(Number(g.confidence) * 100)}%`, Number(g.confidence) >= 0.75 ? "badge-ok" : "badge-warn")
      : "";
    const groupFindings = g.findings || [];
    const sessionExportedCount = groupFindings.filter((f) => f.exported_in_session).length;
    const prevExportedCount = groupFindings.filter((f) => Boolean(f.rectification_exported_at)).length;
    const groupExportBadge = groupFindings.length && sessionExportedCount === groupFindings.length
      ? badge("本次已导出", "badge-ok")
      : groupFindings.length && prevExportedCount === groupFindings.length
        ? badge("此前已导出", "badge-muted")
        : prevExportedCount > 0
          ? badge(`含此前已导出 ${prevExportedCount}/${groupFindings.length}`, "badge-warn")
          : "";
    const findingsHtml = (g.findings || []).map((f) => {
      const evidence = String(f.evidence || "");
      const shortEvidence = evidence.length > 240 ? evidence.slice(0, 240) + "…" : evidence;
      const statusTime = f.status_updated_at || f.created_at || "";
      const statusTimeHtml = statusTime ? ` · <span class="rc-finding-time">${esc(RC_STATUS_TIME_LABELS[f.status] || "状态时间")} ${esc(fmtTime(statusTime))}</span>` : "";
      const isManual = String(f.signer_source || "") === "manual";
      const findingAssign = needsAction || nurses.length > 1 || isManual
        ? nurses.length
          ? `<div class="rc-finding-assign"><span class="muted xs">本条责任人：</span><select class="select rc-finding-select" data-change="rc-assign-finding" data-idx="${idx}" data-fid="${f.id}" title="只把本条问题指定给该护士（自动保存）"><option value="">${isManual ? "调整本条责任人…" : "指定本条责任人…"}</option>${nurses.map((n) => `<option value="${n.id}" ${Number(g.roster_id) === Number(n.id) ? "disabled" : ""}>${esc(n.name)}${Number(g.roster_id) === Number(n.id) ? "（当前）" : ""}</option>`).join("")}${isManual ? `<option value="__clear__">恢复自动识别</option>` : ""}</select>${isManual ? badge("已手动指定", "badge-ok") : ""}</div>`
          : `<div class="rc-finding-assign muted xs">如需逐条指定责任人，请先在右上角“护士名单”中添加护士。</div>`
        : "";
      const firstRel = (f.related_docs || []).find((d) => d && d.document_id && d.page) || (f.related_docs || []).find((d) => d && d.document_id);
      const srcDocId = f.document_id || (firstRel && firstRel.document_id) || "";
      const srcPage = f.page_index || (firstRel && firstRel.page) || 1;
      const srcParams = new URLSearchParams();
      if (srcDocId) srcParams.set("doc", String(srcDocId));
      if (srcDocId && srcPage) srcParams.set("page", String(srcPage));
      if (f.id) srcParams.set("finding", String(f.id));
      const srcHref = f.case_id ? `#/case/${f.case_id}${srcParams.toString() ? "?" + srcParams.toString() : ""}` : "";
      const exportedBadge = f.rectification_exported_at
        ? `<span class="badge badge-ok" title="最近导出时间：${esc(fmtTime(f.rectification_exported_at))}">已导出 ${esc(fmtShortTime(f.rectification_exported_at))}</span>`
        : "";
      return `<div class="rc-finding">
        <div class="rc-finding-head">
          ${badge(f.severity || "低", SEV_BADGE[f.severity] || "badge-muted")}
          ${badge(f.category || "其他", "badge-muted")}
          <span class="rc-finding-title">${esc(f.title || "未命名问题")}</span>
          ${exportedBadge}
          ${srcHref ? `<a class="btn btn-xs rc-source-link" href="${esc(srcHref)}" target="_blank" rel="noopener" title="在新标签页打开原病例文书核对签名（保留当前整改预览）">查看原文 ↗</a>` : ""}
        </div>
        <div class="rc-finding-meta muted xs">${esc(f.patient_name || "（未填姓名）")}${f.case_code ? `（${esc(f.case_code)}）` : ""} · ${esc(f.location || f.document_title || "页码待核")} · ${esc(f.doc_type_name || "—")}${statusTimeHtml}</div>
        ${findingAssign}
        <div class="rc-finding-line"><span class="k">问题说明</span><span>${esc(f.reason || "—")}</span></div>
        <div class="rc-finding-line"><span class="k">整改建议</span><span>${esc(f.suggestion || "请核对 HIS 原始记录并按规范修改。")}</span></div>
        ${shortEvidence ? `<div class="rc-finding-line"><span class="k">原文依据</span><span class="rc-evidence">${esc(shortEvidence)}</span></div>` : ""}
      </div>`;
    }).join("");
    return `<div class="rc-group ${status === "unknown" ? "unknown" : ""} ${needsAction ? "rc-needs-action" : ""}">
      <div class="rc-group-head">
        <div class="rc-group-main">
          <div class="rc-group-name">
            <span class="rc-group-signer">${esc(g.signer)}</span>
            ${rcMatchBadge(g)}
            ${badge(`${g.finding_count} 条问题 · ${g.case_count} 例`, "badge-info")}
            ${groupExportBadge}
            ${confidenceBadge}
            <span class="muted xs">来源：${(g.sources || []).map((s) => esc(RC_SOURCE_LABELS[s] || s)).join("、")}</span>
          </div>
          ${noteHtml}
          ${combinedGroup ? "" : rcRememberOption(rcLearnableAliases(g, ""), idx)}
          ${candidateBtns}
          ${pageSignerBtns}
        </div>
        <div class="rc-group-actions">
          ${selectOptions}
          ${newBtn}
          <button class="btn btn-sm btn-primary" data-action="rc-export-one" data-idx="${idx}" ${rcCanExport(g) ? "" : "disabled"} title="导出该责任人的整改通知单 PDF（只包含该责任人）">导出 / 打印 PDF</button>
        </div>
      </div>
      <div class="rc-findings">${findingsHtml}</div>
    </div>`;
  }
  function rcMatchesKeyword(c, kw) {
    if (!kw) return true;
    return [c.patient_name, c.inpatient_no, c.case_code, c.bed_no, c.department].some((v) => String(v || "").toLowerCase().includes(kw));
  }
  function rcFilteredCases(tabOverride) {
    const kw = (state.rcKeyword || "").trim().toLowerCase();
    const statuses = rcSelectedStatuses();
    const tab = tabOverride || state.rcExportTab || "unexported";
    return (state.rcCases || []).filter((c) => {
      if (tab !== "all" && rcCaseExportState(c, statuses).tab !== tab) return false;
      return rcMatchesKeyword(c, kw);
    });
  }
  function rcHiddenSelectionCount(visibleCases) {
    const visible = new Set((visibleCases || []).map((c) => Number(c.id)));
    return (state.rcCaseIds || []).filter((id) => !visible.has(Number(id))).length;
  }
  function rcUpdateSelection(visibleCases) {
    const hidden = rcHiddenSelectionCount(visibleCases);
    const statuses = rcSelectedStatuses();
    document.getElementById("rcSelectedCount").textContent = String(state.rcCaseIds.length);
    document.getElementById("rcHiddenCount").textContent = hidden ? `（其中 ${hidden} 个不在当前列表中）` : "";
    document.getElementById("rcPreviewBtn").disabled = state.busyBatch || !state.rcCaseIds.length;
    const selectVisible = mainEl.querySelector('[data-action="rc-case-all"]');
    if (selectVisible) {
      selectVisible.textContent = rcSelectAllLabel();
      selectVisible.disabled = !visibleCases.some((c) => rcCaseCount(c, statuses) > 0);
    }
    const selectLibrary = mainEl.querySelector('[data-action="rc-case-all-library"]');
    if (selectLibrary) selectLibrary.disabled = !state.rcCases.some((c) => rcCaseCount(c, statuses) > 0);
    const selectedSet = new Set((state.rcCaseIds || []).map((x) => Number(x)));
    let selectedUnexported = 0;
    let selectedExported = 0;
    for (const c of state.rcCases || []) {
      if (!selectedSet.has(Number(c.id))) continue;
      const info = rcCaseExportState(c, statuses);
      if (info.unexported > 0) selectedUnexported += 1;
      if (info.exported > 0 || info.state === "exported") selectedExported += 1;
    }
    const markExported = mainEl.querySelector('[data-action="rc-mark-exported"]');
    if (markExported) {
      const showMark = state.rcExportTab !== "exported" || selectedUnexported > 0;
      markExported.classList.toggle("hidden", !showMark);
      markExported.disabled = state.rcMarkingExport || !selectedUnexported;
    }
    const markUnexported = mainEl.querySelector('[data-action="rc-mark-unexported"]');
    if (markUnexported) {
      const showReset = state.rcExportTab === "exported" || selectedExported > 0;
      markUnexported.classList.toggle("hidden", !showReset);
      markUnexported.disabled = state.rcMarkingExport || !selectedExported;
    }
  }
  function rcCaseCountsHtml(c) {
    return `${badge(`已确认 ${Number(c.findings_accepted || 0)}`, c.findings_accepted ? "badge-ok" : "badge-muted")}
      ${badge(`待确认 ${Number(c.findings_pending || 0)}`, c.findings_pending ? "badge-warn" : "badge-muted")}
      ${badge(`已忽略 ${Number(c.findings_dismissed || 0)}`, "badge-muted")}`;
  }
  function rcCaseExportBadgeHtml(info) {
    if (info.state === "exported") {
      const shortTime = fmtShortTime(info.exportedAt);
      const title = info.exportedAt ? `最近导出时间：${fmtTime(info.exportedAt)}` : "已导出整改文档";
      return `<span class="badge badge-ok" title="${esc(title)}">已导出${shortTime ? ` · ${esc(shortTime)}` : ""}</span>`;
    }
    if (info.state === "partial") {
      const title = `当前问题范围内已导出 ${info.exported}/${info.total} 条，仍有 ${info.unexported} 条未导出`;
      return `<span class="badge badge-warn" title="${esc(title)}">部分已导出 ${info.exported}/${info.total}</span>`;
    }
    if (info.state === "unexported") {
      return `<span class="badge badge-info" title="尚未导出整改文档">未导出</span>`;
    }
    if (info.otherExported) {
      return `<span class="badge badge-muted" title="该病例在其他问题范围（如待确认或已忽略）存在已导出记录，勾选对应范围后可查看或重置">其他范围已导出</span>`;
    }
    return "";
  }
  function rcCaseAvailText(info) {
    if (info.total <= 0) return "无可导出";
    if (info.state === "partial") {
      return state.rcUnexportedOnly
        ? `本次导出 ${info.unexported} 条未导（跳过 ${info.exported} 条已导）`
        : `本次可导出 ${info.total} 条（${info.unexported} 条未导）`;
    }
    if (info.state === "exported" && state.rcUnexportedOnly) {
      return `已全部导出（${info.total} 条）`;
    }
    return `本次可导出 ${info.total} 条`;
  }
  function rcCaseRowHtml(c, selected, statuses) {
    const info = rcCaseExportState(c, statuses);
    const checked = selected.has(Number(c.id));
    const disabled = info.total <= 0;
    const exportBadge = rcCaseExportBadgeHtml(info);
    return `<label class="rc-case-row ${checked ? "active" : ""} ${disabled ? "disabled" : ""} ${info.state === "exported" ? "exported" : ""}">
      <input type="checkbox" data-change="rc-case" data-id="${c.id}" ${checked ? "checked" : ""} ${disabled ? "disabled" : ""}>
      <span class="rc-case-main">
        <span class="rc-case-name">${esc(c.patient_name || "（未填姓名）")}</span>
        <span class="muted xs">${esc(c.case_code || "")}${c.inpatient_no ? " · 住院号 " + esc(c.inpatient_no) : ""}${c.department ? " · " + esc(c.department) : ""}${c.bed_no ? " · 床号 " + esc(c.bed_no) : ""}</span>
      </span>
      ${exportBadge ? `<span class="rc-case-export">${exportBadge}</span>` : ""}
      <span class="rc-case-counts">${rcCaseCountsHtml(c)}</span>
      <span class="rc-case-avail">${esc(rcCaseAvailText(info))}</span>
    </label>`;
  }
  function rcCaseCardHtml(c, selected, statuses) {
    const info = rcCaseExportState(c, statuses);
    const checked = selected.has(Number(c.id));
    const disabled = info.total <= 0;
    const exportBadge = rcCaseExportBadgeHtml(info);
    const meta = [
      c.inpatient_no ? `住院号 ${esc(c.inpatient_no)}` : "",
      c.department ? esc(c.department) : "",
      c.bed_no ? `床号 ${esc(c.bed_no)}` : "",
    ].filter(Boolean).join(" · ");
    return `<label class="rc-case-card ${checked ? "active" : ""} ${disabled ? "disabled" : ""} ${info.state === "exported" ? "exported" : ""}" title="${disabled ? "当前问题范围内没有可导出问题" : "点击选择该病例"}">
      <input type="checkbox" data-change="rc-case" data-id="${c.id}" ${checked ? "checked" : ""} ${disabled ? "disabled" : ""}>
      <span class="rc-case-card-head">
        <span class="rc-case-name">${esc(c.patient_name || "（未填姓名）")}</span>
        <span class="rc-case-code">${esc(c.case_code || "")}</span>
      </span>
      ${meta ? `<span class="rc-case-card-meta">${meta}</span>` : ""}
      <span class="rc-case-counts">${rcCaseCountsHtml(c)}</span>
      <span class="rc-case-card-foot">
        <span class="rc-case-avail">${esc(rcCaseAvailText(info))}</span>
        ${exportBadge}
      </span>
    </label>`;
  }
  function rcCaseRowsHtml(cases, selected, statuses) {
    const kw = (state.rcKeyword || "").trim().toLowerCase();
    if (!cases.length) {
      const tab = state.rcExportTab || "unexported";
      if (kw) {
        const otherButtons = [];
        const inUnexported = tab !== "unexported" ? rcFilteredCases("unexported").length : 0;
        const inExported = tab !== "exported" ? rcFilteredCases("exported").length : 0;
        const inAll = tab !== "all" ? rcFilteredCases("all").length : 0;
        if (inUnexported) otherButtons.push(`<button type="button" class="btn btn-xs" data-action="rc-export-tab" data-tab="unexported">查看「未导出」（${inUnexported}）</button>`);
        if (inExported) otherButtons.push(`<button type="button" class="btn btn-xs" data-action="rc-export-tab" data-tab="exported">查看「已导出」（${inExported}）</button>`);
        if (!inUnexported && !inExported && inAll) otherButtons.push(`<button type="button" class="btn btn-xs" data-action="rc-export-tab" data-tab="all">查看「全部病例」（${inAll}）</button>`);
        const tabName = tab === "unexported" ? "未导出" : tab === "exported" ? "已导出" : "全部病例";
        return `<div class="empty-hint">${otherButtons.length ? `当前「${tabName}」中没有匹配的病例，其他选项卡有匹配结果：` : "没有匹配的病例，请调整搜索关键词。"}${otherButtons.length ? `<div class="rc-empty-actions">${otherButtons.join("")}</div>` : ""}</div>`;
      }
      if (!(state.rcCases || []).length) {
        return `<div class="empty-hint">还没有病例，请先在工作台上传并审核病历。</div>`;
      }
      if (!statuses.length) {
        return `<div class="empty-hint">请先在上方勾选至少一种「纳入问题」范围（例如「已确认问题」）。</div>`;
      }
      const counts = rcExportTabCounts(statuses);
      if (tab === "unexported") {
        if (counts.exported > 0) {
          return `<div class="empty-hint">当前问题范围内，可导出病例已全部导出（共 ${counts.exported} 例在「已导出」中）。<div class="rc-empty-actions"><button type="button" class="btn btn-xs" data-action="rc-export-tab" data-tab="exported">查看「已导出」</button></div></div>`;
        }
        return `<div class="empty-hint">当前问题范围内暂无待导出病例（另有 ${counts.none} 例当前无可导出问题，可在上方勾选「待确认问题」或在「全部病例」中查看）。<div class="rc-empty-actions"><button type="button" class="btn btn-xs" data-action="rc-export-tab" data-tab="all">查看「全部病例」</button></div></div>`;
      }
      if (tab === "exported") {
        return `<div class="empty-hint">还没有已导出的病例。在「未导出」中选择病例并导出 PDF 后，系统会自动归类到这里。<div class="rc-empty-actions"><button type="button" class="btn btn-xs" data-action="rc-export-tab" data-tab="unexported">前往「未导出」</button></div></div>`;
      }
      return `<div class="empty-hint">还没有病例，请先在工作台上传并审核病历。</div>`;
    }
    const cardMode = state.rcCaseView === "card";
    return cases.map((c) => (cardMode ? rcCaseCardHtml(c, selected, statuses) : rcCaseRowHtml(c, selected, statuses))).join("");
  }
  function setRcExportTab(tab) {
    const next = tab === "exported" || tab === "all" ? tab : "unexported";
    if (state.rcExportTab === next) return;
    state.rcExportTab = next;
    // 切到“未导出”默认仅纳入未导出问题（防部分已导出病例重复下发）；切到“已导出”自动放开以便补打/重导
    if (next === "unexported") state.rcUnexportedOnly = true;
    else if (next === "exported") state.rcUnexportedOnly = false;
    renderRectification();
    const listEl = mainEl.querySelector(".rc-case-list");
    if (listEl) listEl.scrollTop = 0;
    mainEl.querySelector(`[data-action="rc-export-tab"][data-tab="${next}"]`)?.focus({ preventScroll: true });
  }
  function refreshRcCaseList(options) {
    const listEl = mainEl.querySelector(".rc-case-list");
    if (!listEl) return;
    const statuses = rcSelectedStatuses();
    const selected = new Set((state.rcCaseIds || []).map((x) => Number(x)));
    listEl.classList.toggle("rc-case-grid", state.rcCaseView === "card");
    const visibleCases = rcFilteredCases();
    listEl.innerHTML = rcCaseRowsHtml(visibleCases, selected, statuses);
    rcUpdateSelection(visibleCases);
    if (options && options.resetScroll) listEl.scrollTop = 0;
  }
  function setRcCaseView(view) {
    const next = view === "card" ? "card" : "list";
    if (state.rcCaseView === next) return;
    state.rcCaseView = next;
    try { localStorage.setItem("v8.rcCaseView", next); } catch (e) { /* ignore */ }
    renderRectification();
    mainEl.querySelector(`[data-action="rc-case-view"][data-view="${next}"]`)?.focus({ preventScroll: true });
  }
  function renderRectification() {
    const prevList = mainEl.querySelector(".rc-case-list");
    const prevListScroll = prevList ? prevList.scrollTop : 0;
    const prevWindowScroll = window.scrollY || document.documentElement.scrollTop || 0;
    const statuses = rcSelectedStatuses();
    const selected = new Set((state.rcCaseIds || []).map((x) => Number(x)));
    const rcCardMode = state.rcCaseView === "card";
    const statusChecks = RC_STATUS_OPTIONS.map(([key, label, hint]) => `<label class="checkbox rc-status-check"><input type="checkbox" data-change="rc-status" data-status="${key}" ${state.rcStatuses[key] ? "checked" : ""}><span><b>${esc(label)}</b> <span class="muted xs">${esc(hint)}</span></span></label>`).join("");
    const tabCounts = rcExportTabCounts(statuses);
    const activeTab = state.rcExportTab || "unexported";
    const exportTabs = [
      ["unexported", "未导出", tabCounts.unexported],
      ["exported", "已导出", tabCounts.exported],
      ["all", "全部病例", tabCounts.all],
    ].map(([key, label, count]) => `<button type="button" role="tab" class="rc-tab ${activeTab === key ? "active" : ""}" aria-selected="${activeTab === key ? "true" : "false"}" data-action="rc-export-tab" data-tab="${key}">${esc(label)}<span class="rc-tab-count">${count}</span></button>`).join("");
    const visibleCases = rcFilteredCases();
    const caseRows = rcCaseRowsHtml(visibleCases, selected, statuses);
    const preview = state.rcPreview;
    let previewHtml = "";
    if (preview) {
      const sum = preview.summary || {};
      const groups = preview.groups || [];
      const warnings = rcPreviewWarnings(preview);
      const canExportAll = groups.length && groups.every(rcCanExport);
      const skippedExported = Number(sum.skipped_exported_findings) || 0;
      const skippedNoteHtml = skippedExported > 0 && groups.length
        ? `<div class="rc-skip-note">本次预览已自动跳过所选病例中 <b>${skippedExported}</b> 条此前已导出的问题，避免重复下发；如需一并补打，请取消勾选上方「仅纳入未导出问题」后重新生成预览。</div>`
        : "";
      const emptyPreviewMsg = skippedExported > 0
        ? `所选病例在当前问题范围内的 ${skippedExported} 条问题均已导出；如需补打或重新导出，请取消勾选上方「仅纳入未导出问题」后重新生成预览。`
        : "所选病例在当前问题范围内没有可导出的问题。";
      previewHtml = `<div class="card" id="rcResultCard" style="scroll-margin-top:70px;">
        <div class="row-between" style="margin-bottom:8px;">
          <div class="card-title" style="margin:0;">② 按责任人分组预览 <span class="muted xs">（每份 PDF 只包含一位责任人，每页页眉固定显示该责任人姓名，可直接分发打印）</span></div>
          <div class="row">
            <button class="btn btn-sm" data-action="rc-export-all" ${canExportAll ? "" : "disabled"} title="每个责任人单独一份 PDF，打包为 ZIP 下载">导出全部（每人一份 ZIP）</button>
            <button class="btn btn-sm" data-action="rc-export-combined" ${canExportAll ? "" : "disabled"} title="合并为一个 PDF，各责任人从新的一页开始">合并为一个 PDF</button>
          </div>
        </div>
        <div class="stat-grid rc-stat-grid">
          <div class="stat-card primary"><div class="stat-num">${Number(sum.case_count) || 0}</div><div class="stat-label">涉及病例</div></div>
          <div class="stat-card"><div class="stat-num">${Number(sum.finding_count) || 0}</div><div class="stat-label">纳入问题</div></div>
          <div class="stat-card"><div class="stat-num">${groups.filter(rcCanExport).length}</div><div class="stat-label">已确认责任人</div></div>
          <div class="stat-card ${sum.unmatched_findings ? "warn" : ""}"><div class="stat-num">${Number(sum.unmatched_findings) || 0}</div><div class="stat-label">未匹配名单</div></div>
          <div class="stat-card ${sum.unknown_findings ? "warn" : ""}"><div class="stat-num">${Number(sum.unknown_findings) || 0}</div><div class="stat-label">未识别签名</div></div>
          <div class="stat-card ${sum.unlocated_findings ? "warn" : ""}"><div class="stat-num">${Number(sum.unlocated_findings) || 0}</div><div class="stat-label">待确认责任人</div></div>
        </div>
        ${skippedNoteHtml}
        ${warnings.length ? `<div class="modal-warn rc-warnings" role="status">${warnings.map((w) => esc(w)).join("<br>")}</div>` : ""}
        ${preview.ocr_errors?.length ? `<details class="rc-ocr-errors"><summary>签名识别技术详情（${preview.ocr_errors.length}）</summary><pre class="code-box">${esc(preview.ocr_errors.join("\n"))}</pre></details>` : ""}
        <div class="muted xs" style="margin-bottom:10px;">OCR 识别出的姓名已自动与护士名单比对：仅一字之差的唯一相近姓名会标为“模糊匹配”，多候选或未找到时请先在分组卡片中对应到名单中的护士或新建护士，未确认不能导出；手动指定的责任人会自动保存，下次生成预览时沿用。护士姓名可在右上角“护士名单”中维护。</div>
        ${groups.length ? `<div class="rc-groups">${groups.map((g, idx) => rcGroupHtml(g, idx)).join("")}</div>` : `<div class="empty-hint">${esc(emptyPreviewMsg)}</div>`}
      </div>`;
    }
    mainEl.innerHTML = `
      <div class="page-head">
        <div>
          <h1 class="page-title">整改文档</h1>
          <div class="page-sub">选择病例与问题范围后，系统按文书签名人（表格行签名列与底部签名）OCR 识别，并与“护士名单”比对后按责任人分组，为每位责任人单独生成整改通知单 PDF，每份只包含一位责任人，可直接打印分发。</div>
        </div>
        <div class="row">
          <button class="btn btn-sm" data-action="rc-open-roster" title="维护护士名单：OCR 识别结果会自动与名单比对">护士名单（${(state.rcNurses || []).length}）</button>
        </div>
      </div>
      <div class="card" style="margin-bottom:12px;">
        <div class="card-title">① 选择病例与问题范围</div>
        <div class="rc-status-row">
          <span class="muted xs" style="font-weight:700;">纳入问题：</span>
          ${statusChecks}
          <span class="rc-status-sep" aria-hidden="true"></span>
          <label class="checkbox rc-status-check" title="勾选后，生成预览时自动跳过此前已导出的问题，防止部分已导出病例重复下发">
            <input type="checkbox" data-change="rc-unexported-only" ${state.rcUnexportedOnly ? "checked" : ""}>
            <span><b>仅纳入未导出问题</b> <span class="muted xs">跳过已导项防重打</span></span>
          </label>
        </div>
        <div class="rc-tab-row">
          <div class="rc-tabs" role="tablist" aria-label="按导出状态筛选病例">${exportTabs}</div>
          ${tabCounts.none > 0 ? `<span class="muted xs">另有 ${tabCounts.none} 例当前无可导出问题</span>` : ""}
          <span class="spacer"></span>
          <div class="rc-mark-actions">
            <button type="button" class="btn btn-xs" data-action="rc-mark-exported" title="将已选病例在当前问题范围内的记录标为已导出（适用于此前已打印或线下分发的病例）">标为已导出</button>
            <button type="button" class="btn btn-xs" data-action="rc-mark-unexported" title="清除已选病例的导出标记，使其回到「未导出」选项卡">移回未导出</button>
          </div>
        </div>
        <div class="row" style="margin:8px 0; gap:8px;">
          <input class="input inline-input" id="rcSearch" style="width:240px;" placeholder="搜索姓名 / 住院号 / 病例编号 / 床号" value="${esc(state.rcKeyword || "")}">
          <button class="btn btn-sm" data-action="rc-case-all" title="仅选择当前选项卡及搜索结果中有可导出问题的病例，替换之前的选择">${esc(rcSelectAllLabel())}</button>
          <button class="btn btn-sm" data-action="rc-case-all-library" title="忽略选项卡和搜索条件，选择全库有可导出问题的病例">全选全库可导出病例</button>
          <button class="btn btn-sm" data-action="rc-case-none">清空选择</button>
          <span class="muted xs" aria-live="polite">已选 <b id="rcSelectedCount"></b> 个病例<strong id="rcHiddenCount" class="rc-hidden-count"></strong></span>
          <span class="spacer"></span>
          <div class="view-toggle" role="group" aria-label="切换病例展示样式">
            <button type="button" aria-pressed="${rcCardMode ? "false" : "true"}" data-action="rc-case-view" data-view="list" title="列表视图">${icon("list", 16)}列表</button>
            <button type="button" aria-pressed="${rcCardMode ? "true" : "false"}" data-action="rc-case-view" data-view="card" title="卡片视图">${icon("grid", 16)}卡片</button>
          </div>
          <button class="btn btn-primary" id="rcPreviewBtn" data-action="rc-preview">生成按责任人分组预览</button>
        </div>
        <div class="rc-case-list ${rcCardMode ? "rc-case-grid" : ""}">
          ${caseRows}
        </div>
      </div>
      ${previewHtml}`;
    rcUpdateSelection(visibleCases);
    if (state.busyBatch) syncBatchControls();
    const listEl = mainEl.querySelector(".rc-case-list");
    if (listEl) listEl.scrollTop = prevListScroll;
    window.scrollTo(0, prevWindowScroll);
  }
  async function rcGeneratePreview() {
    if (!(state.rcCaseIds || []).length) { toast("请先选择至少一个病例", "err"); return; }
    const statuses = rcSelectedStatuses();
    if (!statuses.length) { toast("请至少勾选一种问题范围", "err"); return; }
    const caseIds = [...state.rcCaseIds];
    const hidden = rcHiddenSelectionCount(rcFilteredCases());
    if (hidden) {
      const ok = await confirmDialog("预览包含当前列表外的病例",
        `共选择 <b>${caseIds.length}</b> 个病例，其中 <b>${hidden}</b> 个不在当前选项卡或搜索结果中。若只需当前列表中的病例，请取消并点击“${esc(rcSelectAllLabel())}”。`,
        `预览全部 ${caseIds.length} 个病例`, true);
      if (!ok || state.view !== "rectification") return;
    }
    showBusy("正在识别签名并与护士名单比对，首次识别需 OCR 可能耗时较长，请稍候…");
    try {
      state.rcPreview = await apiJson("/api/rectification/preview", "POST", {
        case_ids: caseIds,
        statuses,
        unexported_only: !!state.rcUnexportedOnly,
      });
    } finally {
      hideBusy();
    }
    const sum = (state.rcPreview && state.rcPreview.summary) || {};
    const skipped = Number(sum.skipped_exported_findings) || 0;
    const skipNote = skipped ? `，已跳过 ${skipped} 条已导出` : "";
    toast(`已生成分组预览：${Number(sum.finding_count) || 0} 条问题，${Number(sum.group_count) || 0} 个分组${skipNote}`);
    renderRectification();
    const card = document.getElementById("rcResultCard");
    if (card) card.scrollIntoView({ block: "start", behavior: "smooth" });
  }
  function rcIsCombinedRosterName(rawName, nurses) {
    const raw = String(rawName || "").trim();
    const key = raw.replace(/\s+/g, "");
    if (!key) return false;
    const nurseNames = new Set((nurses || []).map((n) => String((n && n.name) || "").replace(/\s+/g, "")).filter(Boolean));
    if (nurseNames.has(key)) return false;
    const parts = raw.split(/[\s、,/／+＋&＆]+/).map((p) => p.replace(/\s+/g, "")).filter(Boolean);
    if (parts.length === 2 && parts[0] !== parts[1] && nurseNames.has(parts[0]) && nurseNames.has(parts[1])) return true;
    if (key.length >= 4 && key.length <= 8) {
      for (let cut = 2; cut <= key.length - 2; cut += 1) {
        const left = key.slice(0, cut);
        const right = key.slice(cut);
        if (left !== right && nurseNames.has(left) && nurseNames.has(right)) return true;
      }
    }
    return false;
  }
  function rcLearnableAliases(group, targetName) {
    if (!group || group.combined_signer) return [];
    const nurses = state.rcNurses || [];
    const allNurseNames = new Set(nurses.map((n) => String((n && n.name) || "").replace(/\s+/g, "")));
    const targetKey = String(targetName || "").replace(/\s+/g, "");
    return (group.ocr_names || []).filter((n) => {
      if (!n || n.length > 20 || n === RC_UNKNOWN_SIGNER || n === RC_PENDING_SIGNER) return false;
      const key = String(n).replace(/\s+/g, "");
      if (!key || key === targetKey || allNurseNames.has(key)) return false;
      if (rcIsCombinedRosterName(n, nurses)) return false;
      return true;
    });
  }
  function rcRememberOption(names, idx) {
    if (!names.length) return "";
    const previous = state.rcNurses.filter((n) => n.aliases?.some((a) => names.includes(a)));
    return `<label class="checkbox rc-remember"><input type="checkbox" id="remember-${idx}">
      <span>记住 OCR 写法“${esc(names.join("、"))}”，用于以后匹配${previous.length ? `（会替换原归属：${esc(previous.map((n) => n.name).join("、"))}）` : ""}。不勾选仅指定本组。</span></label>`;
  }
  async function rcAssignGroupToNurse(idx, nurseId, remember = false) {
    const preview = state.rcPreview;
    const group = preview && Array.isArray(preview.groups) ? preview.groups[idx] : null;
    const nurse = (state.rcNurses || []).find((n) => Number(n.id) === Number(nurseId));
    if (!group || !nurse) { toast("护士或分组不存在，请重新生成预览", "err"); return; }
    const findingIds = (group.findings || []).map((f) => Number(f.id)).filter((id) => id > 0);
    if (!findingIds.length) { toast("该分组没有可指定的问题", "err"); return; }
    const isCombined = Boolean(group.combined_signer) || (group.ocr_names || []).some((n) => rcIsCombinedRosterName(n, state.rcNurses));
    const rawNames = remember && !isCombined ? rcLearnableAliases(group, nurse.name) : [];
    try {
      const res = await apiJson("/api/rectification/assign", "POST", {
        finding_ids: findingIds,
        nurse_id: nurse.id,
        add_aliases: rawNames,
      });
      if (res.nurses) state.rcNurses = res.nurses;
    } catch (err) {
      toast(err.message, "err");
      renderRectification();
      return;
    }
    if (state.rcPreview !== preview) return;
    for (const f of group.findings || []) {
      f.signer = nurse.name;
      f.signer_source = "manual";
      f.signer_score = 0;
      f.assigned_nurse_id = nurse.id;
    }
    group.signer = nurse.name;
    group.unknown = false;
    group.roster_id = nurse.id;
    group.roster_status = "matched";
    // 指定过的签名不再作为可学习来源，避免分组合并后把另一批签名也记给新责任人。
    group.ocr_names = [];
    group.match_types = ["manual"];
    group.sources = ["manual"];
    group.confidence = 0;
    group.candidates = [];
    const saved = state.rcNurses.find((n) => n.id === nurse.id)?.aliases || [];
    const remembered = rawNames.filter((name) => saved.includes(name));
    const learningNote = remembered.length ? `，已记住 OCR 写法“${remembered.join("、")}”`
      : isCombined ? "，双人签名不记为单人别名" : "，未新增别名";
    group.match_note = `已保存本组责任人“${nurse.name}”${learningNote}`;
    rcNormalizePreview();
    toast(group.match_note);
    renderRectification();
  }
  async function rcAssignFindingToNurse(idx, findingId, nurseId) {
    const preview = state.rcPreview;
    const group = preview && Array.isArray(preview.groups) ? preview.groups[idx] : null;
    const findings = group && Array.isArray(group.findings) ? group.findings : [];
    const pos = findings.findIndex((f) => Number(f.id) === Number(findingId));
    if (!group || pos < 0) { toast("问题不存在，请重新生成预览", "err"); return; }
    if (nurseId === "__clear__") {
      try {
        await apiJson("/api/rectification/assign", "POST", { finding_ids: [Number(findingId)], nurse_id: null });
      } catch (err) {
        toast(err.message, "err");
        renderRectification();
        return;
      }
      // 责任人已更改。若随后取消含隐藏病例的预览，不能继续导出旧分组。
      if (state.rcPreview !== preview || state.view !== "rectification") return;
      state.rcPreview = null;
      renderRectification();
      toast("已恢复自动识别，请核对新预览");
      try { await rcGeneratePreview(); } catch (err) { toast(err.message, "err"); }
      return;
    }
    const nurse = (state.rcNurses || []).find((n) => Number(n.id) === Number(nurseId));
    if (!nurse) { toast("护士不存在，请重新生成预览", "err"); return; }
    try {
      const res = await apiJson("/api/rectification/assign", "POST", {
        finding_ids: [Number(findingId)],
        nurse_id: nurse.id,
      });
      if (res.nurses) state.rcNurses = res.nurses;
    } catch (err) {
      toast(err.message, "err");
      renderRectification();
      return;
    }
    if (state.rcPreview !== preview) return;
    const [finding] = findings.splice(pos, 1);
    finding.signer = nurse.name;
    finding.signer_source = "manual";
    finding.signer_score = 0;
    finding.assigned_nurse_id = nurse.id;
    preview.groups.push({
      signer: nurse.name,
      unknown: false,
      roster_status: "matched",
      roster_id: nurse.id,
      match_types: ["manual"],
      ocr_names: [],
      candidates: [],
      match_note: `已将本条问题指定责任人为“${nurse.name}”（已保存）`,
      findings: [finding],
      sources: ["manual"],
    });
    rcNormalizePreview();
    toast(`已把本条问题指定给“${nurse.name}”（已保存）`);
    renderRectification();
  }
  function rcOpenNewNurseModal(idx) {
    const preview = state.rcPreview;
    const group = preview && Array.isArray(preview.groups) ? preview.groups[idx] : null;
    if (!group) { toast("分组不存在，请重新生成预览", "err"); return; }
    const suggested = group.signer && group.signer !== RC_UNKNOWN_SIGNER && group.signer !== RC_PENDING_SIGNER ? group.signer : "";
    const ocrNames = rcLearnableAliases(group, "");
    openModal({
      title: "新建护士并对应本组",
      body: `<div class="modal-note">将把该护士加入“护士名单”，并把本组 ${Number(group.finding_count) || (group.findings || []).length} 条问题对应到该护士。</div>
        ${rcRememberOption(ocrNames, "new")}
        <div class="field"><label>护士姓名</label><input class="input" id="rcNewNurseName" value="${esc(suggested)}" placeholder="请输入正确姓名，如：宋铜铜" maxlength="20"></div>`,
      footer: `<button class="btn" data-action="close-modal">取消</button><button class="btn btn-primary" id="rcNewNurseSubmit">确定新建</button>`,
      onMount: (mask) => {
        const input = mask.querySelector("#rcNewNurseName");
        if (input) { input.focus(); input.select(); }
        mask.querySelector("#rcNewNurseSubmit").addEventListener("click", async () => {
          const name = String((input && input.value) || "").trim();
          if (!name) { toast("请输入护士姓名", "err"); return; }
          const remember = !!mask.querySelector("#remember-new")?.checked;
          try {
            const res = await saveEditor(mask, () => apiJson("/api/nurses", "POST", { name }));
            state.rcNurses = res.nurses || [];
            if (state.rcPreview !== preview || preview.groups[idx] !== group) return;
            toast(`已新建护士“${res.nurse.name}”`);
            await rcAssignGroupToNurse(idx, res.nurse.id, remember);
          } catch (err) { toast(err.message, "err"); }
        });
      },
    });
  }
  function rcOnNursesAdded(created) {
    const preview = state.rcPreview;
    if (!preview || !Array.isArray(preview.groups) || !created || !created.length) return;
    const byName = new Map(created.map((n) => [String(n.name || "").replace(/\s+/g, ""), n]));
    preview.groups.forEach((g) => {
      if (g.roster_status === "matched" || rcIsPendingGroup(g)) return;
      const key = String(g.signer || "").replace(/\s+/g, "");
      const nurse = byName.get(key);
      if (!nurse) return;
      const findings = Array.isArray(g.findings) ? g.findings : [];
      if (!findings.length || !findings.every((f) => String(f.ocr_signer || "").replace(/\s+/g, "") === key)) return;
      g.signer = nurse.name;
      g.unknown = false;
      g.roster_id = nurse.id;
      g.roster_status = "matched";
      g.match_types = Array.from(new Set([...(g.match_types || []), "exact"]));
      g.candidates = [];
      g.match_note = "";
    });
    // 即使新增姓名与识别结果不同，逐条指定下拉框也要立即列出新护士。
    rcNormalizePreview();
    renderRectification();
  }
  function rcOnNurseRemoved(nurseId) {
    const preview = state.rcPreview;
    if (!preview || !Array.isArray(preview.groups)) return;
    preview.groups.forEach((g) => {
      g.candidates = (g.candidates || []).filter((n) => Number(n.id) !== Number(nurseId));
      if (Number(g.roster_id) === Number(nurseId)) {
        g.roster_id = null;
        g.roster_status = "unmatched";
        g.match_types = [];
        g.candidates = [];
        g.match_note = "对应护士已从名单中移除，请重新指定或新建护士";
        for (const f of g.findings || []) {
          if (Number(f.assigned_nurse_id) === Number(nurseId)) {
            f.assigned_nurse_id = null;
            if (f.signer_source === "manual") f.signer_source = "unknown";
          }
        }
      }
    });
    rcNormalizePreview();
    renderRectification();
  }
  async function rcRenameNurse(nurseId, rawName) {
    const name = String(rawName || "").trim();
    const nurse = (state.rcNurses || []).find((n) => Number(n.id) === Number(nurseId));
    if (!nurse || !name || name === nurse.name) return;
    try {
      const res = await apiJson(`/api/nurses/${nurseId}`, "PATCH", { name });
      state.rcNurses = res.nurses || [];
      const renamed = res.nurse || { ...nurse, name };
      const preview = state.rcPreview;
      if (preview && Array.isArray(preview.groups)) {
        preview.groups.forEach((g) => {
          for (const n of g.candidates || []) if (Number(n.id) === Number(nurseId)) n.name = renamed.name;
          if (Number(g.roster_id) === Number(nurseId)) {
            g.signer = renamed.name;
            g.unknown = false;
            for (const f of g.findings || []) f.signer = renamed.name;
          }
        });
        rcNormalizePreview();
        renderRectification();
      }
      toast(`已将护士姓名改为“${renamed.name}”`);
    } catch (err) {
      toast(err.message, "err");
    }
  }
  function rosterAliasHTML(nurse, alias) {
    const source = nurse.alias_sources?.[alias];
    const ids = source?.finding_ids || [];
    const origin = source ? `${source.source} · ${fmtTime(source.at)}${ids.length ? ` · 问题 #${ids.join("、#")}` : ""}` : "历史别名，来源未记录";
    return `<span class="rc-alias"><b>${esc(alias)}</b> ${esc(origin)}
      <button class="linklike" data-action="rc-alias-delete" data-id="${nurse.id}" data-alias="${esc(alias)}" aria-label="删除别名 ${esc(alias)}">删除别名</button></span>`;
  }
  function rosterRowsHtml() {
    const nurses = state.rcNurses || [];
    return nurses.length
      ? nurses.map((n) => `<div class="rc-roster-row" data-nurse-id="${n.id}">
          <input class="input rc-roster-input" data-change="rc-nurse-rename" data-id="${n.id}" value="${esc(n.name)}" maxlength="20" aria-label="护士姓名">
          <span class="muted xs rc-roster-aliases">${(n.aliases || []).length ? n.aliases.map((a) => rosterAliasHTML(n, a)).join("") : "暂无 OCR 别名"}</span>
          <button class="btn btn-xs btn-danger" data-action="rc-nurse-delete" data-id="${n.id}" data-name="${esc(n.name)}">移除</button>
        </div>`).join("")
      : `<div class="empty-hint">名单为空。请添加护士姓名（可一次粘贴多个，用空格、逗号或换行分隔）。</div>`;
  }
  function openRosterModal() {
    openModal({
      title: "护士名单",
      wide: true,
      body: `<div class="modal-note">OCR 识别签名后会按名单自动匹配：姓名一致或记录过的 OCR 写法直接匹配；仅一字之差的唯一相近姓名会标为“模糊匹配”；多个相近或找不到时在分组中由你确认对应护士或新建护士。修改姓名后旧姓名会自动保留为别名。</div>
        <div class="row" style="margin-bottom:10px; align-items:flex-start;">
          <textarea class="textarea" id="rosterNewNames" rows="2" style="flex:1; min-width:220px;" placeholder="添加护士：输入姓名，可一次输入多个（空格、逗号或换行分隔）"></textarea>
          <button class="btn btn-primary" id="rosterAddBtn">添加到名单</button>
        </div>
        <div class="rc-roster-list">${rosterRowsHtml()}</div>`,
      footer: `<button class="btn btn-primary" data-action="close-modal">完成</button>`,
      onMount: (mask) => {
        const addBtn = mask.querySelector("#rosterAddBtn");
        const input = mask.querySelector("#rosterNewNames");
        // 名单变更时只更新已保存的行，保留上方尚未提交的姓名。
        const list = mask.querySelector(".rc-roster-list");
        const addAction = async () => {
          const raw = String((input && input.value) || "").trim();
          if (!raw) { toast("请输入护士姓名", "err"); return; }
          try {
            const res = await apiJson("/api/nurses", "POST", { names: raw });
            state.rcNurses = res.nurses || [];
            const created = res.created || [];
            const skipped = res.skipped || [];
            rcOnNursesAdded(created);
            const msg = [];
            if (created.length) msg.push(`已添加 ${created.length} 位护士`);
            if (skipped.length) msg.push(`已存在或重复已跳过：${skipped.join("、")}`);
            toast(msg.join("；") || "没有新增护士");
            if (input.value.trim() === raw) input.value = "";
            list.innerHTML = rosterRowsHtml();
          } catch (err) { toast(err.message, "err"); }
        };
        if (addBtn) addBtn.addEventListener("click", addAction);
        if (input) input.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); addAction(); } });
        list.addEventListener("change", async (e) => {
          const el = e.target;
          if (el.dataset.change !== "rc-nurse-rename") return;
          await rcRenameNurse(parseInt(el.dataset.id, 10), el.value);
          list.innerHTML = rosterRowsHtml();
        });
        list.addEventListener("click", async (e) => {
          const aliasBtn = e.target.closest('[data-action="rc-alias-delete"]');
          if (aliasBtn) {
            const { id, alias } = aliasBtn.dataset;
            const ok = await confirmDialog("删除 OCR 别名？", `删除“${esc(alias)}”后不再按此别名匹配。已手动指定的责任人不变；当前预览需重新生成。`, "删除别名", true);
            if (!ok) return;
            try {
              const res = await apiJson(`/api/nurses/${id}`, "PATCH", { remove_aliases: [alias] });
              state.rcNurses = res.nurses;
              state.rcPreview = null;
              if (state.view === "rectification") renderRectification();
              list.innerHTML = rosterRowsHtml();
              list.querySelector(`[data-nurse-id="${id}"] input`)?.focus();
              toast("已删除别名，请重新生成预览核对责任人");
            } catch (err) { toast(err.message, "err"); }
            return;
          }
          const el = e.target.closest('[data-action="rc-nurse-delete"]');
          if (!el) return;
          const nid = parseInt(el.dataset.id, 10);
          const name = el.dataset.name || "";
          const ok = await confirmDialog("移除护士", `确定把“${esc(name)}”从护士名单中移除吗？本页已分组的问题会变为“名单中未找到”，可重新指定；已导出的 PDF 不受影响。`, "移除", true);
          if (!ok) return;
          try {
            const res = await api(`/api/nurses/${nid}`, { method: "DELETE" });
            state.rcNurses = res.nurses || [];
            rcOnNurseRemoved(nid);
            toast(`已移除护士“${name}”`);
            list.innerHTML = rosterRowsHtml();
          } catch (err) { toast(err.message, "err"); }
        });
      },
    });
  }
  function rcExportGroups(onlyIdx) {
    const preview = state.rcPreview;
    if (!preview || !Array.isArray(preview.groups) || !preview.groups.length) throw new Error("请先生成整改预览");
    const blocked = preview.groups.filter((g) => !rcCanExport(g));
    const groups = preview.groups.map((g) => ({
      name: g.signer, roster_id: g.roster_id,
      finding_ids: g.findings.map((f) => f.id),
      stamps: Object.fromEntries(g.findings.map((f) => [f.id, f.stamp])),
    }));
    if (onlyIdx !== undefined && onlyIdx !== null) {
      const src = preview.groups[onlyIdx];
      if (!src) throw new Error("责任人分组不存在，请重新生成预览");
      if (blocked.includes(src)) throw new Error("该分组尚未确认责任人，请先指定责任人后再导出");
      return [groups[onlyIdx]];
    }
    if (blocked.length) throw new Error(`还有 ${blocked.length} 个分组未对应到有效名单护士，请先确认后再导出`);
    return groups;
  }
  async function rcMarkSelectedExport(exported) {
    if (state.rcMarkingExport) return;
    const statuses = rcSelectedStatuses();
    if (!statuses.length) { toast("请至少勾选一种问题范围", "err"); return; }
    const selectedSet = new Set((state.rcCaseIds || []).map((x) => Number(x)));
    const targetIds = (state.rcCases || [])
      .filter((c) => {
        if (!selectedSet.has(Number(c.id))) return false;
        const info = rcCaseExportState(c, statuses);
        return exported ? info.unexported > 0 : (info.exported > 0 || info.state === "exported");
      })
      .map((c) => Number(c.id));
    if (!targetIds.length) {
      toast(exported ? "已选病例均已导出，无需重复标记" : "已选病例中没有可重置的导出标记", "err");
      return;
    }
    const visible = new Set(rcFilteredCases().map((c) => Number(c.id)));
    const hiddenTargets = targetIds.filter((id) => !visible.has(id)).length;
    if (hiddenTargets) {
      const label = exported ? "标为已导出" : "移回未导出";
      const ok = await confirmDialog(`将 ${targetIds.length} 个病例${label}？`,
        `共涉及 <b>${targetIds.length}</b> 个已选病例，其中 <b>${hiddenTargets}</b> 个不在当前选项卡或搜索结果中。确定继续吗？`,
        `确认${label}`, true);
      if (!ok || state.view !== "rectification") return;
    }
    state.rcMarkingExport = true;
    rcUpdateSelection(rcFilteredCases());
    try {
      const res = await apiJson("/api/rectification/export-status", "POST", {
        case_ids: targetIds,
        exported: Boolean(exported),
        statuses,
      });
      state.rcCases = Array.isArray(res.cases) ? res.cases : ((await api("/api/cases")).cases || []);
      const moved = new Set(targetIds);
      const valid = new Set(state.rcCases.filter((c) => rcCaseCount(c, statuses) > 0).map((c) => Number(c.id)));
      state.rcCaseIds = (state.rcCaseIds || []).map((x) => Number(x)).filter((id) => valid.has(id) && !moved.has(id));
      state.rcPreview = null;
      toast(exported ? `已将 ${targetIds.length} 个病例标为已导出` : `已将 ${targetIds.length} 个病例移回未导出`);
    } finally {
      state.rcMarkingExport = false;
      if (state.view === "rectification") renderRectification();
    }
  }
  async function rcExport(mode, onlyIdx) {
    const preview = state.rcPreview;
    const groups = rcExportGroups(onlyIdx);
    const exportedFindingIds = new Set(groups.flatMap((g) => (g.finding_ids || []).map((id) => Number(id))));
    const beforeStatuses = rcSelectedStatuses();
    const beforeState = new Map((state.rcCases || []).map((c) => [Number(c.id), rcCaseExportState(c, beforeStatuses).state]));
    showBusy(mode === "zip" ? "正在生成各责任人整改通知单 PDF 并打包…" : "正在生成整改通知单 PDF…");
    let name = "";
    try {
      name = await downloadBinary("/api/rectification/pdf", { mode, groups, statuses: preview.statuses }, mode === "zip" ? "整改通知单.zip" : "整改通知单.pdf");
    } catch (err) {
      if (err.status === 400 && state.view === "rectification") {
        await loadRectification();
        renderRectification();
      }
      throw err;
    } finally {
      hideBusy();
    }
    let newlyExportedCases = 0;
    const caseTimeById = new Map();
    if (state.view === "rectification") {
      try {
        const casesRes = await api("/api/cases");
        state.rcCases = casesRes.cases || [];
        const statuses = rcSelectedStatuses();
        const valid = new Set(state.rcCases.filter((c) => rcCaseCount(c, statuses) > 0).map((c) => Number(c.id)));
        const becameFullyExported = new Set();
        for (const c of state.rcCases) {
          const cid = Number(c.id);
          if (c.rectification_exported_at) caseTimeById.set(cid, String(c.rectification_exported_at));
          const after = rcCaseExportState(c, statuses).state;
          if (after === "exported" && beforeState.get(cid) !== "exported") {
            becameFullyExported.add(cid);
            newlyExportedCases += 1;
          }
        }
        // 刚全部导出完成的病例自动移出勾选，方便下次直接在「未导出」中继续全选导出。
        state.rcCaseIds = (state.rcCaseIds || []).map((x) => Number(x)).filter((id) => valid.has(id) && !becameFullyExported.has(id));
      } catch (e) { /* 刷新病例列表失败不影响导出成功提示 */ }
    }
    if (state.rcPreview === preview) {
      const fallbackNow = localNowIso();
      (preview.groups || []).forEach((g, idx) => {
        if (onlyIdx === undefined || onlyIdx === null || idx === onlyIdx) {
          (g.findings || []).forEach((f) => {
            if (exportedFindingIds.has(Number(f.id))) {
              f.exported_in_session = true;
              f.rectification_exported_at = caseTimeById.get(Number(f.case_id)) || fallbackNow;
            }
          });
        }
      });
    }
    if (state.view === "rectification") renderRectification();
    toast(newlyExportedCases ? `已导出：${name}（已归类 ${newlyExportedCases} 个病例为已导出）` : `已导出：${name}`);
  }

  // ------------------------------------------------------------------ 事件
  mainEl.addEventListener("submit", (e) => {
    if (e.target.id !== "caseSearchForm") return;
    e.preventDefault();
    searchCases(state.caseFilter, document.getElementById("caseSearch").value, "#caseSearch");
  });
  mainEl.addEventListener("click", async (e) => {
    const el = e.target.closest("[data-action]");
    if (!el || !mainEl.contains(el)) return;
    const action = el.dataset.action;
    const id = parseInt(el.dataset.id, 10);
    try {
      if (action === "retry-route") await handleRoute();
      else if (action === "new-case") openNewCaseModal();
      else if (action === "case-view") setCaseView(el.dataset.view);
      else if (action === "case-page") changeCasePage(parseInt(el.dataset.page, 10));
      else if (action === "refresh-cases") {
        await handleRoute();
        if (state.view === "cases" && document.getElementById("caseListCard")) toast("工作台已刷新");
      }
      else if (action === "workbench-metric") {
        const filter = el.dataset.filter;
        if (filter === "feedback") {
          state.feedbackFilter = "pending";
          navigate("#/feedback");
        } else {
          searchCases(filter, "", `[data-action="workbench-metric"][data-filter="${filter}"]`);
          const list = document.getElementById("caseListCard");
          if (list.getBoundingClientRect().top > window.innerHeight - 180) list.scrollIntoView({ block: "start" });
        }
      }
      else if (action === "case-search-reset") searchCases("all", "", "#caseSearch");
      else if (action === "open-case") { state.selectedDocId = null; state.pageIndex = 1; state.highlightFindingId = null; navigate(`#/case/${id}`); }
      else if (action === "delete-case") {
        const ok = await confirmDialog("删除病例", "将删除该病例的全部文书、问题、审核记录以及原始 PDF 文件和页面缓存，删除后无法恢复；历史反馈记录与反馈归档会保留。确定删除吗？", "删除", true);
        if (ok) { await api(`/api/cases/${id}`, { method: "DELETE" }); toast("病例已删除"); await handleRoute(); }
      } else if (action === "back-cases") navigate("#/cases");
      else if (action === "edit-case-info") openCaseInfoModal();
      else if (action === "go-skills") navigate("#/skills");
      else if (action === "go-kb") navigate("#/kb");
      else if (action === "go-llm") navigate("#/llm");
      else if (action === "rc-export-tab") setRcExportTab(el.dataset.tab);
      else if (action === "rc-mark-exported") await rcMarkSelectedExport(true);
      else if (action === "rc-mark-unexported") await rcMarkSelectedExport(false);
      else if (action === "rc-case-view") setRcCaseView(el.dataset.view);
      else if (action === "rc-case-all" || action === "rc-case-all-library") {
        const statuses = rcSelectedStatuses();
        const scope = action === "rc-case-all" ? rcFilteredCases() : state.rcCases;
        state.rcCaseIds = scope.filter((c) => rcCaseCount(c, statuses) > 0).map((c) => Number(c.id));
        state.rcPreview = null;
        renderRectification();
      } else if (action === "rc-case-none") {
        state.rcCaseIds = [];
        state.rcPreview = null;
        renderRectification();
      } else if (action === "rc-preview") await rcGeneratePreview();
      else if (action === "rc-open-roster") openRosterModal();
      else if (action === "rc-assign-nurse") await rcAssignGroupToNurse(Number(el.dataset.idx), Number(el.dataset.nurseId), !!document.getElementById(`remember-${el.dataset.idx}`)?.checked);
      else if (action === "rc-new-nurse") rcOpenNewNurseModal(parseInt(el.dataset.idx, 10));
      else if (action === "rc-export-all") await rcExport("zip");
      else if (action === "rc-export-combined") await rcExport("combined");
      else if (action === "rc-export-one") await rcExport("pdf", parseInt(el.dataset.idx, 10));
      else if (action === "audit-case") await runCaseAudit();
      else if (action === "audit-doc") { e.stopPropagation(); await runCaseAudit(id); }
      else if (action === "upload-pdf") { const input = document.getElementById("pdfUpload"); if (input) input.click(); }
      else if (action === "select-doc") await selectDocument(id, 1);
      else if (action === "edit-doc-type") { e.stopPropagation(); openDocTypeModal(id); }
      else if (action === "move-doc") { e.stopPropagation(); await openMoveDocModal(id); }
      else if (action === "supersede-doc") { e.stopPropagation(); openSupersedeModal(id, parseInt(el.dataset.old, 10) || null); }
      else if (action === "adopt-prior") { e.stopPropagation(); await adoptPrior([id]); }
      else if (action === "adopt-prior-all") { e.preventDefault(); await adoptAllPrior(); }
      else if (action === "switch-evidence-doc") {
        const docId = parseInt(el.dataset.docId, 10);
        const pg = Number(el.dataset.page);
        if (validEvidencePage({ document_id: docId, page: pg })) {
          const viewChanged = Number(docId) !== Number(state.selectedDocId) || pg !== Number(state.pageIndex);
          if (viewChanged) {
            const loaded = await loadPageDetail(docId, pg);
            if (!loaded) return;
          } else {
            ++pageLoadSeq;
          }
          updatePreviewPanel(!viewChanged);
        } else {
          toast("该证据文书已不存在或已删除", "err");
        }
      }
      else if (action === "delete-doc") {
        const older = el.dataset.old === "1";
        const handledCount = older ? 0 : docFindings(id).filter((f) => f.status !== "pending").length;
        const ok = await confirmDialog("删除文书", older ? "确定删除这份历史旧版的原件吗？当前版本和问题不受影响。"
          : `确定删除这份文书及其页面文本吗？该文书对应的审核问题也会一并清除${handledCount ? `，其中 <b>${handledCount} 条</b>是已确认或已忽略的人工结论` : ""}。<br>如果是 HIS 更正后重新导出，请改用新文书上的“替换旧版”，可保留已处理的结论。`, "删除", true);
        if (ok) {
          const targetCaseId = state.caseId;
          const targetRouteSeq = routeSeq;
          const wasSelected = Number(state.selectedDocId) === Number(id);
          await api(`/api/documents/${id}`, { method: "DELETE" });
          toast("文书已删除");
          if (wasSelected && state.view === "case" && Number(state.caseId) === Number(targetCaseId)) {
            state.selectedDocId = null;
            state.highlightFindingId = null;
          }
          const loaded = await loadCaseData(targetCaseId, { routeSeq: targetRouteSeq });
          if (loaded) renderCasePage();
        }
      } else if (action === "page-prev") await gotoPage(state.pageIndex - 1);
      else if (action === "page-next") await gotoPage(state.pageIndex + 1);
      else if (action === "retry-page-image") updatePreviewPanel(true, Date.now());
      else if (action === "zoom-in") changeZoom("in");
      else if (action === "zoom-out") changeZoom("out");
      else if (action === "zoom-reset") changeZoom("reset");
      else if (action === "toggle-focus") toggleFocusDoc();
      else if (action === "toggle-fullscreen") toggleFullscreen();
      else if (action === "locate-finding") await locateFinding(id);
      else if (action === "view-audit-rule") await viewAuditRule(el);
      else if (action === "next-pending") await nextPendingFinding();
      else if (action === "feedback-missed") {
        const doc = state.caseData.documents.find((d) => d.id === state.selectedDocId);
        openFeedbackModal({ caseId: state.caseId, docType: doc?.doc_type, feedbackType: "漏检" });
      }
      else if (action === "finding-filter") { state.findingFilter = el.dataset.filter || "all"; updateFindingsList(true); }
      else if (action === "doc-filter-all") { state.docFindingFilter = "all"; updateFindingsList(true); }
      else if (action === "finding-status") { e.stopPropagation(); await setFindingStatus(id, el.dataset.status); }
      else if (action === "feedback-finding") {
        e.stopPropagation();
        const f = ((state.caseData && state.caseData.findings) || []).find((x) => x.id === id);
        if (f) {
          const doc = ((state.caseData.documents) || []).find((d) => d.id === f.document_id);
          openFeedbackModal({ caseId: state.caseId, findingId: f.id, finding: f, docType: doc ? doc.doc_type : "", feedbackType: "误报" });
        }
      } else if (action === "new-feedback") { state.cases = (await api("/api/cases")).cases || []; openNewFeedbackModal(); }
      else if (action === "feedback-filter") { state.feedbackFilter = el.dataset.filter || ""; await loadFeedback(); renderFeedback(); }
      else if (action === "process-feedback") await openFeedbackProcessor(id, false);
      else if (action === "feedback-manual-draft") await openFeedbackProcessor(id, true);
      else if (action === "dismiss-feedback") {
        if (feedbackDrafts.has(id) && !await confirmDialog("忽略反馈并丢弃草稿？", "该反馈的暂存草稿将被清除。", "忽略并丢弃", true)) return;
        await apiJson(`/api/feedback/${id}`, "PATCH", { status: "dismissed" });
        feedbackDrafts.delete(id);
        await refreshAfterFeedbackChange();
      }
      else if (action === "reopen-feedback") { await apiJson(`/api/feedback/${id}`, "PATCH", { status: "pending" }); toast("反馈已重新打开为待处理"); await refreshAfterFeedbackChange(); }
      else if (action === "new-skill") await openSkillEditor(null);
      else if (action === "edit-skill") await openSkillEditor(el.dataset.id, false);
      else if (action === "toggle-skill") {
        const nextEnabled = el.dataset.enabled !== "1";
        await apiJson(`/api/skills/${encodeURIComponent(el.dataset.id)}`, "PUT", { enabled: nextEnabled });
        toast(nextEnabled ? "技能已启用" : "技能已停用");
        await Promise.all([loadSkills(), loadOverview()]);
        if (state.view === "skills") renderSkills();
      }
      else if (action === "skill-history") await openSkillEditor(el.dataset.id, true);
      else if (action === "new-kb") await openKbEditor(null);
      else if (action === "edit-kb") await openKbEditor(el.dataset.id, false);
      else if (action === "toggle-kb") {
        const nextEnabled = el.dataset.enabled !== "1";
        await apiJson(`/api/kb/${encodeURIComponent(el.dataset.id)}`, "PUT", { enabled: nextEnabled });
        toast(nextEnabled ? "知识条目已启用" : "知识条目已停用");
        const keepPage = state.kbPage;
        await Promise.all([loadKb(), loadOverview()]);
        state.kbPage = keepPage;
        if (state.view === "kb") renderKb();
      }
      else if (action === "kb-page") {
        const p = parseInt(el.dataset.page, 10);
        if (p && p >= 1) { state.kbPage = p; renderKb(); }
      }
      else if (action === "kb-history") await openKbEditor(el.dataset.id, true);
      else if (action === "kb-search") {
        state.kbKeyword = (document.getElementById("kbKeyword").value || "").trim();
        state.kbDocType = document.getElementById("kbDocType").value || "";
        state.kbEnabled = (document.getElementById("kbEnabledFilter") || {}).value || "";
        await loadKb(); renderKb();
      } else if (action === "kb-reset") {
        state.kbKeyword = ""; state.kbDocType = ""; state.kbEnabled = "";
        await loadKb(); renderKb();
      } else if (action === "save-llm-settings") await saveLlmSettings();
      else if (action === "provider-add") addProviderRow();
      else if (action === "provider-remove") {
        const row = el.closest("[data-provider-row]");
        if (row) {
          row.remove();
          state.llmProvidersDirty = true;
          const list = document.getElementById("providerConfigList");
          if (list && !list.querySelector("[data-provider-row]")) {
            list.innerHTML = '<div class="empty-hint">还没有模型配置，请点击下方“新增自定义模型”。</div>';
          }
        }
      }
      else if (action === "provider-clear-key") {
        const row = el.closest("[data-provider-row]");
        if (row && row.dataset.key) await clearProviderKey(row.dataset.key);
      }
      else if (action === "save-llm-providers") await saveLlmProviders();
      else if (action === "reset-llm-providers") await resetLlmProviders();
      else if (action === "test-llm") await testLlm();
      else if (action === "llm-reload") { await loadOverview(); await loadLlmPage(); renderLlmPage(); }
      else if (action === "llm-call-detail") await showLlmCallDetail(id);
    } catch (err) {
      toast(err.message, "err");
    }
  });

  mainEl.addEventListener("input", (e) => {
    const el = e.target;
    if (el && el.id === "rcSearch") {
      state.rcKeyword = String(el.value || "").trim();
      refreshRcCaseList({ resetScroll: true });
    }
  });

  // 知识库搜索框按回车等同点击“搜索”
  mainEl.addEventListener("keydown", (e) => {
    const el = e.target;
    if (e.key === "Enter" && el && el.id === "kbKeyword" && !e.isComposing) {
      e.preventDefault();
      mainEl.querySelector('[data-action="kb-search"]')?.click();
    }
  });

  mainEl.addEventListener("change", async (e) => {
    const el = e.target;
    if (el.id === "caseFilter") {
      searchCases(el.value, document.getElementById("caseSearch").value, "#caseFilter");
      return;
    }
    if (el.id === "homePdfUpload") {
      if (el.files && el.files.length) await importPdfsAndAudit(el.files);
      el.value = "";
      return;
    }
    if (el.id === "pdfUpload") {
      if (el.files && el.files.length) await uploadPdfs(el.files);
      el.value = "";
      return;
    }
    if (el.dataset.change === "doc-select") {
      const docId = parseInt(el.value, 10);
      if (docId) await selectDocument(docId, 1);
    } else if (el.dataset.change === "page-select") {
      await gotoPage(parseInt(el.value, 10) || 1);
    } else if (el.dataset.change === "finding-doc-filter") {
      const raw = el.value;
      state.docFindingFilter = raw === "all" || raw === "cross" ? raw : (parseInt(raw, 10) || "all");
      updateFindingsList(true);
    } else if (el.dataset.change === "skills-doc-type") {
      state.skillsDocType = el.value || "";
      await loadSkills();
      renderSkills();
    } else if (el.dataset.change === "skills-enabled") {
      state.skillsEnabled = el.value || "";
      await loadSkills();
      renderSkills();
    } else if (el.dataset.change === "kb-doc-type") {
      state.kbDocType = el.value || "";
      state.kbKeyword = (document.getElementById("kbKeyword") || {}).value?.trim() || "";
      state.kbEnabled = (document.getElementById("kbEnabledFilter") || {}).value || "";
      await loadKb();
      renderKb();
    } else if (el.dataset.change === "kb-enabled") {
      state.kbEnabled = el.value || "";
      state.kbKeyword = (document.getElementById("kbKeyword") || {}).value?.trim() || "";
      state.kbDocType = (document.getElementById("kbDocType") || {}).value || "";
      await loadKb();
      renderKb();
    } else if (el.dataset.change === "rc-case") {
      const cid = parseInt(el.dataset.id, 10);
      if (cid) {
        const set = new Set((state.rcCaseIds || []).map((x) => Number(x)));
        if (el.checked) set.add(cid); else set.delete(cid);
        state.rcCaseIds = Array.from(set);
        // 只更新局部状态，不重绘整个病例列表，避免滚动条跳回顶部
        const row = el.closest(".rc-case-row, .rc-case-card");
        if (row) row.classList.toggle("active", !!el.checked);
        rcUpdateSelection(rcFilteredCases());
        if (state.rcPreview) {
          state.rcPreview = null;
          const card = document.getElementById("rcResultCard");
          if (card) card.remove();
        }
      }
    } else if (el.dataset.change === "rc-status") {
      const st = el.dataset.status;
      if (st && st in state.rcStatuses) {
        state.rcStatuses[st] = !!el.checked;
        const valid = new Set(state.rcCases.filter((c) => rcCaseCount(c, rcSelectedStatuses()) > 0).map((c) => Number(c.id)));
        state.rcCaseIds = state.rcCaseIds.filter((id) => valid.has(Number(id)));
        state.rcPreview = null;
        renderRectification();
      }
    } else if (el.dataset.change === "rc-unexported-only") {
      state.rcUnexportedOnly = !!el.checked;
      state.rcPreview = null;
      renderRectification();
    } else if (el.dataset.change === "rc-assign-select") {
      const nid = parseInt(el.value, 10);
      if (nid) await rcAssignGroupToNurse(Number(el.dataset.idx), nid, !!document.getElementById(`remember-${el.dataset.idx}`)?.checked);
    } else if (el.dataset.change === "rc-assign-finding") {
      if (el.value === "__clear__") {
        await rcAssignFindingToNurse(parseInt(el.dataset.idx, 10), parseInt(el.dataset.fid, 10), "__clear__");
      } else {
        const nid = parseInt(el.value, 10);
        if (nid) await rcAssignFindingToNurse(parseInt(el.dataset.idx, 10), parseInt(el.dataset.fid, 10), nid);
      }
    }
  });

  modalRoot.addEventListener("click", (e) => {
    if (e.target.closest('[data-action="close-confirm"]')) {
      closeConfirmModal();
      return;
    }
    const btn = e.target.closest('[data-action="close-modal"]');
    if (btn) requestCloseModal();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Tab" && modalRoot.lastElementChild && (state.busyBatch || busyEl.classList.contains("hidden"))) {
      const controls = dialogControls(modalRoot.lastElementChild);
      const edge = e.shiftKey ? controls[0] : controls.at(-1);
      if (document.activeElement === edge || !controls.includes(document.activeElement)) {
        e.preventDefault();
        (e.shiftKey ? controls.at(-1) : controls[0])?.focus();
      }
      return;
    }
    if (e.key !== "Escape") return;
    if (modalRoot.querySelector("[data-confirm-mask]")) {
      closeConfirmModal();
      return;
    }
    if (modalRoot.querySelector("[data-modal-mask]")) {
      requestCloseModal();
      return;
    }
    if (state.fullscreen) toggleFullscreen(false);
  });
  window.addEventListener("beforeunload", (e) => {
    if (state.busyBatch || state.currentAuditTaskId || hasModalEdits() || feedbackDrafts.size) {
      e.preventDefault();
      e.returnValue = "";
    }
  });
  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.insertAdjacentHTML("afterbegin", icon(btn.dataset.nav, 19));
    btn.addEventListener("click", () => {
      const target = btn.dataset.nav;
      if (target === "cases") state.caseId = null;
      navigate(target === "cases" ? "#/cases" : `#/${target}`);
    });
  });
  window.addEventListener("hashchange", () => handleRoute());

  handleRoute();
})();
