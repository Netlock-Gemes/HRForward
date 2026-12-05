"use strict";

// Copy range + Captions pages. Shares helpers from app.js (window.HR).
(() => {
  const { $, $$, api, toast, esc, icon, avatar, chatLabel, Picker, pickers, boot } = window.HR;
  const page = boot.page;
  const kind = page === "copy" ? "copy" : "caption";
  const form = $("[data-tool-form]");
  const infoEl = $("[data-range-info]");
  const errorEl = $("[data-tool-error]");
  const samplesEl = $("[data-samples]");
  const startBtn = $("[data-start-btn]");
  const previewBtn = $("[data-preview-btn]");
  const DRAFT = `hrf-draft-${page}`;

  let rangeInfo = null;
  let previewed = false;
  let jobs = [];

  // ---------- Destination picker (copy page) ----------

  let picker = null;
  if (page === "copy") {
    picker = new Picker($("[data-tool-picker]"), "copyto", () => ({
      has: (id) => !!rangeInfo && String(rangeInfo.chat_id) === String(id),
    }));
    picker.input.placeholder = "Search your channels…";
    pickers.push(picker);
  }

  // ---------- Form state ----------

  const split = (v) => v.split(",").map((s) => s.trim()).filter(Boolean);

  function rules() {
    return {
      base: form.querySelector("[name=base]:checked").value,
      remove_texts: split(form.remove_texts.value),
      regex_find: form.regex_find.value,
      regex_replace: form.regex_replace.value,
      regex_ignore_case: form.regex_ignore_case.checked,
      prefix: form.prefix.value,
      suffix: form.suffix.value,
      clean_filename: form.clean_filename.checked,
      keep_extension: form.keep_extension.checked,
    };
  }

  function body() {
    const data = { first: form.first.value.trim(), last: form.last.value.trim(), rules: rules() };
    if (page === "copy") {
      data.destinations = picker.values;
      data.only_files = form.querySelector("[name=only_files]:checked").value === "1";
      data.gap_seconds = Number(form.gap_seconds.value) || 2;
    }
    return data;
  }

  function syncRules() {
    const base = form.querySelector("[name=base]:checked").value;
    $("[data-rules-panel]", form).hidden = base === "none";
    $("[data-only-filename]", form).hidden = base !== "filename";
  }

  function invalidate() {
    if (page === "captions") {
      previewed = false;
      startBtn.disabled = true;
      startBtn.textContent = "Change captions";
    }
  }

  function saveDraft() {
    const d = body();
    delete d.first;
    delete d.last;
    try {
      localStorage.setItem(DRAFT, JSON.stringify(d));
    } catch (_) {}
  }

  function loadDraft() {
    let d;
    try {
      d = JSON.parse(localStorage.getItem(DRAFT) || "null");
    } catch (_) {}
    if (!d) return;
    const r = d.rules || {};
    const base = form.querySelector(`[name=base][value="${r.base}"]`);
    if (base) base.checked = true;
    form.remove_texts.value = (r.remove_texts || []).join(", ");
    form.regex_find.value = r.regex_find || "";
    form.regex_replace.value = r.regex_replace || "";
    form.regex_ignore_case.checked = r.regex_ignore_case !== false;
    form.prefix.value = r.prefix || "";
    form.suffix.value = r.suffix || "";
    form.clean_filename.checked = r.clean_filename !== false;
    form.keep_extension.checked = !!r.keep_extension;
    if (page === "copy") {
      picker.set(d.destinations || []);
      const of = form.querySelector(`[name=only_files][value="${d.only_files ? 1 : 0}"]`);
      if (of) of.checked = true;
      form.gap_seconds.value = d.gap_seconds || 2;
    }
  }

  // ---------- Range lookup ----------

  let rangeTimer;
  let rangeSeq = 0;

  function scheduleRange() {
    clearTimeout(rangeTimer);
    rangeInfo = null;
    const first = form.first.value.trim();
    const last = form.last.value.trim();
    if (!first || !last) {
      infoEl.hidden = true;
      return;
    }
    infoEl.hidden = false;
    infoEl.className = "range-info";
    infoEl.textContent = "Checking the links…";
    rangeTimer = setTimeout(async () => {
      const seq = ++rangeSeq;
      try {
        const data = await api("POST", `/api/range${page === "captions" ? "?edit=1" : ""}`, { first, last });
        if (seq !== rangeSeq) return;
        rangeInfo = data.range;
        renderRange();
        if (picker) picker.render();
      } catch (err) {
        if (seq !== rangeSeq) return;
        infoEl.className = "range-info is-error";
        infoEl.innerHTML = `${icon("alert")}<span>${esc(err.message)}</span>`;
      }
    }, 450);
  }

  function renderRange() {
    const r = rangeInfo;
    const { chat } = chatLabel(r.chat_id);
    const chatView = chat.unknown ? { ...chat, title: r.chat_title } : chat;
    let status = "";
    if (page === "captions") {
      status = r.can_edit
        ? `<span class="ok">${icon("check")}You can edit captions here</span>`
        : `<span class="bad">${icon("alert")}${esc(r.edit_error || "You can't edit captions here")}</span>`;
    }
    infoEl.className = "range-info" + (page === "captions" && !r.can_edit ? " is-error" : "");
    infoEl.innerHTML = `${avatar(chatView)}
      <div><strong>${esc(r.chat_title)}</strong>
      <span>#${r.first_id} → #${r.last_id} · up to ${r.count.toLocaleString()} message${r.count === 1 ? "" : "s"}</span>
      ${status}</div>`;
  }

  // ---------- Preview ----------

  async function preview() {
    errorEl.textContent = "";
    const data = body();
    if (!data.first || !data.last) return fail("Paste both message links first.");
    previewBtn.classList.add("is-busy");
    samplesEl.hidden = false;
    samplesEl.innerHTML = `<p class="hint">Reading the first posts…</p>`;
    try {
      const res = await api("POST", "/api/range/preview", { first: data.first, last: data.last, rules: data.rules });
      const items = res.samples;
      if (!items.length) {
        samplesEl.innerHTML = `<p class="hint">No photos, videos or files in the first part of this range, so there’s nothing to preview.</p>`;
      } else {
        const changed = items.filter((s) => s.changed).length;
        samplesEl.innerHTML =
          `<div class="samples-head"><strong>Preview</strong><span>first ${items.length} media posts · ${changed} would change</span></div>` +
          items
            .map(
              (s) => `<div class="sample ${s.changed ? "" : "is-same"}">
              <div class="sample-id"><span class="mono">#${s.id}</span>${s.file_name ? ` · ${esc(s.file_name)}` : ""}</div>
              <div class="sample-before">${s.before ? esc(s.before) : "<i>No caption</i>"}</div>
              <div class="sample-after">${s.changed ? (s.after ? esc(s.after) : "<i>Caption removed</i>") : "<i>No change</i>"}</div>
            </div>`
            )
            .join("");
      }
      if (page === "captions") {
        previewed = true;
        const r = res.range;
        startBtn.disabled = false;
        startBtn.textContent = `Change captions in ${r.count.toLocaleString()} message${r.count === 1 ? "" : "s"}`;
      }
    } catch (err) {
      samplesEl.innerHTML = "";
      samplesEl.hidden = true;
      fail(err.message);
    } finally {
      previewBtn.classList.remove("is-busy");
    }
  }

  function fail(message) {
    errorEl.textContent = message;
  }

  // ---------- Start ----------

  async function start(e) {
    e.preventDefault();
    errorEl.textContent = "";
    const data = body();
    if (!data.first || !data.last) return fail("Paste both message links first.");
    if (page === "copy" && !data.destinations.length) return fail("Pick at least one channel under To.");
    if (page === "captions" && !previewed) return fail("Preview first, so you can see what changes.");

    startBtn.classList.add("is-busy");
    try {
      const res = await api("POST", page === "copy" ? "/api/jobs/copy" : "/api/jobs/caption", data);
      jobs = [res.job, ...jobs.filter((j) => j._id !== res.job._id)];
      renderJobs();
      toast(page === "copy" ? "Copying started" : "Changing captions");
      form.first.value = "";
      form.last.value = "";
      rangeInfo = null;
      infoEl.hidden = true;
      samplesEl.hidden = true;
      invalidate();
      if (matchMedia("(max-width: 1040px)").matches) $("[data-jobs]").scrollIntoView({ behavior: "smooth" });
      schedulePoll(1500);
    } catch (err) {
      fail(err.message);
    } finally {
      startBtn.classList.remove("is-busy");
    }
  }

  // ---------- Jobs ----------

  const STATUS = {
    queued: "Starting",
    running: "Running",
    paused: "Paused",
    interrupted: "Stopped by restart",
    done: "Done",
    failed: "Stopped with an error",
    cancelled: "Cancelled",
  };
  const active = (j) => j.status === "queued" || j.status === "running";

  function jobCard(j) {
    const total = j.total || 0;
    const processed = (j.done || 0) + (j.skipped || 0) + (j.failed || 0);
    const pct = total ? Math.min(100, Math.round((processed / total) * 100)) : 0;
    const verb = j.kind === "copy" ? "copied" : j.kind === "restore" ? "restored" : "changed";

    let sub;
    if (j.kind === "copy") {
      const names = (j.destinations || []).map((d) => chatLabel(d).name).join(", ");
      sub = `#${j.first_id} → #${j.last_id} · to ${esc(names)}`;
    } else if (j.kind === "restore") {
      sub = `Undo · putting back ${total.toLocaleString()} old caption${total === 1 ? "" : "s"}`;
    } else {
      sub = `#${j.first_id} → #${j.last_id} · ${esc(ruleSummary(j.rules || {}))}`;
    }

    const waitLeft = j.waiting_until ? Math.round((new Date(j.waiting_until) - Date.now()) / 1000) : 0;
    const actions = [];
    if (active(j)) {
      actions.push(["pause", "pause", "Pause"], ["cancel", "x", "Cancel"]);
    } else if (["paused", "interrupted", "failed"].includes(j.status)) {
      actions.push(["resume", "play", "Resume"], ["cancel", "x", "Cancel"]);
    }
    if (j.kind === "caption" && !active(j) && j.done > 0 && !j.undone) actions.push(["undo", "undo", "Undo"]);
    if (!active(j)) actions.push(["hide", "trash", "Remove"]);

    return `<li class="job is-${j.status}" data-job="${j._id}">
      <div class="job-top">
        <strong>${esc(j.chat_title)}</strong>
        <span class="badge">${STATUS[j.status] || j.status}</span>
      </div>
      <div class="job-sub">${sub}</div>
      <div class="tube progress" role="progressbar" aria-valuenow="${pct}" aria-valuemin="0" aria-valuemax="100" aria-label="Progress"><span style="width:${pct}%"></span></div>
      <div class="job-counts">
        <span><b>${(j.done || 0).toLocaleString()}</b> ${verb}</span>
        ${j.skipped ? `<span>${j.skipped.toLocaleString()} skipped</span>` : ""}
        ${j.failed ? `<span class="bad">${j.failed.toLocaleString()} failed</span>` : ""}
        <span class="pct">${pct}%</span>
      </div>
      ${active(j) && waitLeft > 0 ? `<div class="job-note">${icon("clock")}Telegram asked to slow down · continues in ${waitLeft} s</div>` : ""}
      ${j.last_error ? `<div class="job-note bad">${icon("alert")}${esc(j.last_error)}</div>` : ""}
      ${
        j.errors && j.errors.length
          ? `<details class="job-errors"><summary>${j.errors.length} problem${j.errors.length === 1 ? "" : "s"}</summary><ul>${j.errors
              .slice()
              .reverse()
              .map((e) => `<li class="mono">${esc(e)}</li>`)
              .join("")}</ul></details>`
          : ""
      }
      <div class="job-actions">${actions
        .map(([a, ic, label]) => `<button type="button" class="btn btn-ghost" data-job-action="${a}">${icon(ic)}${label}</button>`)
        .join("")}</div>
    </li>`;
  }

  function ruleSummary(r) {
    const parts = [];
    if (r.base === "filename") parts.push("file name as caption");
    if (r.base === "none") parts.push("remove caption");
    if (r.remove_texts && r.remove_texts.length) parts.push(`remove ${r.remove_texts.length} word${r.remove_texts.length === 1 ? "" : "s"}`);
    if (r.regex_find) parts.push("pattern");
    if (r.prefix) parts.push("add before");
    if (r.suffix) parts.push("add after");
    return parts.join(", ") || "no change";
  }

  function renderJobs() {
    const list = $("[data-jobs]");
    if (!jobs.length) {
      list.innerHTML = `<li class="feed-empty">${
        page === "copy"
          ? "No copy jobs yet. Paste two message links to start one."
          : "No caption jobs yet. Paste two links, preview, then apply."
      }</li>`;
      return;
    }
    const openDetails = new Set($$("[data-job] details[open]", list).map((d) => d.closest("[data-job]").dataset.job));
    list.innerHTML = jobs.map(jobCard).join("");
    openDetails.forEach((id) => {
      const d = $(`[data-job="${id}"] details`, list);
      if (d) d.open = true;
    });
  }

  let pollTimer;
  function schedulePoll(ms) {
    clearTimeout(pollTimer);
    pollTimer = setTimeout(pollJobs, ms);
  }

  async function pollJobs() {
    try {
      if (!document.hidden) {
        const data = await api("GET", `/api/jobs?kind=${kind}`);
        jobs = data.jobs;
        renderJobs();
      }
    } catch (_) {}
    schedulePoll(jobs.some(active) ? 2500 : 10000);
  }

  $("[data-jobs]").addEventListener("click", async (e) => {
    const btn = e.target.closest("[data-job-action]");
    if (!btn) return;
    const id = btn.closest("[data-job]").dataset.job;
    const action = btn.dataset.jobAction;
    if (action === "cancel" || action === "undo") {
      if (!btn.classList.contains("btn-danger")) {
        btn.classList.add("btn-danger");
        btn.lastChild.textContent = action === "undo" ? "Undo all?" : "Cancel job?";
        setTimeout(() => btn.isConnected && renderJobs(), 4000);
        return;
      }
    }
    btn.classList.add("is-busy");
    try {
      const res = await api("POST", `/api/jobs/${id}/${action}`);
      if (action === "hide") jobs = jobs.filter((j) => j._id !== id);
      else if (action === "undo") {
        jobs = [res.job, ...jobs];
        toast("Putting the old captions back");
      } else {
        jobs = jobs.map((j) => (j._id === id ? res.job : j));
      }
      renderJobs();
      schedulePoll(1200);
    } catch (err) {
      toast(err.message, { error: true });
      renderJobs();
    }
  });

  // ---------- Wire up ----------

  form.addEventListener("input", (e) => {
    if (e.target.name === "first" || e.target.name === "last") scheduleRange();
    syncRules();
    invalidate();
    saveDraft();
  });
  form.addEventListener("change", () => {
    syncRules();
    invalidate();
    saveDraft();
  });
  form.addEventListener("click", () => setTimeout(saveDraft, 0));
  $$("[data-preset]", form).forEach((b) =>
    b.addEventListener("click", () => {
      const cur = form.regex_find.value;
      const add = b.dataset.preset;
      if (!cur.split("|").includes(add)) form.regex_find.value = cur ? `${cur}|${add}` : add;
      form.regex_find.dispatchEvent(new Event("input", { bubbles: true }));
    })
  );
  previewBtn.addEventListener("click", preview);
  form.addEventListener("submit", start);

  loadDraft();
  syncRules();
  renderJobs();
  pollJobs();
})();
