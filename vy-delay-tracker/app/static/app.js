const STATUSES = [
  ["unclaimed", "Unclaimed"],
  ["submitted", "Submitted"],
  ["paid", "Paid"],
  ["no_compensation", "No compensation"],
  ["ignored", "Ignored"],
];

const LINE_COLORS = {
  R13: "#00866e",
  R13x: "#0f766e",
  R14: "#b45309",
  R21: "#4f46e5",
  R22: "#9333ea",
  R31: "#0369a1",
  RE30: "#1d4ed8",
  RE10: "#0369a1",
  RE11: "#0e7490",
  R12: "#b45309",
  L1: "#be123c",
  L2: "#be185d",
};

const state = {
  view: "delays",
  status: "unclaimed",
  line: "",
  station: "",
  q: "",
  page: 1,
  pageSize: 20,
  selected: new Set(),
  claimsData: null,
  statsData: null,
  settings: null,
  version: "",
  notifyServices: [],
  addFrom: null,
  addTo: null,
  suggestedLines: [],
};

const el = (tag, props = {}, ...children) => {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
};

let toastTimer;
function showToast(msg, isError = false) {
  const node = document.getElementById("toast");
  node.textContent = msg;
  node.className = "toast show" + (isError ? " err" : "");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => node.classList.remove("show"), 2600);
}

function lineColor(line) {
  return LINE_COLORS[line] || LINE_COLORS[line.toUpperCase()] || "#00866e";
}

function lineBadge(line) {
  const badge = el("span", { className: "line-tag" }, line);
  badge.style.background = lineColor(line);
  return badge;
}

function daysUntil(isoDate) {
  const target = new Date(isoDate + "T00:00:00");
  const now = new Date();
  now.setHours(0, 0, 0, 0);
  return Math.round((target - now) / 86400000);
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

function formatShortDate(isoDate) {
  const [y, m, d] = isoDate.split("-").map(Number);
  if (!y || !m || !d) return isoDate;
  return `${d} ${MONTHS[m - 1]}`;
}

function formatScanTime(isoTs) {
  if (!isoTs) return "Not checked yet";
  const m = isoTs.match(/^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})/);
  if (!m) return `Checked ${isoTs}`;
  const [, dayStr, hm] = m;
  const diff = daysUntil(dayStr);
  const when = diff === 0 ? "today" : diff === -1 ? "yesterday" : formatShortDate(dayStr);
  return `Checked ${when} at ${hm}`;
}

function daysSince(isoDate) {
  return -daysUntil(isoDate);
}

function routeKey(t) {
  return `${t.from_nsr}|${t.to_nsr}|${(t.lines || []).map((x) => x.toLowerCase()).sort().join(",")}`;
}

async function copyText(text) {
  if (navigator.clipboard && navigator.clipboard.writeText) {
    await navigator.clipboard.writeText(text);
    return;
  }
  const ta = el("textarea", { value: text, style: "position:fixed;opacity:0" });
  document.body.appendChild(ta);
  ta.select();
  document.execCommand("copy");
  ta.remove();
}

async function api(url, body, signal) {
  const opts = body !== undefined
    ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), signal }
    : { signal };
  const res = await fetch(url, opts);
  const text = await res.text();
  let data = {};
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      throw new Error("Invalid server response");
    }
  }
  if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

function loadingCard(text) {
  return el("div", { className: "card loading-box" }, el("span", { className: "spinner lg" }), el("span", {}, text));
}

function errorCard(msg, onRetry) {
  return el("div", { className: "card empty" },
    el("div", { style: "margin-bottom: 12px;" }, `Could not load data: ${msg}`),
    el("button", { className: "primary", onclick: onRetry }, "Retry"));
}

let claimsReqId = 0;
let claimsAbort = null;

async function loadClaims() {
  const reqId = ++claimsReqId;
  if (claimsAbort) claimsAbort.abort();
  claimsAbort = new AbortController();

  const list = document.getElementById("list");
  if (!state.claimsData) list.replaceChildren(loadingCard("Loading delays..."));
  else list.classList.add("is-loading");

  const q = new URLSearchParams({
    status: state.status,
    page: String(state.page),
    page_size: String(state.pageSize),
  });
  if (state.line) q.set("line", state.line);
  if (state.station) q.set("station", state.station);
  if (state.q) q.set("q", state.q);

  try {
    const data = await api(`api/claims?${q}`, undefined, claimsAbort.signal);
    if (reqId !== claimsReqId) return;
    state.claimsData = data;
    state.page = data.page;
    const visibleIds = new Set(data.claims.map((c) => c.id));
    for (const id of [...state.selected]) {
      if (!visibleIds.has(id)) state.selected.delete(id);
    }
    list.classList.remove("is-loading");
    renderDelays();
  } catch (err) {
    if (err.name === "AbortError" || reqId !== claimsReqId) return;
    list.classList.remove("is-loading");
    showToast(err.message, true);
    if (!state.claimsData) list.replaceChildren(errorCard(err.message, loadClaims));
  }
}

let statsReqId = 0;
async function loadStats() {
  const reqId = ++statsReqId;
  const loader = document.getElementById("stats-loader");
  const content = document.getElementById("stats-content");
  if (!state.statsData) {
    loader.classList.remove("hidden");
    content.classList.add("hidden");
  } else {
    content.classList.add("is-loading");
  }
  try {
    const data = await api("api/stats");
    if (reqId !== statsReqId) return;
    state.statsData = data;
    loader.classList.add("hidden");
    content.classList.remove("hidden", "is-loading");
    renderStats();
  } catch (err) {
    if (reqId !== statsReqId) return;
    loader.classList.add("hidden");
    content.classList.remove("is-loading");
    showToast(err.message, true);
    if (!state.statsData) {
      content.classList.remove("hidden");
      document.getElementById("stats-money").replaceChildren(errorCard(err.message, loadStats));
    }
  }
}

let settingsReqId = 0;
async function loadSettings() {
  const reqId = ++settingsReqId;
  const loader = document.getElementById("settings-loader");
  const errBox = document.getElementById("settings-error");
  const content = document.getElementById("settings-content");
  errBox.classList.add("hidden");
  if (!state.settings) {
    loader.classList.remove("hidden");
    content.classList.add("hidden");
  } else {
    content.classList.add("is-loading");
  }
  try {
    const data = await api("api/settings");
    if (reqId !== settingsReqId) return;
    state.settings = data.settings;
    state.version = data.version || "";
    state.notifyServices = data.notify_services || [];
    loader.classList.add("hidden");
    content.classList.remove("hidden", "is-loading");
    renderSettings();
    pollScanStatus();
  } catch (err) {
    if (reqId !== settingsReqId) return;
    loader.classList.add("hidden");
    content.classList.remove("is-loading");
    showToast(err.message, true);
    if (!state.settings) {
      errBox.replaceChildren(errorCard(err.message, loadSettings));
      errBox.classList.remove("hidden");
    }
  }
}

async function saveClaim(claim, fields, cardNode) {
  if (cardNode) cardNode.classList.add("is-loading");
  try {
    await api(`api/claims/${claim.id}`, {
      status: claim.status,
      case_number: claim.case_number,
      paid_nok: claim.paid_nok,
      ...fields,
    });
    showToast("Claim saved");
    await loadClaims();
  } catch (err) {
    if (cardNode) cardNode.classList.remove("is-loading");
    showToast(err.message, true);
  }
}

let settingsSaveChain = Promise.resolve(true);
function saveSettings(updater, toastMsg = "Settings saved", routesOnly = false) {
  const run = async () => {
    const next = typeof updater === "function" ? updater(state.settings) : updater;
    try {
      const res = await api("api/settings", next);
      state.settings = res.settings;
      if (routesOnly) renderRoutes();
      else renderSettings();
      showToast(toastMsg);
      return true;
    } catch (err) {
      if (routesOnly) renderRoutes();
      showToast(err.message, true);
      return false;
    }
  };
  settingsSaveChain = settingsSaveChain.then(run, run);
  return settingsSaveChain;
}

function setView(view) {
  state.view = view;
  document.getElementById("nav-delays").classList.toggle("active", view === "delays");
  document.getElementById("nav-stats").classList.toggle("active", view === "stats");
  document.getElementById("nav-settings").classList.toggle("active", view === "settings");
  document.getElementById("view-delays").classList.toggle("hidden", view !== "delays");
  document.getElementById("view-stats").classList.toggle("hidden", view !== "stats");
  document.getElementById("view-settings").classList.toggle("hidden", view !== "settings");
  if (view === "settings") loadSettings();
  else if (view === "stats") loadStats();
  else loadClaims();
}

function renderBulkBar() {
  const bar = document.getElementById("bulk-bar");
  const d = state.claimsData;
  const ids = [...state.selected];
  if (!d || !ids.length) {
    bar.classList.add("hidden");
    return;
  }
  bar.classList.remove("hidden");
  bar.replaceChildren(
    el("span", {}, `${ids.length} selected`),
    el("div", { className: "actions" },
      el("button", {
        type: "button",
        onclick: () => {
          d.claims.forEach((c) => state.selected.add(c.id));
          renderDelays();
        },
      }, "Select page"),
      el("button", {
        type: "button",
        onclick: () => { state.selected.clear(); renderDelays(); },
      }, "Clear"),
      el("button", {
        type: "button",
        className: "primary",
        onclick: async (e) => {
          const btn = e.currentTarget;
          btn.disabled = true;
          try {
            const res = await api("api/claims/bulk-ignore", { ids });
            state.selected.clear();
            showToast(`Ignored ${res.updated} claim${res.updated === 1 ? "" : "s"}`);
            await loadClaims();
          } catch (err) {
            btn.disabled = false;
            showToast(err.message, true);
          }
        },
      }, `Ignore selected (${ids.length})`)
    )
  );
}

function renderDelays() {
  const d = state.claimsData;
  if (!d) return;

  const scanEl = document.getElementById("last-scan");
  const scanParts = [
    formatScanTime(d.last_scan),
    d.last_archive_date ? `data through ${formatShortDate(d.last_archive_date)}` : null,
  ].filter(Boolean);
  scanEl.textContent = scanParts.join(" · ");
  scanEl.title = d.last_scan ? `Last Entur archive check: ${d.last_scan}` : "";

  const healthBanner = document.getElementById("health-banner");
  if (d.last_scan_error) {
    healthBanner.replaceChildren(el("span", {}, `Last scan warning: ${d.last_scan_error}`));
    healthBanner.classList.remove("hidden");
  } else {
    healthBanner.classList.add("hidden");
  }

  const onboard = document.getElementById("onboarding-banner");
  if (!d.has_routes) {
    onboard.replaceChildren(
      el("span", {}, "No commute routes configured yet. Add your first route in Settings to start tracking delays."),
      el("button", { className: "primary", onclick: () => setView("settings") }, "Open Settings")
    );
    onboard.classList.remove("hidden");
  } else {
    onboard.classList.add("hidden");
  }

  const stats = document.getElementById("stats");
  stats.replaceChildren(
    statCard("Unclaimed", String(d.overall.unclaimed || 0), "Ready to review"),
    statCard("Submitted", String(d.overall.submitted || 0), "Waiting for Vy"),
    statCard("Paid total", `${d.total_paid} NOK`, `${d.overall.paid || 0} paid claim${d.overall.paid === 1 ? "" : "s"}`),
    d.per_claim
      ? statCard("Est. per claim", `~${d.per_claim} NOK`, `Cap ${d.cap_per_30_days} NOK / 30d`)
      : statCard("Pass price", "Not set", "Set in Settings for NOK est."),
  );

  const tabs = document.getElementById("tabs");
  tabs.replaceChildren(
    ...[...STATUSES, ["all", "All"]].map(([value, label]) =>
      el("button", {
        className: value === state.status ? "active" : "",
        onclick: () => { state.status = value; state.page = 1; state.selected.clear(); loadClaims(); },
      }, `${label} (${d.counts[value] || 0})`)
    )
  );

  const lineSel = document.getElementById("filter-line");
  lineSel.replaceChildren(
    el("option", { value: "", selected: !state.line }, "All lines"),
    ...d.filters.lines.map((l) => el("option", { value: l, selected: l === state.line }, l))
  );

  const stationSel = document.getElementById("filter-station");
  stationSel.replaceChildren(
    el("option", { value: "", selected: !state.station }, "All stations"),
    ...d.filters.stations.map((s) => el("option", { value: s, selected: s === state.station }, s))
  );

  document.getElementById("filter-clear").classList.toggle("hidden", !state.line && !state.station && !state.q);
  renderBulkBar();

  const list = document.getElementById("list");
  list.replaceChildren(
    ...(d.claims.length ? d.claims.map(claimCard) : [el("div", { className: "card empty" }, "No delays match these filters.")])
  );

  const pager = document.getElementById("pager");
  if (d.total === 0) {
    pager.classList.add("hidden");
  } else {
    pager.classList.remove("hidden");
    const start = (d.page - 1) * d.page_size + 1;
    const end = Math.min(d.total, d.page * d.page_size);
    const prevBtn = el("button", { disabled: d.page <= 1, onclick: () => { state.page--; loadClaims(); } }, "Previous");
    const nextBtn = el("button", { disabled: d.page >= d.pages, onclick: () => { state.page++; loadClaims(); } }, "Next");
    pager.replaceChildren(
      el("span", { className: "muted" }, `Showing ${start}-${end} of ${d.total}`),
      d.pages > 1
        ? el("div", { className: "pager-btns" }, prevBtn, el("span", { className: "muted" }, `Page ${d.page} of ${d.pages}`), nextBtn)
        : el("span")
    );
  }
}

function statCard(label, val, sub) {
  return el("div", { className: "stat" },
    el("div", { className: "stat-label" }, label),
    el("div", { className: "stat-val" }, val),
    el("div", { className: "stat-sub" }, sub));
}

function claimCard(claim) {
  const late = claim.kind === "cancelled"
    ? el("span", { className: "pill cancelled" }, claim.delay_minutes ? `Cancelled · +${claim.delay_minutes} min` : "Cancelled")
    : el("span", { className: "pill delay" }, `+${claim.delay_minutes} min`);

  const outcome = claim.status === "paid" && claim.paid_nok != null
    ? el("span", { className: "pill paid" }, `Paid ${claim.paid_nok} NOK`)
    : claim.status === "no_compensation"
      ? el("span", { className: "pill none" }, "No compensation")
      : "";

  const leftDays = daysUntil(claim.deadline);
  const deadlineEl = claim.status === "unclaimed" && leftDays <= 14
    ? el("span", { className: "pill warn" }, leftDays < 0 ? `Expired ${claim.deadline}` : `Due ${claim.deadline} (${leftDays}d left)`)
    : el("span", {}, `Claim by ${claim.deadline}`);

  const metaItems = [el("span", {}, `Aimed arrival ${claim.arr_local}`), deadlineEl];
  if (claim.note) metaItems.push(el("span", {}, claim.note));
  if (claim.case_number) metaItems.push(el("span", { className: "pill id-tag" }, claim.case_number));
  if (claim.status === "submitted" && claim.submitted_at) {
    const waited = daysSince(claim.submitted_at);
    if (waited >= 42) {
      metaItems.push(el("span", { className: "pill warn" }, `No reply (${Math.floor(waited / 7)}w)`));
    } else {
      metaItems.push(el("span", {}, `Submitted ${claim.submitted_at}`));
    }
  }

  const check = el("input", {
    type: "checkbox",
    className: "claim-check",
    checked: state.selected.has(claim.id),
    "aria-label": `Select ${claim.operating_date} ${claim.dep_local} ${claim.line}`,
    onchange: () => {
      if (check.checked) state.selected.add(claim.id);
      else state.selected.delete(claim.id);
      renderBulkBar();
    },
  });

  const status = el("select", { "aria-label": "Claim status" },
    ...STATUSES.map(([value, label]) => el("option", { value, selected: value === claim.status }, label)));
  const caseNumber = el("input", { className: "claim-id", placeholder: "Vy claim ID", "aria-label": "Vy claim ID", value: claim.case_number });
  const paid = el("input", { className: "paid", placeholder: "Paid NOK", "aria-label": "Paid NOK", type: "number", step: "0.01", min: "0", value: claim.paid_nok ?? "" });

  const cardEl = el("div", { className: "card claim" });

  const commit = (chosenStatus) => {
    let nextStatus = chosenStatus ?? status.value;
    const id = caseNumber.value.trim();
    const amount = paid.value.trim();
    if (!chosenStatus) {
      if (amount !== "" && Number(amount) > 0 && (nextStatus === "unclaimed" || nextStatus === "submitted")) {
        nextStatus = "paid";
      } else if (id !== "" && nextStatus === "unclaimed") {
        nextStatus = "submitted";
      }
    }
    saveClaim(claim, { status: nextStatus, case_number: id, paid_nok: nextStatus === "no_compensation" ? null : amount }, cardEl);
  };

  status.onchange = () => commit(status.value);
  const onEnter = (e) => { if (e.key === "Enter") commit(); };
  caseNumber.onkeydown = onEnter;
  paid.onkeydown = onEnter;

  const copyBtn = el("button", {
    type: "button",
    className: "ghost",
    onclick: async () => {
      const summary = [
        `Date: ${claim.operating_date}`,
        `Route: ${claim.from_name} -> ${claim.to_name} (${claim.line})`,
        `Planned departure: ${claim.dep_local}, aimed arrival: ${claim.arr_local}`,
        claim.kind === "cancelled"
          ? `Status: Cancelled${claim.delay_minutes ? ` (+${claim.delay_minutes} min)` : ""}`
          : `Status: Delayed +${claim.delay_minutes} min`,
        claim.note ? `Note: ${claim.note}` : null,
        `Claim deadline: ${claim.deadline}`,
      ].filter(Boolean).join("\n");
      try {
        await copyText(summary);
        showToast("Claim summary copied");
      } catch {
        showToast("Could not copy to clipboard", true);
      }
    },
  }, "Copy");

  const quickToggle = claim.status === "ignored"
    ? el("button", { className: "ghost", onclick: () => saveClaim(claim, { status: "unclaimed" }, cardEl) }, "Restore")
    : el("button", { className: "ghost", onclick: () => saveClaim(claim, { status: "ignored" }, cardEl) }, "Ignore");

  const legBar = claim.legs && claim.legs.length > 1
    ? el("div", { className: "leg-switcher" },
        el("span", { className: "leg-switcher-label" }, "Matched legs:"),
        ...claim.legs.map((leg, idx) => {
          const active = leg.from_nsr === claim.from_nsr && leg.to_nsr === claim.to_nsr;
          const suffix = leg.delay_minutes != null ? ` (+${leg.delay_minutes}m)` : "";
          return el("button", {
            type: "button",
            className: "leg-pill" + (active ? " active" : ""),
            disabled: active,
            onclick: () => saveClaim(claim, {
              status: status.value,
              case_number: caseNumber.value.trim(),
              paid_nok: status.value === "no_compensation" ? null : paid.value.trim(),
              leg_index: idx,
            }, cardEl),
          }, `${leg.from_name} → ${leg.to_name}${suffix}`);
        }))
    : "";

  cardEl.append(
    el("div", { className: "claim-top" },
      el("div", { className: "claim-left" },
        check,
        lineBadge(claim.line),
        el("span", { className: "route-title" }, `${claim.from_name} → ${claim.to_name}`),
        el("span", { className: "when" }, `${claim.operating_date} · ${claim.dep_local}`)),
      el("div", { className: "claim-right" }, outcome, late)),
    legBar,
    el("div", { className: "claim-meta" }, ...metaItems),
    el("div", { className: "claim-actions" },
      el("a", { className: "btn-primary", href: claim.claim_url, target: "_blank", rel: "noopener noreferrer" }, "Open Vy form"),
      status, caseNumber, paid,
      el("button", { onclick: () => commit() }, "Save"),
      el("div", { className: "claim-actions-right" }, copyBtn, quickToggle)));
  return cardEl;
}

function miniStat(k, v) {
  return el("div", { className: "mini-stat" }, el("div", { className: "k" }, k), el("div", { className: "v" }, v));
}

function renderStats() {
  const s = state.statsData;
  if (!s) return;
  const t = s.totals;

  document.getElementById("stats-money").replaceChildren(
    statCard("Total paid", `${t.total_paid_nok} NOK`, `${t.paid} paid claim${t.paid === 1 ? "" : "s"}`),
    statCard("This month", `${t.this_month_nok} NOK`, "Current calendar month"),
    statCard("This week", `${t.this_week_nok} NOK`, "Current ISO week"),
    statCard("Avg payout", `${t.avg_payout_nok} NOK`, t.per_claim ? `Expected ~${t.per_claim} NOK` : "Per paid claim"),
  );

  const capCard = document.getElementById("stats-cap-card");
  if (t.cap_per_30_days > 0) {
    capCard.classList.remove("hidden");
    const pct = Math.min(100, Math.round((t.last_30_days_nok / t.cap_per_30_days) * 100));
    const fill = el("div", { className: "progress-fill" });
    fill.style.width = `${pct}%`;
    capCard.replaceChildren(
      el("div", { className: "claim-top" },
        el("span", { style: "font-weight: 650;" }, "30-day compensation cap (50% of pass price)"),
        el("span", { className: "muted" }, `${t.last_30_days_nok} / ${t.cap_per_30_days} NOK (${pct}%)`)),
      el("div", { className: "progress-track" }, fill));
  } else {
    capCard.classList.add("hidden");
  }

  document.getElementById("stats-outcomes").replaceChildren(
    miniStat("Approval rate", t.approval_rate != null ? `${t.approval_rate}%` : "N/A"),
    miniStat("Paid", String(t.paid)),
    miniStat("Rejected by Vy", String(t.no_compensation)),
    miniStat("Pending (Submitted)", String(t.submitted)),
    miniStat("Unclaimed", String(t.unclaimed)),
    miniStat("Ignored", String(t.ignored)),
    miniStat("Cancelled / Delayed", `${t.cancelled} / ${t.delayed}`),
    miniStat("Avg delay", t.avg_delay_minutes != null ? `+${t.avg_delay_minutes} min` : "N/A"),
  );

  const w = t.worst_delay;
  document.getElementById("stats-worst").textContent = w
    ? `Worst recorded delay: +${w.minutes} min on ${w.line} (${w.from_name} → ${w.to_name}, ${w.date} ${w.dep_local}, ${w.kind})`
    : "No delays recorded yet.";

  const makeTable = (headers, rows, emptyText) => {
    if (!rows.length) return el("div", { className: "empty" }, emptyText);
    return el("table", { className: "stats-table" },
      el("thead", {}, el("tr", {}, ...headers.map(([label, isNum]) => el("th", { className: isNum ? "num" : "" }, label)))),
      el("tbody", {}, ...rows));
  };

  document.getElementById("stats-months").replaceChildren(
    makeTable(
      [["Month", false], ["Delays", true], ["Paid", true], ["Rejected", true], ["NOK", true]],
      s.by_month.map((m) => el("tr", {},
        el("td", {}, m.month),
        el("td", { className: "num" }, String(m.total)),
        el("td", { className: "num" }, String(m.paid_count)),
        el("td", { className: "num" }, String(m.rejected_count)),
        el("td", { className: "num", style: "font-weight: 600;" }, `${m.paid_nok}`))),
      "No monthly data yet."
    )
  );

  document.getElementById("stats-weeks").replaceChildren(
    makeTable(
      [["Week", false], ["Delays", true], ["Paid", true], ["Rejected", true], ["NOK", true]],
      s.by_week.map((wk) => el("tr", {},
        el("td", {}, el("div", {}, wk.week), el("div", { className: "muted", style: "font-size: 11px;" }, wk.range)),
        el("td", { className: "num" }, String(wk.total)),
        el("td", { className: "num" }, String(wk.paid_count)),
        el("td", { className: "num" }, String(wk.rejected_count)),
        el("td", { className: "num", style: "font-weight: 600;" }, `${wk.paid_nok}`))),
      "No weekly data yet."
    )
  );

  document.getElementById("stats-lines").replaceChildren(
    makeTable(
      [["Line", false], ["Total", true], ["Canc.", true], ["Avg", true], ["Max", true], ["NOK", true]],
      s.by_line.map((ln) => el("tr", {},
        el("td", {}, lineBadge(ln.line)),
        el("td", { className: "num" }, String(ln.total)),
        el("td", { className: "num" }, String(ln.cancelled)),
        el("td", { className: "num" }, ln.avg_delay != null ? `+${ln.avg_delay}m` : "-"),
        el("td", { className: "num" }, ln.max_delay != null ? `+${ln.max_delay}m` : "-"),
        el("td", { className: "num", style: "font-weight: 600;" }, `${ln.paid_nok}`))),
      "No line data yet."
    )
  );

  const maxDay = Math.max(1, ...s.by_weekday.map((d) => d.count));
  document.getElementById("stats-weekdays").replaceChildren(
    ...s.by_weekday.map((d) => {
      const fill = el("div", { className: "bar-fill" });
      fill.style.width = `${Math.round((d.count / maxDay) * 100)}%`;
      return el("div", { className: "bar-row" },
        el("span", { className: "muted" }, d.day),
        el("div", { className: "bar-track" }, fill),
        el("span", { style: "text-align: right; font-variant-numeric: tabular-nums; font-weight: 600;" }, String(d.count)));
    })
  );

  const hoursBox = document.getElementById("stats-hours");
  if (!s.by_hour || !s.by_hour.length) {
    hoursBox.replaceChildren(el("div", { className: "empty" }, "No departure hour data yet."));
  } else {
    const maxHr = Math.max(1, ...s.by_hour.map((h) => h.count));
    hoursBox.replaceChildren(
      ...s.by_hour.map((h) => {
        const fill = el("div", { className: "bar-fill" });
        fill.style.width = `${Math.round((h.count / maxHr) * 100)}%`;
        return el("div", { className: "bar-row wide", title: `${h.cancelled} cancelled, ${h.delayed} delayed` },
          el("span", { className: "muted" }, h.hour),
          el("div", { className: "bar-track" }, fill),
          el("span", { style: "text-align: right; font-variant-numeric: tabular-nums; font-weight: 600;" }, String(h.count)));
      })
    );
  }
}

function updatePriceHint() {
  const price = Number(document.getElementById("s-price").value) || 0;
  document.getElementById("price-hint").textContent = price > 0
    ? `~${(price / 60).toFixed(2)} NOK per claim · cap ${(price / 2).toFixed(0)} NOK per 30 days`
    : "Optional. Shows estimated NOK payout per claim and 30-day cap.";
}

function renderSettings() {
  const s = state.settings;
  if (!s) return;

  document.getElementById("s-notify").value = s.notify_service || "";
  document.getElementById("notify-list").replaceChildren(
    ...state.notifyServices.map((srv) => el("option", { value: srv }))
  );
  document.getElementById("s-scan-time").value = s.scan_time || "08:00";
  document.getElementById("s-price").value = s.pass_price ?? 0;
  document.getElementById("s-name").value = s.contact_name || "";
  document.getElementById("s-email").value = s.contact_email || "";
  document.getElementById("s-bank").value = s.bank_account || "";
  document.getElementById("app-version").textContent = state.version ? `Vy Delay Tracker v${state.version}` : "Vy Delay Tracker";
  updatePriceHint();
  renderRoutes();
}

function renderRoutes() {
  const s = state.settings;
  if (!s) return;

  const activeCount = s.trips.filter((t) => t.enabled).length;
  document.getElementById("route-summary").textContent = `${s.trips.length} configured · ${activeCount} enabled`;

  const list = document.getElementById("route-list");
  list.classList.toggle("hidden", s.trips.length === 0);
  document.getElementById("route-empty").classList.toggle("hidden", s.trips.length > 0);
  list.replaceChildren(
    ...s.trips.map((trip) => {
      const rKey = routeKey(trip);
      const rowEl = el("div", { className: "route-row" + (trip.enabled ? "" : " disabled") });
      const cb = el("input", {
        type: "checkbox",
        checked: trip.enabled,
        "aria-label": `Enable ${trip.from_name} to ${trip.to_name}`,
        onchange: () => {
          const enabled = cb.checked;
          rowEl.classList.add("is-loading");
          saveSettings(
            (cur) => ({ ...cur, trips: cur.trips.map((t) => (routeKey(t) === rKey ? { ...t, enabled } : t)) }),
            enabled ? `Enabled ${trip.name}` : `Paused ${trip.name}`,
            true,
          );
        },
      });
      const removeBtn = el("button", {
        className: "danger-text",
        onclick: () => {
          rowEl.classList.add("is-loading");
          saveSettings(
            (cur) => ({ ...cur, trips: cur.trips.filter((t) => routeKey(t) !== rKey) }),
            `Removed ${trip.name}`,
            true,
          );
        },
      }, "Remove");

      rowEl.append(
        el("div", { className: "route-info" },
          cb,
          el("div", {},
            el("div", { style: "font-weight: 600;" }, `${trip.from_name} → ${trip.to_name}`),
            el("div", { className: "nsr-sub" }, `${trip.from_nsr} → ${trip.to_nsr}`)),
          ...(trip.lines.length ? trip.lines.map(lineBadge) : [el("span", { className: "pill none" }, "All Vy lines")])),
        removeBtn);
      return rowEl;
    })
  );
}

function parsedAddLines() {
  return document.getElementById("add-lines").value.split(",").map((x) => x.trim()).filter(Boolean);
}

function renderLineSuggestions(statusText = "") {
  const box = document.getElementById("line-suggestions");
  if (statusText === "loading") {
    box.replaceChildren(el("span", { className: "spinner" }), el("span", { className: "muted" }, "Finding Vy lines..."));
    return;
  }
  if (statusText) {
    box.replaceChildren(el("span", { className: "muted" }, statusText));
    return;
  }
  if (!state.addFrom || !state.addTo) {
    box.replaceChildren();
    return;
  }
  if (!state.suggestedLines.length) {
    box.replaceChildren(el("span", { className: "pill warn" }, "No direct Vy rail lines found between these stations"));
    return;
  }
  const chosen = new Set(parsedAddLines().map((l) => l.toLowerCase()));
  box.replaceChildren(
    el("span", { className: "muted" }, "Vy lines (click to limit, blank = all):"),
    ...state.suggestedLines.map((line) => {
      const picked = chosen.has(line.toLowerCase());
      const btn = el("button", {
        type: "button",
        className: "line-chip" + (picked ? " picked" : ""),
        onclick: () => {
          const cur = parsedAddLines();
          const idx = cur.findIndex((x) => x.toLowerCase() === line.toLowerCase());
          if (idx >= 0) cur.splice(idx, 1);
          else cur.push(line);
          document.getElementById("add-lines").value = cur.join(", ");
          renderLineSuggestions();
        },
      }, line);
      if (picked) btn.style.background = lineColor(line);
      return btn;
    })
  );
}

let linesReqId = 0;
let linesAbort = null;
async function refreshSuggestedLines() {
  linesReqId++;
  if (linesAbort) linesAbort.abort();
  state.suggestedLines = [];
  if (!state.addFrom || !state.addTo || state.addFrom.nsr === state.addTo.nsr) {
    renderLineSuggestions();
    return;
  }
  const myId = linesReqId;
  linesAbort = new AbortController();
  renderLineSuggestions("loading");
  try {
    const q = new URLSearchParams({ from: state.addFrom.nsr, to: state.addTo.nsr });
    const res = await api(`api/lines?${q}`, undefined, linesAbort.signal);
    if (myId !== linesReqId) return;
    state.suggestedLines = res.lines || [];
    renderLineSuggestions();
  } catch (err) {
    if (err.name === "AbortError" || myId !== linesReqId) return;
    renderLineSuggestions("Could not look up lines (leave blank for all)");
  }
}

function setupStationSearch(inputId, listId, nsrId, key) {
  const input = document.getElementById(inputId);
  const box = document.getElementById(listId);
  const nsrLabel = document.getElementById(nsrId);
  let timer;
  let reqId = 0;
  let abortCtrl = null;

  input.oninput = () => {
    state[key] = null;
    nsrLabel.textContent = "";
    refreshSuggestedLines();
    const q = input.value.trim();
    clearTimeout(timer);
    if (abortCtrl) abortCtrl.abort();
    reqId++;
    if (q.length < 2) {
      box.classList.add("hidden");
      return;
    }
    const myId = reqId;
    box.replaceChildren(el("div", { className: "searching" }, el("span", { className: "spinner" }), el("span", {}, "Searching stations...")));
    box.classList.remove("hidden");
    timer = setTimeout(async () => {
      abortCtrl = new AbortController();
      try {
        const res = await api(`api/stations?q=${encodeURIComponent(q)}`, undefined, abortCtrl.signal);
        if (myId !== reqId) return;
        if (!res.stations.length) {
          box.replaceChildren(el("div", { className: "searching" }, "No rail stations found"));
          return;
        }
        box.replaceChildren(
          ...res.stations.map((st) =>
            el("button", {
              type: "button",
              onclick: () => {
                reqId++;
                if (abortCtrl) abortCtrl.abort();
                state[key] = st;
                input.value = st.name;
                nsrLabel.textContent = st.nsr;
                box.classList.add("hidden");
                refreshSuggestedLines();
              },
            }, el("span", {}, st.label), el("span", { className: "nsr-sub" }, st.nsr))
          )
        );
        box.classList.remove("hidden");
      } catch (err) {
        if (err.name === "AbortError" || myId !== reqId) return;
        box.classList.add("hidden");
      }
    }, 220);
  };

  document.addEventListener("click", (e) => {
    if (!input.parentElement.contains(e.target)) box.classList.add("hidden");
  });
}

document.getElementById("nav-delays").onclick = () => setView("delays");
document.getElementById("nav-stats").onclick = () => setView("stats");
document.getElementById("nav-settings").onclick = () => setView("settings");

let qTimer;
document.getElementById("filter-q").oninput = (e) => {
  clearTimeout(qTimer);
  const val = e.target.value.trim();
  qTimer = setTimeout(() => { state.q = val; state.page = 1; loadClaims(); }, 220);
};
document.getElementById("filter-line").onchange = (e) => {
  state.line = e.target.value; state.page = 1; loadClaims();
};
document.getElementById("filter-station").onchange = (e) => {
  state.station = e.target.value; state.page = 1; loadClaims();
};
document.getElementById("filter-clear").onclick = () => {
  state.line = ""; state.station = ""; state.q = ""; state.page = 1;
  document.getElementById("filter-q").value = "";
  loadClaims();
};

document.getElementById("s-price").oninput = updatePriceHint;

document.getElementById("test-notify").onclick = async (e) => {
  const btn = e.currentTarget;
  btn.disabled = true;
  btn.replaceChildren(el("span", { className: "btn-inline" }, el("span", { className: "spinner" }), el("span", {}, "Sending...")));
  try {
    await api("api/test-notify", { notify_service: document.getElementById("s-notify").value.trim() });
    showToast("Test notification sent");
  } catch (err) {
    showToast(err.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = "Test";
  }
};

let backfillPollTimer = null;
let wasBackfilling = false;
async function pollScanStatus() {
  clearTimeout(backfillPollTimer);
  const box = document.getElementById("backfill-status");
  const b30 = document.getElementById("backfill-30");
  const b90 = document.getElementById("backfill-90");
  try {
    const st = await api("api/scan-status");
    if (st.running) {
      wasBackfilling = true;
      b30.disabled = true;
      b90.disabled = true;
      const pct = st.total ? Math.round((st.done / st.total) * 100) : 0;
      const fill = el("div", { className: "progress-fill" });
      fill.style.width = `${pct}%`;
      box.replaceChildren(
        el("div", { className: "claim-top" },
          el("span", { className: "btn-inline" }, el("span", { className: "spinner" }), el("span", {}, `Running ${st.mode || "scan"}: ${st.done}/${st.total} days`)),
          el("span", { className: "muted" }, `${st.added} new`)),
        el("div", { className: "progress-track" }, fill)
      );
      box.classList.remove("hidden");
      backfillPollTimer = setTimeout(pollScanStatus, 1000);
    } else {
      b30.disabled = false;
      b90.disabled = false;
      if (wasBackfilling) {
        wasBackfilling = false;
        const msg = st.error
          ? `Finished with warnings (${st.added} new): ${st.error}`
          : `Backfill complete: ${st.added} new delay${st.added === 1 ? "" : "s"} added`;
        box.replaceChildren(el("div", { className: "muted" }, msg));
        box.classList.remove("hidden");
        showToast(st.error ? "Backfill finished with warnings" : `Backfill added ${st.added} delays`, Boolean(st.error));
        state.claimsData = null;
        state.statsData = null;
      }
    }
  } catch {
    b30.disabled = false;
    b90.disabled = false;
  }
}

async function triggerBackfill(days) {
  try {
    await api("api/backfill", { days });
    wasBackfilling = true;
    pollScanStatus();
  } catch (err) {
    showToast(err.message, true);
  }
}

document.getElementById("backfill-30").onclick = () => triggerBackfill(30);
document.getElementById("backfill-90").onclick = () => triggerBackfill(90);

const resetModal = document.getElementById("reset-modal");
const closeResetModal = () => resetModal.classList.add("hidden");
document.getElementById("reset-db-btn").onclick = () => resetModal.classList.remove("hidden");
document.getElementById("reset-cancel").onclick = closeResetModal;
resetModal.onclick = (e) => { if (e.target === resetModal) closeResetModal(); };
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && !resetModal.classList.contains("hidden")) closeResetModal();
});
document.getElementById("reset-confirm").onclick = async (e) => {
  const btn = e.currentTarget;
  btn.disabled = true;
  btn.replaceChildren(el("span", { className: "btn-inline" }, el("span", { className: "spinner" }), el("span", {}, "Resetting...")));
  try {
    const res = await api("api/claims/reset", {});
    state.claimsData = null;
    state.statsData = null;
    state.selected.clear();
    state.line = "";
    state.station = "";
    state.q = "";
    state.page = 1;
    document.getElementById("filter-q").value = "";
    document.getElementById("last-scan").textContent = "Not checked yet";
    closeResetModal();
    showToast(`Cleared ${res.deleted} claim${res.deleted === 1 ? "" : "s"}`);
  } catch (err) {
    showToast(err.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = "Delete all claims";
  }
};

document.getElementById("save-general").onclick = async (e) => {
  const btn = e.currentTarget;
  btn.disabled = true;
  btn.replaceChildren(el("span", { className: "btn-inline" }, el("span", { className: "spinner" }), el("span", {}, "Saving...")));
  await saveSettings((cur) => ({
    ...cur,
    notify_service: document.getElementById("s-notify").value.trim(),
    scan_time: document.getElementById("s-scan-time").value || "08:00",
    pass_price: Number(document.getElementById("s-price").value) || 0,
    contact_name: document.getElementById("s-name").value.trim(),
    contact_email: document.getElementById("s-email").value.trim(),
    bank_account: document.getElementById("s-bank").value.trim(),
  }));
  btn.disabled = false;
  btn.textContent = "Save settings";
};

document.getElementById("routes-all-on").onclick = () => {
  saveSettings((cur) => ({ ...cur, trips: cur.trips.map((t) => ({ ...t, enabled: true })) }), "All routes enabled", true);
};
document.getElementById("routes-all-off").onclick = () => {
  saveSettings((cur) => ({ ...cur, trips: cur.trips.map((t) => ({ ...t, enabled: false })) }), "All routes paused", true);
};

document.getElementById("add-lines").oninput = () => renderLineSuggestions();

document.getElementById("add-route-btn").onclick = async (e) => {
  const from = state.addFrom;
  const to = state.addTo;
  const lines = parsedAddLines();
  if (!from || !to) return showToast("Pick both stations from the dropdown list", true);
  if (from.nsr === to.nsr) return showToast("From and To stations must be different", true);

  const both = document.getElementById("add-both").checked;
  const additions = [{
    name: `${from.name} to ${to.name}`,
    from_name: from.name,
    from_nsr: from.nsr,
    to_name: to.name,
    to_nsr: to.nsr,
    lines,
    enabled: true,
  }];
  if (both) {
    additions.push({
      name: `${to.name} to ${from.name}`,
      from_name: to.name,
      from_nsr: to.nsr,
      to_name: from.name,
      to_nsr: from.nsr,
      lines,
      enabled: true,
    });
  }

  const btn = e.currentTarget;
  btn.disabled = true;
  btn.replaceChildren(el("span", { className: "btn-inline" }, el("span", { className: "spinner" }), el("span", {}, "Adding...")));
  const ok = await saveSettings(
    (cur) => ({ ...cur, trips: [...cur.trips, ...additions] }),
    both ? "Added both directions" : "Route added",
    true,
  );
  btn.disabled = false;
  btn.textContent = "Add route";

  if (ok) {
    state.addFrom = null;
    state.addTo = null;
    state.suggestedLines = [];
    document.getElementById("add-from").value = "";
    document.getElementById("add-to").value = "";
    document.getElementById("add-lines").value = "";
    document.getElementById("add-from-nsr").textContent = "";
    document.getElementById("add-to-nsr").textContent = "";
    renderLineSuggestions();
  }
};

document.getElementById("scan").onclick = async (event) => {
  const btn = event.currentTarget;
  btn.disabled = true;
  btn.replaceChildren(el("span", { className: "btn-inline" }, el("span", { className: "spinner" }), el("span", {}, "Scanning...")));
  try {
    const res = await api("api/scan", {});
    const msg = res.added > 0 ? `Scan complete: ${res.added} new delay${res.added === 1 ? "" : "s"}` : "Scan complete: no new delays";
    showToast(msg);
    if (state.view === "delays") await loadClaims();
    else if (state.view === "stats") await loadStats();
  } catch (err) {
    showToast(err.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = "Scan now";
  }
};

setupStationSearch("add-from", "add-from-list", "add-from-nsr", "addFrom");
setupStationSearch("add-to", "add-to-list", "add-to-nsr", "addTo");
loadClaims();
