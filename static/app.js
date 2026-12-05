"use strict";

(() => {
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

  const boot = JSON.parse($("#boot").textContent);
  const state = {
    routes: boot.routes,
    chats: [],
    chatMap: new Map(),
    chatsLoaded: false,
    events: [],
    lastEventId: null,
    filter: "",
    stateFilter: "all",
    editing: null,
  };

  const esc = (value) =>
    String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  const icon = (name, cls = "i") => `<svg class="${cls}"><use href="#i-${name}"/></svg>`;

  // ---------- API ----------

  async function api(method, url, body) {
    const res = await fetch(url, {
      method,
      headers: body ? { "Content-Type": "application/json" } : {},
      body: body ? JSON.stringify(body) : undefined,
      credentials: "same-origin",
    });
    let data = {};
    try {
      data = await res.json();
    } catch (_) {}
    if (res.status === 401) {
      location.href = "/login";
      throw new Error("Signed out");
    }
    if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
    return data;
  }

  // ---------- Toasts ----------

  function toast(message, { error = false, action } = {}) {
    const el = document.createElement("div");
    el.className = "toast" + (error ? " is-error" : "");
    el.innerHTML = `${icon(error ? "alert" : "check")}<span>${esc(message)}</span>`;
    if (action) {
      const btn = document.createElement("button");
      btn.textContent = action.label;
      btn.onclick = () => {
        el.remove();
        action.run();
      };
      el.append(btn);
    }
    $("[data-toasts]").append(el);
    setTimeout(() => el.remove(), error ? 6000 : 3500);
  }

  // ---------- Chats ----------

  function chatInfo(id) {
    const chat = state.chatMap.get(String(id)) || state.chatMap.get(String(id).replace(/^@/, "").toLowerCase());
    if (chat) return chat;
    return { id, title: null, type: "chat", username: null, photo: false, unknown: true };
  }

  function initials(text) {
    const words = String(text).replace(/[^\p{L}\p{N} ]/gu, " ").trim().split(/\s+/);
    return ((words[0] || "?")[0] + (words[1] ? words[1][0] : "")).toUpperCase();
  }

  function avatar(chat) {
    if (chat.photo) {
      return `<span class="avatar"><img src="/api/chats/${encodeURIComponent(chat.id)}/photo" alt="" loading="lazy" onerror="this.remove()"></span>`;
    }
    return `<span class="avatar" aria-hidden="true">${esc(chat.title ? initials(chat.title) : "#")}</span>`;
  }

  function chatLabel(id) {
    const chat = chatInfo(id);
    if (chat.unknown) {
      return { chat, name: state.chatsLoaded ? "Not in your chats" : String(id), sub: state.chatsLoaded ? String(id) : "" };
    }
    return { chat, name: chat.title, sub: chat.username ? "@" + chat.username : String(chat.id) };
  }

  async function loadChats(refresh = false) {
    try {
      const data = await api("GET", "/api/chats" + (refresh ? "?refresh=1" : ""));
      state.chats = data.chats;
      state.chatMap = new Map();
      for (const chat of data.chats) {
        state.chatMap.set(String(chat.id), chat);
        if (chat.username) state.chatMap.set(chat.username.toLowerCase(), chat);
      }
      state.chatsLoaded = true;
      renderRoutes();
      renderFeed();
      pickers.forEach((p) => p.render());
      if (refresh) toast(`Loaded ${data.chats.length} chats`);
    } catch (err) {
      toast(err.message, { error: true });
    }
  }

  // ---------- Time ----------

  function ago(iso) {
    if (!iso) return "";
    const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
    if (s < 45) return "just now";
    if (s < 3600) return `${Math.round(s / 60)} min ago`;
    if (s < 86400) return `${Math.round(s / 3600)} h ago`;
    const d = Math.round(s / 86400);
    return d === 1 ? "yesterday" : `${d} days ago`;
  }

  function clock(iso) {
    const d = new Date(iso);
    const today = new Date().toDateString() === d.toDateString();
    return today
      ? d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })
      : d.toLocaleDateString([], { day: "numeric", month: "short" });
  }

  function delayText(sec) {
    if (!sec) return "Sends right away";
    if (sec % 60 === 0) return `Waits ${sec / 60} min`;
    return `Waits ${sec} s`;
  }

  function captionText(route) {
    const r = route.caption_rules || { base: "caption" };
    if (r.base === "none") return "No caption";
    const edits = [];
    if (r.remove_texts && r.remove_texts.length && r.base !== "filename") edits.push("remove words");
    if (r.regex_find) edits.push("pattern");
    if (r.prefix || r.suffix) edits.push("added text");
    const head = r.base === "filename" ? "File name as caption" : edits.length ? "Edited caption" : "Original caption";
    return edits.length ? `${head} · ${edits.join(", ")}` : head;
  }

  // ---------- Routes ----------

  function station(id) {
    const { chat, name, sub } = chatLabel(id);
    return `<div class="station">${avatar(chat)}<span class="station-name">${esc(name)}${sub ? `<small>${esc(sub)}</small>` : ""}</span></div>`;
  }

  function routeMatches(route) {
    if (state.stateFilter === "on" && !route.enabled) return false;
    if (state.stateFilter === "off" && route.enabled) return false;
    const q = state.filter.trim().toLowerCase();
    if (!q) return true;
    const hay = [route.name, ...route.sources, ...route.destinations]
      .concat([...route.sources, ...route.destinations].map((id) => chatInfo(id).title || ""))
      .join(" ")
      .toLowerCase();
    return hay.includes(q);
  }

  function renderRoutes() {
    const list = $("[data-routes]");
    if (!list) return;
    const on = state.routes.filter((r) => r.enabled).length;
    const off = state.routes.length - on;

    $("[data-count-all]").textContent = state.routes.length || "";
    const who = boot.account.username ? `@${boot.account.username}` : boot.account.name;
    $("[data-summary]").innerHTML = state.routes.length
      ? `<b>${on}</b> running${off ? `, <b>${off}</b> paused` : ""} · copying as ${esc(who)}`
      : `Copying as ${esc(who)}`;
    $("[data-toolbar]").hidden = state.routes.length < 4;

    if (!state.routes.length) {
      list.innerHTML = `
        <div class="empty">
          <div class="tube" aria-hidden="true"></div>
          <h2>No routes yet</h2>
          <p>A route watches the channels you pick and copies every new video and file into other channels.</p>
          <button type="button" class="btn btn-primary" data-new-route>${icon("plus")}Make the first route</button>
        </div>`;
      return;
    }

    const shown = state.routes.filter(routeMatches);
    if (!shown.length) {
      list.innerHTML = `<div class="empty"><h2>No matching routes</h2><p>Nothing matches “${esc(state.filter)}”. Try a channel name or clear the filter.</p></div>`;
      return;
    }

    list.innerHTML = shown
      .map((route) => {
        const stats = route.stats || {};
        const sent = stats.sent || 0;
        const failedLast = stats.last_error_at && (!stats.last_sent_at || stats.last_error_at > stats.last_sent_at);
        return `
        <article class="route ${route.enabled ? "" : "is-off"}" data-route="${route._id}">
          <div class="route-head">
            <button type="button" class="switch" role="switch" aria-checked="${route.enabled}" aria-label="${route.enabled ? "Pause" : "Start"} ${esc(route.name)}" data-toggle></button>
            <div class="route-title">
              <h2>${esc(route.name)}</h2>
              <div class="route-meta">
                <span class="sent">${sent ? `<b>${sent.toLocaleString()}</b> sent${stats.last_sent_at ? ` · last ${ago(stats.last_sent_at)}` : ""}` : route.enabled ? "Waiting for the first file" : "Paused"}</span>
                <span class="tag">${icon("clock")}${delayText(route.delay_seconds)}</span>
                <span class="tag">${icon("caption")}${esc(captionText(route))}</span>
              </div>
            </div>
            <div class="route-actions">
              <button type="button" class="btn btn-ghost" data-edit aria-label="Edit ${esc(route.name)}">${icon("edit")}<span class="btn-label">Edit</span></button>
              <button type="button" class="btn btn-ghost btn-icon" data-duplicate aria-label="Duplicate ${esc(route.name)}" title="Duplicate">${icon("copy")}</button>
              <button type="button" class="btn btn-ghost btn-icon" data-delete aria-label="Delete ${esc(route.name)}" title="Delete">${icon("trash")}</button>
            </div>
          </div>
          <div class="tube-row">
            <div class="stations">${route.sources.map(station).join("")}</div>
            <div class="tube" aria-hidden="true"><span class="capsule"></span></div>
            <div class="stations">${route.destinations.map(station).join("")}</div>
          </div>
          ${failedLast ? `<div class="route-error">${icon("alert")}<span>Last copy failed ${ago(stats.last_error_at)}: ${esc(stats.last_error || "unknown error")}</span></div>` : ""}
        </article>`;
      })
      .join("");
  }

  function replaceRoute(route) {
    const i = state.routes.findIndex((r) => r._id === route._id);
    if (i === -1) state.routes.push(route);
    else state.routes[i] = route;
    renderRoutes();
  }

  // Route list actions
  document.addEventListener("click", async (event) => {
    if (event.target.closest("[data-new-route]")) return openDrawer(null);

    const card = event.target.closest("[data-route]");
    if (!card) return;
    const route = state.routes.find((r) => r._id === card.dataset.route);
    if (!route) return;

    if (event.target.closest("[data-toggle]")) {
      const sw = $("[data-toggle]", card);
      sw.setAttribute("aria-checked", String(!route.enabled));
      try {
        const data = await api("POST", `/api/routes/${route._id}/toggle`);
        replaceRoute(data.route);
        toast(`${data.route.name} ${data.route.enabled ? "is running" : "is paused"}`);
      } catch (err) {
        sw.setAttribute("aria-checked", String(route.enabled));
        toast(err.message, { error: true });
      }
    } else if (event.target.closest("[data-edit]")) {
      openDrawer(route);
    } else if (event.target.closest("[data-duplicate]")) {
      openDrawer({ ...route, _id: null, name: `${route.name} copy`, destinations: [] }, true);
    } else if (event.target.closest("[data-delete]")) {
      const btn = event.target.closest("[data-delete]");
      if (!btn.classList.contains("btn-danger")) {
        btn.classList.add("btn-danger");
        btn.classList.remove("btn-icon");
        btn.innerHTML = "Delete?";
        setTimeout(() => {
          if (btn.isConnected) {
            btn.classList.remove("btn-danger");
            btn.classList.add("btn-icon");
            btn.innerHTML = icon("trash");
          }
        }, 4000);
        return;
      }
      try {
        await api("DELETE", `/api/routes/${route._id}`);
        state.routes = state.routes.filter((r) => r._id !== route._id);
        renderRoutes();
        toast(`Deleted ${route.name}`, {
          action: { label: "Undo", run: () => saveRoute(null, stripRoute(route)) },
        });
      } catch (err) {
        toast(err.message, { error: true });
      }
    }
  });

  $("[data-filter]")?.addEventListener("input", (e) => {
    state.filter = e.target.value;
    renderRoutes();
  });

  $$("[data-state-filter]").forEach((btn) =>
    btn.addEventListener("click", () => {
      state.stateFilter = btn.dataset.stateFilter;
      $$("[data-state-filter]").forEach((b) => b.setAttribute("aria-pressed", String(b === btn)));
      renderRoutes();
    })
  );

  // ---------- Chat picker ----------

  class Picker {
    constructor(root, key, other) {
      this.root = root;
      this.key = key;
      this.other = other;
      this.values = [];
      this.query = "";
      this.open = false;
      this.active = 0;
      this.items = [];
      const label = root.getAttribute("aria-labelledby");
      root.className = "picker";
      root.innerHTML = `
        <div class="picker-control">
          <input type="text" role="combobox" aria-expanded="false" aria-autocomplete="list" aria-labelledby="${label}"
            aria-controls="opts-${key}" placeholder="Search your channels…" autocomplete="off" spellcheck="false" />
        </div>
        <ul class="options" id="opts-${key}" role="listbox" hidden></ul>`;
      this.control = $(".picker-control", root);
      this.input = $("input", root);
      this.list = $(".options", root);

      this.input.addEventListener("focus", () => this.show());
      this.input.addEventListener("input", () => {
        this.query = this.input.value;
        this.active = 0;
        this.show();
      });
      this.input.addEventListener("keydown", (e) => this.onKey(e));
      this.root.addEventListener("focusout", (e) => {
        if (!this.root.contains(e.relatedTarget)) setTimeout(() => this.hide(), 120);
      });
      this.list.addEventListener("mousedown", (e) => e.preventDefault());
      this.list.addEventListener("click", (e) => {
        const li = e.target.closest("[data-index]");
        if (li) this.choose(Number(li.dataset.index));
      });
      this.control.addEventListener("click", (e) => {
        const rm = e.target.closest("[data-remove]");
        if (rm) {
          this.values.splice(Number(rm.dataset.remove), 1);
          this.renderChips();
          this.input.focus();
        } else if (e.target === this.control) {
          this.input.focus();
        }
      });
    }

    set(values) {
      this.values = values.map(String);
      this.query = "";
      this.input.value = "";
      this.renderChips();
      this.hide();
    }

    show() {
      this.open = true;
      this.render();
    }

    hide() {
      this.open = false;
      this.list.hidden = true;
      this.input.setAttribute("aria-expanded", "false");
    }

    has(id) {
      return this.values.includes(String(id));
    }

    computeItems() {
      const q = this.query.trim().toLowerCase().replace(/^@/, "");
      const items = [];
      const preferred = this.key === "sources" ? ["channel", "group", "bot"] : ["channel", "group"];
      let pool = state.chats.filter((c) => !this.has(c.id));
      if (q) {
        pool = pool.filter(
          (c) =>
            c.title.toLowerCase().includes(q) ||
            (c.username && c.username.toLowerCase().includes(q)) ||
            String(c.id).includes(q)
        );
      } else {
        pool = pool.filter((c) => preferred.includes(c.type));
      }
      for (const chat of pool.slice(0, 60)) {
        items.push({ chat, disabled: this.other().has(chat.id) });
      }
      const raw = this.query.trim();
      const looksId = /^-?\d{5,}$/.test(raw) || /^@?[A-Za-z][A-Za-z0-9_]{3,}$/.test(raw);
      if (looksId && !state.chatMap.has(raw) && !state.chatMap.has(raw.replace(/^@/, "").toLowerCase())) {
        items.push({ raw: /^-?\d+$/.test(raw) ? raw : "@" + raw.replace(/^@/, "") });
      }
      return items;
    }

    render() {
      this.renderChips();
      if (!this.open) return;
      this.items = this.computeItems();
      if (this.active >= this.items.length) this.active = Math.max(0, this.items.length - 1);

      let html = "";
      if (!state.chatsLoaded) {
        html = `<li class="options-note">Loading your chats from Telegram…</li>`;
      } else if (!this.items.length) {
        html = `<li class="options-note">${this.query ? `No chat matches “${esc(this.query)}”. Paste a chat ID (-100…) or @username to use it anyway.` : "Everything is already picked."}</li>`;
      } else {
        html = this.items
          .map((item, i) => {
            const sel = i === this.active ? "true" : "false";
            if (item.raw) {
              return `<li class="option" role="option" id="opt-${this.key}-${i}" aria-selected="${sel}" data-index="${i}">
                <span class="avatar">#</span><span class="option-text"><div>Use “${esc(item.raw)}”</div><small>Not in your chat list</small></span></li>`;
            }
            const c = item.chat;
            return `<li class="option" role="option" id="opt-${this.key}-${i}" aria-selected="${sel}" aria-disabled="${item.disabled}" data-index="${i}">
              ${avatar(c)}
              <span class="option-text"><div>${esc(c.title)}</div><small>${esc(c.username ? "@" + c.username + " · " : "")}${c.id}</small></span>
              ${item.disabled ? `<span class="type">${this.key === "sources" ? "in To" : "in From"}</span>` : `<span class="type ${c.type}">${c.type}</span>`}
            </li>`;
          })
          .join("");
      }
      this.list.innerHTML = html;
      this.list.hidden = false;
      this.input.setAttribute("aria-expanded", "true");
      const activeEl = $(`#opt-${this.key}-${this.active}`, this.list);
      if (activeEl) {
        this.input.setAttribute("aria-activedescendant", activeEl.id);
        activeEl.scrollIntoView({ block: "nearest" });
      }
    }

    renderChips() {
      $$(".chip", this.control).forEach((el) => el.remove());
      const html = this.values
        .map((id, i) => {
          const { chat } = chatLabel(id);
          const name = chat.unknown ? String(id) : chat.title;
          return `<span class="chip">${avatar(chat)}<span title="${esc(id)}">${esc(name)}</span>
            <button type="button" data-remove="${i}" aria-label="Remove ${esc(name)}">${icon("x", "")}</button></span>`;
        })
        .join("");
      this.input.insertAdjacentHTML("beforebegin", html);
      this.input.placeholder = this.values.length ? "Add another…" : "Search your channels…";
    }

    choose(index) {
      const item = this.items[index];
      if (!item || item.disabled) return;
      this.values.push(String(item.raw || item.chat.id));
      this.query = "";
      this.input.value = "";
      this.active = 0;
      this.render();
      this.input.focus();
    }

    onKey(e) {
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        if (!this.open) return this.show();
        const n = this.items.length;
        if (!n) return;
        this.active = (this.active + (e.key === "ArrowDown" ? 1 : -1) + n) % n;
        this.render();
      } else if (e.key === "Enter") {
        e.preventDefault();
        if (this.open && this.items.length) this.choose(this.active);
      } else if (e.key === "Backspace" && !this.input.value && this.values.length) {
        this.values.pop();
        this.render();
      } else if (e.key === "Escape" && this.open) {
        e.preventDefault();
        e.stopPropagation();
        this.hide();
      }
    }
  }

  const pickers = [];
  const sourcesPicker = new Picker($('[data-picker="sources"]'), "sources", () => destinationsPicker);
  const destinationsPicker = new Picker($('[data-picker="destinations"]'), "destinations", () => sourcesPicker);
  pickers.push(sourcesPicker, destinationsPicker);

  // ---------- Drawer ----------

  const drawer = $("[data-drawer]");
  const form = $("[data-route-form]");
  const formError = $("[data-form-error]");
  const saveBtn = $("[data-save]");

  function stripRoute(route) {
    return {
      name: route.name,
      sources: route.sources,
      destinations: route.destinations,
      delay_seconds: route.delay_seconds || 0,
      rules: route.caption_rules || { base: "caption" },
    };
  }

  // Caption rules <-> form (same fields as the Captions page)
  function readRules() {
    return {
      base: form.querySelector("[name=base]:checked").value,
      remove_texts: splitTexts(form.remove_texts.value),
      regex_find: form.regex_find.value,
      regex_replace: form.regex_replace.value,
      regex_ignore_case: form.regex_ignore_case.checked,
      prefix: form.prefix.value,
      suffix: form.suffix.value,
      clean_filename: form.clean_filename.checked,
      keep_extension: form.keep_extension.checked,
    };
  }

  function fillRules(r = {}) {
    const base = form.querySelector(`[name=base][value="${r.base || "caption"}"]`);
    (base || form.querySelector("[name=base]")).checked = true;
    form.remove_texts.value = (r.remove_texts || []).join(", ");
    form.regex_find.value = r.regex_find || "";
    form.regex_replace.value = r.regex_replace || "";
    form.regex_ignore_case.checked = r.regex_ignore_case !== false;
    form.prefix.value = r.prefix || "";
    form.suffix.value = r.suffix || "";
    form.clean_filename.checked = r.base === "filename" ? !!r.clean_filename : true;
    form.keep_extension.checked = !!r.keep_extension;
  }

  function openDrawer(route, duplicate = false) {
    state.editing = route && route._id ? route._id : null;
    const r = route || { name: "", sources: [], destinations: [], delay_seconds: 0 };
    $("[data-drawer-title]").textContent = state.editing ? "Edit route" : duplicate ? "Duplicate route" : "New route";
    saveBtn.textContent = state.editing ? "Save changes" : "Create route";
    form.name.value = r.name || "";
    form.delay_seconds.value = r.delay_seconds || 0;
    fillRules(r.caption_rules || { base: "caption" });
    sourcesPicker.set(r.sources || []);
    destinationsPicker.set(r.destinations || []);
    formError.textContent = "";
    syncForm();
    drawer.showModal();
    if (duplicate) destinationsPicker.input.focus();
    else if (!state.editing) form.name.focus();
    if (!state.chatsLoaded) loadChats();
  }

  function syncForm() {
    const base = form.querySelector("[name=base]:checked").value;
    $("[data-rules-panel]", form).hidden = base === "none";
    $("[data-only-filename]", form).hidden = base !== "filename";
    const d = Number(form.delay_seconds.value) || 0;
    $$("[data-delay]").forEach((b) => b.setAttribute("aria-pressed", String(Number(b.dataset.delay) === d)));
    preview();
  }

  let previewTimer;
  function preview() {
    clearTimeout(previewTimer);
    previewTimer = setTimeout(async () => {
      try {
        const data = await api("POST", "/api/caption-preview", {
          filename: $("#f-sample").value,
          caption: $("#f-sample-caption").value,
          rules: readRules(),
        });
        const out = $("[data-preview]");
        out.textContent = data.caption || "(no caption)";
        out.classList.toggle("is-same", !data.changed);
        formError.textContent = "";
      } catch (err) {
        formError.textContent = err.message;
      }
    }, 150);
  }

  const splitTexts = (v) => v.split(",").map((s) => s.trim()).filter(Boolean);

  form.addEventListener("input", syncForm);
  form.addEventListener("change", syncForm);
  $$("[data-delay]").forEach((b) =>
    b.addEventListener("click", () => {
      form.delay_seconds.value = b.dataset.delay;
      syncForm();
    })
  );
  $$("[data-preset]", form).forEach((b) =>
    b.addEventListener("click", () => {
      const cur = form.regex_find.value;
      const add = b.dataset.preset;
      if (!cur.split("|").includes(add)) form.regex_find.value = cur ? `${cur}|${add}` : add;
      syncForm();
    })
  );
  $("[data-close]").addEventListener("click", () => drawer.close());
  drawer.addEventListener("click", (e) => {
    if (e.target === drawer) drawer.close();
  });

  async function saveRoute(id, body) {
    const data = id ? await api("PUT", `/api/routes/${id}`, body) : await api("POST", "/api/routes", body);
    replaceRoute(data.route);
    return data.route;
  }

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const body = {
      name: form.name.value.trim(),
      sources: sourcesPicker.values,
      destinations: destinationsPicker.values,
      delay_seconds: Math.max(0, parseInt(form.delay_seconds.value, 10) || 0),
      rules: readRules(),
    };
    if (!body.name) return fail("Give the route a name.", form.name);
    if (!body.sources.length) return fail("Pick at least one channel under From.", sourcesPicker.input);
    if (!body.destinations.length) return fail("Pick at least one channel under To.", destinationsPicker.input);

    saveBtn.classList.add("is-busy");
    try {
      const route = await saveRoute(state.editing, body);
      drawer.close();
      toast(state.editing ? `Saved ${route.name}` : `${route.name} is running`);
    } catch (err) {
      fail(err.message);
    } finally {
      saveBtn.classList.remove("is-busy");
    }
  });

  function fail(message, focusEl) {
    formError.textContent = message;
    if (focusEl) focusEl.focus();
  }

  // ---------- Activity ----------

  function renderFeed(freshIds = new Set()) {
    const feed = $("[data-feed]");
    if (!feed) return;
    if (!state.events.length) {
      feed.innerHTML = `<li class="feed-empty">Nothing copied yet. When a new video or file lands in a From channel, it shows up here.</li>`;
      return;
    }
    feed.innerHTML = state.events
      .map((e) => {
        const dest = chatLabel(e.destination).name;
        return `<li class="event ${e.ok ? "" : "is-fail"} ${freshIds.has(e._id) ? "fresh" : ""}">
          ${icon(e.ok ? "check" : "alert", "i event-icon")}
          <span class="event-file" title="${esc(e.file_name || "")}">${esc(e.file_name || `Message ${e.message_id}`)}</span>
          <time class="event-time" datetime="${e.at}" title="${new Date(e.at).toLocaleString()}">${clock(e.at)}</time>
          <span class="event-route"><b>${esc(e.route_name)}</b> → ${esc(dest)}</span>
          ${e.ok ? "" : `<span class="event-error">${esc(e.error || "Failed")}</span>`}
        </li>`;
      })
      .join("");
  }

  function launchCapsule(routeId, ok) {
    const cap = $(`[data-route="${routeId}"] .capsule`);
    if (!cap) return;
    cap.classList.remove("go", "fail");
    void cap.offsetWidth;
    cap.classList.toggle("fail", !ok);
    cap.classList.add("go");
  }

  async function pollActivity() {
    try {
      const data = await api("GET", "/api/activity");
      const firstLoad = state.lastEventId === null;
      const fresh = [];
      for (const e of data.events) {
        if (e._id === state.lastEventId) break;
        fresh.push(e);
      }
      state.events = data.events;
      state.lastEventId = data.events[0]?._id || "";

      let statsChanged = false;
      for (const route of state.routes) {
        const s = data.stats[route._id];
        if (s && JSON.stringify(s) !== JSON.stringify(route.stats || {})) {
          route.stats = s;
          statsChanged = true;
        }
      }
      if (statsChanged) renderRoutes();

      if (!firstLoad && fresh.length) {
        renderFeed(new Set(fresh.map((e) => e._id)));
        const seen = new Set();
        for (const e of fresh) {
          if (seen.has(e.route_id)) continue;
          seen.add(e.route_id);
          launchCapsule(e.route_id, e.ok);
        }
      } else if (firstLoad) {
        renderFeed();
      }
    } catch (_) {}
  }

  // ---------- Views, keys, boot ----------

  $$("[data-view-btn]").forEach((btn) =>
    btn.addEventListener("click", () => {
      document.body.dataset.view = btn.dataset.viewBtn;
      $$("[data-view-btn]").forEach((b) => b.setAttribute("aria-pressed", String(b === btn)));
      window.scrollTo(0, 0);
    })
  );

  document.addEventListener("keydown", (e) => {
    if (boot.page === "routes" && e.key.toLowerCase() === "n" && !e.metaKey && !e.ctrlKey && !e.altKey && !drawer.open && !/INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName)) {
      e.preventDefault();
      openDrawer(null);
    }
  });

  $("[data-account-name]").textContent = boot.account.name || "Telegram account";

  window.HR = { $, $$, api, toast, esc, icon, avatar, chatLabel, chatInfo, state, Picker, pickers, ago, clock, boot };

  renderRoutes();
  renderFeed();
  loadChats();
  if (boot.page !== "routes") return;
  if (location.hash === "#new") {
    history.replaceState(null, "", location.pathname);
    openDrawer(null);
  }
  pollActivity();
  setInterval(() => {
    if (!document.hidden) pollActivity();
  }, 8000);
  setInterval(() => {
    if (!document.hidden && !drawer.open) renderRoutes();
  }, 60000);
})();
