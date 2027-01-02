"use strict";
// matrix-node page. No libraries. Text from the server always goes in with textContent, never as HTML.

// ---------- tiny helpers ----------

function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "class") el.className = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) {
    if (kid === null || kid === undefined || kid === false) continue;
    el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  return el;
}

// Pages talk to the chosen server: /api/users becomes /api/s/<server>/users. A few calls belong to the panel itself.
const GLOBAL_API = ["/api/login", "/api/me", "/api/logout", "/api/servers", "/api/password", "/api/certs"];

async function api(method, path, body) {
  if (state.cur && path.startsWith("/api/") && !path.startsWith("/api/manage/") && !GLOBAL_API.includes(path.split("?")[0])) path = `/api/s/${encodeURIComponent(state.cur)}/${path.slice(5)}`;
  const opts = { method, headers: { "X-Panel": "1" }, credentials: "same-origin" };
  if (body !== undefined) { opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body); }
  const r = await fetch(path, opts);
  let data = {};
  try { data = await r.json(); } catch (_) { /* empty */ }
  if (r.status === 401 && path !== "/api/login") { state.me = null; render(); throw new Error(data.error || "Please sign in."); }
  if (!r.ok) throw new Error(data.error || `Error ${r.status}`);
  return data;
}

function toast(text, bad) {
  const t = h("div", { class: "toast" + (bad ? " bad" : ""), role: "status" }, text);
  document.body.append(t);
  setTimeout(() => t.remove(), bad ? 7000 : 3500);
}

const fmt = {
  num: (n) => (n === null || n === undefined) ? "—" : Number(n).toLocaleString(),
  bytes(n) {
    if (n === null || n === undefined) return "—";
    const u = ["B", "KB", "MB", "GB", "TB"]; let i = 0; n = Number(n);
    while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
    return `${n.toFixed(i ? 1 : 0)} ${u[i]}`;
  },
  date: (ms) => ms ? new Date(ms).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) : "—",
  day: (ms) => ms ? new Date(ms).toLocaleDateString([], { dateStyle: "medium" }) : "—",
  ago(ms) {
    if (!ms) return "never";
    const s = (Date.now() - ms) / 1000;
    if (s < 90) return "just now";
    if (s < 3600) return `${Math.round(s / 60)} min ago`;
    if (s < 86400) return `${Math.round(s / 3600)} h ago`;
    if (s < 86400 * 45) return `${Math.round(s / 86400)} days ago`;
    return fmt.day(ms);
  },
  duration(sec) {
    if (sec === null || sec === undefined) return "—";
    if (sec < 60) return `${sec} s`;
    const m = Math.floor(sec / 60);
    if (m < 60) return `${m} min`;
    return `${Math.floor(m / 60)} h ${m % 60} min`;
  },
};

function svgImg(svg, alt) {
  return h("img", { class: "qr", alt, src: "data:image/svg+xml;base64," + btoa(unescape(encodeURIComponent(svg))) });
}

function tag(text, kind) { return h("span", { class: "tag" + (kind ? " " + kind : "") }, text); }

function table(headers, rows) {
  return h("div", { class: "table-wrap" },
    h("table", {}, h("thead", {}, h("tr", {}, headers.map((x) => h("th", {}, x)))), h("tbody", {}, rows)));
}

// A confirmation dialog. `typed` asks the admin to type a word to confirm dangerous actions: the button stays off
// until it matches exactly. `noPaste` makes them type it out (removing a server). `more` adds elements under the text.
function confirmBox({ title, text, ok = "OK", danger = false, typed = null, input = null, noPaste = false, more = null }) {
  return new Promise((resolve) => {
    let done = false;
    const finish = (v) => { if (!done) { done = true; resolve(v); } };
    const field = (typed || input) ? h("input", {
      placeholder: typed ? "" : input.placeholder || "", "aria-label": typed ? `Type ${typed}` : (input.label || "Value"),
      autocomplete: "off", autocapitalize: "off", spellcheck: "false",
    }) : null;
    const okBtn = h("button", {
      class: danger ? "danger" : "primary", disabled: !!typed,
      onclick: () => {
        if (typed && field.value.trim() !== typed) { field.focus(); return; }
        const v = field ? field.value.trim() : true;
        d.close(); finish(v);
      },
    }, ok);
    if (typed) {
      field.addEventListener("input", () => { okBtn.disabled = field.value.trim() !== typed; });
      if (noPaste) for (const ev of ["paste", "drop"]) field.addEventListener(ev, (e) => { e.preventDefault(); toast("Type it out, please: pasting is off here.", true); });
    }
    const d = h("dialog", {},
      h("h2", {}, title),
      text ? h("p", {}, text) : null,
      more,
      typed ? h("label", {}, "Type ", h("b", { class: "mono" }, typed), " to confirm") : input ? h("label", {}, input.label) : null,
      field,
      h("div", { class: "dialog-buttons" },
        h("button", { onclick: () => { d.close(); finish(null); } }, "Cancel"),
        okBtn));
    d.addEventListener("close", () => { finish(null); setTimeout(() => d.remove(), 50); });
    document.body.append(d);
    d.showModal();
    if (field) field.focus();
  });
}

function showSecret(title, lines) {
  const d = h("dialog", {}, h("h2", {}, title), lines.map((l) => h("p", { class: l.mono ? "mono" : "" }, l.text)),
    h("div", { class: "dialog-buttons" }, h("button", { class: "primary", onclick: () => d.close() }, "Done")));
  d.addEventListener("close", () => d.remove());
  document.body.append(d);
  d.showModal();
}

// ---------- state and routing ----------

const state = { me: null, server: "", servers: [], cur: null, home: null, signIn: "matrix", manage: false };

const serverName = (id) => (state.servers.find((x) => x.id === id) || {}).server_name || "";

/** A link inside the chosen server: link("user", "@a:b") -> #/alpha/user/%40a%3Ab */
function link(page, arg) {
  return `#/${encodeURIComponent(state.cur || "")}/${page}` + (arg ? "/" + encodeURIComponent(arg) : "");
}

const PAGES = [
  ["overview", "Overview"], ["signup", "Sign-up & invites"], ["users", "Users"], ["rooms", "Rooms"],
  ["reports", "Reports"], ["announce", "Announcements"], ["media", "Media"], ["calls", "Calls"], null,
  ["tracking", "User tracking"], ["versions", "Specs & versions"], ["federation", "Federation"], ["activity", "Activity log"],
];

const SHARED_PAGES = ["all", "servers", "certs", "password"];
let navScroll = 0;   // the menu is rebuilt on every page: keep its place
let focusPicker = false;   // ... and the keyboard focus, after choosing a server

function route() {
  let parts = location.hash.replace(/^#\/?/, "").split("?")[0].split("/").filter((x, i) => x || i === 0);
  if (parts[0] === "all") return { page: "all", arg: null };
  if (parts[0] === "servers") return { page: "servers", arg: parts[1] ? decodeURIComponent(parts[1]) : null };
  if (parts[0] === "certs") return { page: "certs", arg: null };
  const sid = decodeURIComponent(parts[0] || "");
  if (state.servers.some((x) => x.id === sid)) { state.cur = sid; parts = parts.slice(1); }
  const [page, ...rest] = parts;
  return { page: page || "overview", arg: rest.length ? decodeURIComponent(rest.join("/")) : null };
}

window.addEventListener("hashchange", () => render());

async function start() {
  await loadMe();
  render();
}

async function loadMe() {
  try {
    const me = await api("GET", "/api/me");
    state.me = me.user_id; state.servers = me.servers || []; state.home = me.home || null; state.signIn = me.sign_in || "matrix"; state.manage = !!me.manage;
    if (!state.cur || !state.servers.some((x) => x.id === state.cur)) state.cur = me.home || (state.servers[0] || {}).id || null;
  } catch (_) { state.me = null; }
}

function render() {
  const app = document.getElementById("app");
  app.replaceChildren();
  if (!state.me) { app.append(loginView()); return; }
  const { page, arg } = route();
  state.server = serverName(state.cur);
  const shared = SHARED_PAGES.includes(page);   // about the panel or every server, not one of them
  const many = state.servers.length > 1;
  const main = h("main", {}, h("p", { class: "loading" }, "Loading…"));
  const item = (href, label, on) => h("a", { href, class: on ? "on" : null, "aria-current": on ? "page" : null }, label);
  const section = (title, ...kids) => h("div", { class: "section", role: "group", "aria-label": title }, h("div", { class: "head", "aria-hidden": "true" }, title), kids.flat());
  // The top bar says what the pages are about: one server, or all of them. Choosing another server keeps the same page.
  const samePage = PAGES.some((p) => p && p[0] === page) ? page : page === "user" ? "users" : "overview";
  const picker = many ? h("select", {
    id: "server-pick",
    onchange: (e) => { focusPicker = true; location.hash = e.target.value ? `#/${encodeURIComponent(e.target.value)}/${samePage}` : "#/all"; },
  }, h("option", { value: "", selected: shared }, "All servers"),
    state.servers.map((x) => h("option", { value: x.id, selected: !shared && x.id === state.cur }, x.server_name))) : null;
  const menu = h("button", { class: "menu", "aria-expanded": "false", "aria-controls": "menu", onclick: () => menu.setAttribute("aria-expanded", String(nav.classList.toggle("show"))) }, "Menu");
  const top = h("header", { class: "topbar" },
    h("div", { class: "brand" }, "Matrix panel"),
    h("div", { class: "scope" }, many ? [h("label", { for: "server-pick" }, "Server"), picker] : [h("span", { class: "muted" }, "Server"), h("b", {}, state.server)]),
    menu);
  const nav = h("nav", { id: "menu", "aria-label": "Menu" },
    section("All servers",
      many ? item("#/all", "Summary", page === "all") : null,
      state.manage ? item("#/servers", "Add or remove servers", page === "servers") : null,
      item("#/certs", "Certificates", page === "certs")),
    shared && many ? null : section(state.server, PAGES.map((p) => p ? item(link(p[0]), p[1], !shared && p[0] === (page === "user" ? "users" : page)) : h("div", { class: "sep" }))),
    section("Your account",
      h("div", { class: "me" }, "Signed in as " + state.me),
      state.signIn === "operator" ? item(link("password"), "Change password", page === "password") : null,
      h("a", { href: "#", onclick: async (e) => { e.preventDefault(); try { await api("POST", "/api/logout"); } catch (_) { } state.me = null; render(); } }, "Sign out")));
  app.append(top, h("div", { class: "layout" }, nav, main));
  nav.scrollTop = navScroll;
  nav.addEventListener("scroll", () => { navScroll = nav.scrollTop; });
  if (focusPicker && picker) picker.focus();
  focusPicker = false;
  const view = VIEWS[page] || VIEWS.overview;
  Promise.resolve(view(arg)).then((el) => main.replaceChildren(el)).catch((e) => main.replaceChildren(h("div", { class: "notice bad" }, e.message)));
}

function loginView() {
  const operator = state.signIn === "operator";
  const server = !operator && state.servers.length > 1 ? h("select", { id: "srv" }, state.servers.map((x) => h("option", { value: x.id }, x.server_name))) : null;
  const user = h("input", { id: "u", autocomplete: "username", required: true });
  const pass = h("input", { id: "p", type: "password", autocomplete: "current-password", required: true });
  const err = h("div", {});
  const btn = h("button", { class: "primary", type: "submit" }, "Sign in");
  const form = h("form", {
    class: "box login",
    onsubmit: async (e) => {
      e.preventDefault(); btn.disabled = true; err.replaceChildren();
      try {
        const r = await api("POST", "/api/login", { user: user.value, password: pass.value, server: server ? server.value : undefined });
        pass.value = ""; state.me = r.user_id; state.cur = r.home || state.cur;
        await loadMe();
        location.hash = state.servers.length > 1 ? "#/all" : link("overview");
        render();
      } catch (ex) { err.replaceChildren(h("div", { class: "notice bad" }, ex.message)); btn.disabled = false; }
    },
  },
    h("h1", {}, "Matrix panel"),
    h("p", { class: "muted" }, operator
      ? (state.servers.length > 1 ? "Sign in with the panel's operator account. It manages every server on this node." : "Sign in with the panel's operator account.")
      : state.servers.length > 1 ? "Sign in with an operator account. It manages every server on this node." : "Sign in with a Matrix server admin account."),
    err,
    server ? [h("label", { for: "srv" }, "Account on"), server] : null,
    h("label", { for: "u" }, "Username"), user,
    h("label", { for: "p" }, "Password"), pass,
    btn);
  setTimeout(() => user.focus(), 0);
  return form;
}

// ---------- views ----------

const VIEWS = {};

// A random password like mx.py's: 40 characters, with upper and lower case letters, digits and symbols.
function randomPassword(len = 40) {
  const sets = ["ABCDEFGHJKLMNPQRSTUVWXYZ", "abcdefghijkmnopqrstuvwxyz", "23456789", "!#$%&*+-=?@^_~"];
  const all = sets.join("");
  const pick = (s) => { const b = new Uint32Array(1); const lim = 2 ** 32 - (2 ** 32 % s.length);
    do crypto.getRandomValues(b); while (b[0] >= lim); return s[b[0] % s.length]; };
  for (;;) {
    const pw = Array.from({ length: len }, () => pick(all)).join("");
    if (sets.every((s) => [...pw].some((c) => s.includes(c)))) return pw;
  }
}

VIEWS.password = () => {
  if (state.signIn !== "operator") return h("div", { class: "notice" }, "Only the panel's operator account has a password here.");
  const field = (id, label, auto) => [h("label", { for: id }, label), h("input", { id, type: "password", autocomplete: auto, required: true })];
  const [lc, cur] = field("pw-cur", "Current password", "current-password");
  const [ln, nw] = field("pw-new", "New password (16 or more characters)", "new-password");
  const [lr, rep] = field("pw-rep", "New password again", "new-password");
  const show = h("input", { type: "checkbox", id: "pw-show", onchange: () => { for (const f of [nw, rep]) f.type = show.checked ? "text" : "password"; } });
  const err = h("div", {});
  const btn = h("button", { class: "primary", type: "submit" }, "Change password");
  const suggest = h("button", { type: "button", onclick: () => { nw.value = rep.value = randomPassword(); show.checked = true; for (const f of [nw, rep]) f.type = "text"; nw.select(); } }, "Make a random one");
  return h("div", {},
    h("h1", {}, "Change password"),
    h("p", { class: "muted" }, `The password for ${state.me}, the panel's operator account. It works at the next sign-in; every other place you're signed in is signed out. Keep it in a password manager: the server no longer holds a copy once you change it here (mx.py operator new on the server makes a new one if you lose it).`),
    h("form", {
      class: "box",
      onsubmit: async (e) => {
        e.preventDefault(); err.replaceChildren();
        if (nw.value !== rep.value) { err.append(h("div", { class: "notice bad" }, "The two new passwords differ.")); return; }
        btn.disabled = true;
        try {
          const r = await api("POST", "/api/password", { current: cur.value, new: nw.value, repeat: rep.value });
          cur.value = nw.value = rep.value = "";
          toast("Password changed" + (r.signed_out ? `; signed out ${r.signed_out} other session(s)` : ""));
        } catch (ex) { err.append(h("div", { class: "notice bad" }, ex.message)); }
        btn.disabled = false;
      },
    }, err, lc, cur, ln, nw, lr, rep,
      h("label", { for: "pw-show", class: "check" }, show, " Show the new password"),
      h("div", { class: "dialog-buttons" }, suggest, btn)));
};

VIEWS.all = async () => {
  const r = await api("GET", "/api/servers");
  const ruleText = { invite: "Invite only", open: "Open to anyone!", off: "Sign-up off", unknown: "?" };
  return h("div", {},
    h("h1", {}, "All servers"),
    h("p", { class: "muted" }, "Every Matrix server in this panel. Pick one to manage it; each keeps its own users, invites and records."),
    h("table", {},
      h("thead", {}, h("tr", {}, ["Server", "People", "Rooms", "Sign-up", "Valid invites", "Synapse", "Health"].map((x) => h("th", {}, x)))),
      h("tbody", {}, r.servers.map((x) => h("tr", { class: "click", onclick: () => { state.cur = x.id; location.hash = link("overview"); } },
        h("td", {}, h("b", {}, x.server_name)),
        h("td", {}, x.ok ? fmt.num(x.users) : "—"),
        h("td", {}, x.ok ? fmt.num(x.rooms) : "—"),
        h("td", {}, (x.signup_locked ? "Locked" : "Open") + (x.ok ? ` · ${ruleText[x.rule] || x.rule}` : "")),
        h("td", {}, x.ok ? fmt.num(x.valid_invites) : "—"),
        h("td", { class: "small" }, x.ok ? (x.synapse || "").split(" ")[0] : "—"),
        h("td", {}, !x.ok ? h("span", { class: "tag bad" }, "Can't reach: " + x.error)
          : x.check_problem ? h("span", { class: "tag warn" }, "Check problem") : h("span", { class: "tag ok" }, "OK")))))));
};

// ---------- certificates: every name on the node (certs.py); Caddy gets and renews them ----------
VIEWS.certs = async () => {
  const r = await api("GET", "/api/certs");
  if (r.pending) setTimeout(() => { if (route().page === "certs") render(); }, 15000);
  const level = { ok: "OK", warn: "Check", bad: "Problem" };
  const bad = r.names.filter((x) => x.level !== "ok").length;
  const act = async (body, done) => {
    try { await api("POST", "/api/certs", body); toast(done); render(); } catch (e) { toast(e.message, true); }
  };
  const cert = (c) => !c.not_after ? "—"
    : h("span", {}, `${c.issuer || "?"}, until ${fmt.day(c.not_after * 1000)}`, h("br"),
      h("span", { class: "muted small" }, c.days_left < 0 ? "expired" : `${c.days_left} days left`));
  const rows = r.names.map((x) => h("tr", {},
    h("td", {}, h("b", { class: "mono nowrap" }, x.name), h("br"), h("span", { class: "muted small" }, x.what)),
    h("td", {}, tag(level[x.level], x.level)),
    h("td", { class: "small" }, cert(x.cert)),
    h("td", { class: "small" }, !x.dns.needed ? "Not needed (IP address)"
      : x.dns.addresses.length ? x.dns.addresses.join(", ") : h("span", { class: "tag bad" }, "No record")),
    h("td", { class: "small" }, x.text,
      x.caddy && x.caddy.error ? h("details", {}, h("summary", {}, "Caddy's last error" + (x.caddy.ts ? ` (${fmt.ago(x.caddy.ts)})` : "")),
        h("p", { class: "mono small" }, x.caddy.error)) : null)));
  return h("div", {},
    h("h1", {}, "Certificates"),
    h("p", { class: "muted" }, "Every name on this node needs an HTTPS certificate, or phones won't connect. Caddy gets them from Let's Encrypt and renews them by itself: a domain's lasts 90 days, an IP address's six. This page checks each one the way a phone does."),
    bad ? h("div", { class: "notice bad" }, `${bad} of ${r.names.length} name(s) need attention. See below for what to do.`)
      : h("div", { class: "notice ok" }, `All ${r.names.length} certificate(s) are valid.`),
    r.pending ? h("div", { class: "notice warn" }, "Retrying: the node restarts Caddy, which asks Let's Encrypt again for every missing certificate. This takes about a minute; the page checks again by itself.") : null,
    table(["Name", "State", "Certificate", "DNS (A record)", "What to do"], rows),
    h("p", { class: "muted small" }, `Checked ${fmt.ago(r.checked_ts)}` + (r.public_ip ? `. This server's address: ${r.public_ip}` : "") +
      (r.root_updated_ts ? `. Caddy's log read ${fmt.ago(r.root_updated_ts)}.` : ".")),
    h("div", { class: "row" },
      h("button", { onclick: () => render() }, "Check again"),
      r.act_problem || !bad ? null : h("button", {
        class: "primary", disabled: !!r.pending, onclick: async () => {
          if (!await confirmBox({ title: "Retry certificates?", text: "Caddy restarts, which drops connections for a second or two (phones reconnect by themselves), and asks Let's Encrypt again for every missing certificate. Fix the DNS or firewall first: Let's Encrypt allows only a few failed tries an hour.", ok: "Retry" })) return;
          act({ action: "retry" }, "Retry asked");
        },
      }, "Retry missing certificates")),
    r.act_problem ? h("p", { class: "muted small" }, r.act_problem) : null);
};

VIEWS.overview = async () => {
  const o = await api("GET", "/api/overview");
  const stat = (num, label, href) => h(href ? "a" : "div", { class: "card stat", href }, h("div", { class: "num" }, num), h("div", { class: "label" }, label));
  return h("div", {},
    h("h1", {}, "Overview"),
    o.notices.map((n) => h("div", { class: "notice " + n.level }, n.text)),
    h("div", { class: "cards" },
      stat(fmt.num(o.users), "People", link("users")),
      stat(o.active_week === null ? "—" : fmt.num(o.active_week), "Active this week", link("tracking")),
      stat(fmt.num(o.rooms), o.unencrypted_rooms ? `Rooms · ${o.unencrypted_rooms} not encrypted` : "Rooms · all encrypted", link("rooms")),
      stat(o.signup_locked ? "Locked" : "Open", `Sign-up · ${o.valid_invites} valid invite(s)`, link("signup")),
      stat(fmt.bytes(o.media_bytes), "Media stored", link("media")),
      o.calls ? stat(o.calls.configured && !o.calls.error ? fmt.num(o.calls.active) : "—",
        !o.calls.configured ? "Active calls · not set up" : o.calls.error ? "Active calls · can't read" : `Active calls · ${fmt.num(o.calls.participants)} people`, link("calls")) : null),
    h("h2", {}, "Server"),
    h("div", { class: "box" },
      h("p", {}, h("b", {}, "Server name: "), o.server_name),
      h("p", {}, h("b", {}, "Synapse: "), o.synapse || "—"),
      h("p", { class: "muted small" }, "Daily checks last ran: ", o.last_daily ? fmt.ago(o.last_daily) : "not yet")),
    o.disks.length ? h("div", {}, h("h2", {}, "Disk space"),
      table(["Folder", "Used", "Free", "Size"], o.disks.map((d) => d.error
        ? h("tr", {}, h("td", {}, d.label, h("div", { class: "mono muted" }, d.path)), h("td", { colspan: 3 }, d.error))
        : h("tr", {}, h("td", {}, d.label, h("div", { class: "mono muted" }, d.path)), h("td", {}, fmt.bytes(d.used)),
          h("td", {}, fmt.bytes(d.free), d.free / d.total < 0.1 ? tag("low", "bad") : null), h("td", {}, fmt.bytes(d.total)))))) : null);
};

VIEWS.signup = async () => {
  const s = await api("GET", "/api/signup");
  const result = h("div", {});
  const uses = h("input", { type: "number", min: 1, max: 500, value: 1, class: "w6", "aria-label": "Uses" });
  const days = h("input", { type: "number", min: 1, max: 365, value: 3, class: "w6", "aria-label": "Days" });
  const note = h("input", { class: "grow", placeholder: "Who is it for? e.g. Mary Lopez (only admins see this)", maxlength: 120, "aria-label": "Who is it for" });
  const relock = h("input", { type: "checkbox", checked: s.auto_relock, id: "relock",
    onchange: async () => { try { await api("POST", "/api/signup/settings", { auto_relock: relock.checked }); toast(relock.checked ? "Sign-up will lock again after the last invite" : "Sign-up stays open until you lock it"); } catch (e) { toast(e.message, true); relock.checked = !relock.checked; } } });
  const rule = {
    open: h("div", { class: "notice bad" }, "Synapse lets anyone sign up without an invite. Set enable_registration: true and registration_requires_token: true in homeserver.yaml, then restart Synapse. Until then this lock can't keep people out."),
    off: h("div", { class: "notice warn" }, "Synapse has sign-up turned off, so nobody can join, even with an invite. To join by invite, set enable_registration: true and registration_requires_token: true in homeserver.yaml."),
    unknown: h("div", { class: "notice warn" }, "Couldn't tell how Synapse handles sign-up. Check that homeserver.yaml has registration_requires_token: true."),
  }[s.rule] || null;

  const invite = (link, svg, label) => h("div", { class: "box print-card invite-card" }, svgImg(svg, "Invite QR code"),
    h("div", {}, h("h2", {}, "PeerChat invite"), label ? h("p", {}, label) : null,
      h("p", {}, "Install PeerChat, tap ", h("b", {}, "I have an invite"), " and scan this code."),
      h("p", { class: "mono muted" }, link),
      h("div", { class: "row no-print" },
        h("button", { onclick: () => navigator.clipboard.writeText(link).then(() => toast("Link copied")) }, "Copy link"),
        h("button", { onclick: () => window.print() }, "Print"))));

  return h("div", {},
    h("h1", {}, "Sign-up & invites"),
    rule,
    h("div", { class: "box" },
      h("div", { class: "switch" }, "Sign-up is ", h("span", { class: "big-state " + (s.locked ? "locked" : "open") }, s.locked ? "locked" : "open"),
        h("button", {
          class: s.locked ? "primary" : "danger",
          onclick: async () => {
            const lock = !s.locked;
            if (lock && !await confirmBox({ title: "Lock sign-up?", text: "Every unused invite stops working, and no new invites can be made, including from the PeerChat app, until you open sign-up again.", ok: "Lock sign-up", danger: true })) return;
            try { const r = await api("POST", "/api/signup/lock", { locked: lock }); toast(lock ? `Sign-up locked. ${r.removed} invite(s) removed.` : "Sign-up is open"); render(); } catch (e) { toast(e.message, true); }
          },
        }, s.locked ? "Open sign-up" : "Lock sign-up")),
      h("p", { class: "muted small" }, s.locked
        ? "Nobody can join. Sign-up starts locked on a new server. Open it when you're ready to invite someone."
        : "Only people with an invite can join. Make one invite per person, for one use, so only that person can join."),
      h("label", { class: "check small", for: "relock" }, relock, "Lock sign-up again by itself once every invite is used, expired or cancelled")),
    s.locked ? null : h("div", { class: "box no-print" },
      h("h2", {}, "Make an invite"),
      h("p", { class: "muted small" }, "Give it only to the person it's for, and keep it to one use and a few days. When they join, their account shows up next to the invite below."),
      h("div", { class: "row" }, h("span", {}, "For"), uses, h("span", {}, "person(s), valid for"), days, h("span", {}, "days")),
      h("div", { class: "row" }, note,
        h("button", {
          class: "primary",
          onclick: async (e) => {
            e.target.disabled = true;
            try {
              const r = await api("POST", "/api/invites", { uses: +uses.value, days: +days.value, note: note.value });
              result.replaceChildren(invite(r.link, r.svg, note.value ? `For ${note.value}` : null)); note.value = "";
              refreshList();
            } catch (ex) { toast(ex.message, true); }
            e.target.disabled = false;
          },
        }, "Make invite"))),
    result,
    h("h2", { class: "no-print" }, "Invites"),
    h("div", { id: "invite-list", class: "no-print" }, inviteTable(s.invites, result, invite)));

  async function refreshList() {
    const fresh = await api("GET", "/api/signup");
    document.getElementById("invite-list").replaceChildren(inviteTable(fresh.invites, result, invite));
  }
};

function inviteTable(invites, result, invite) {
  if (!invites.length) return h("p", { class: "muted" }, "No invites yet.");
  return table(["Invite", "For", "Used", "Joined as", "Expires", "State", ""], invites.map((t) => h("tr", {},
    h("td", { class: "mono" }, t.token.slice(0, 6) + "…"),
    h("td", {}, t.note || h("span", { class: "muted" }, "—"), t.made_by ? h("div", { class: "muted small" }, "by " + t.made_by) : null),
    h("td", {}, `${t.completed} of ${t.uses_allowed ?? "∞"}`, t.pending ? h("div", { class: "muted small" }, `${t.pending} signing up now`) : null),
    h("td", { class: "small" }, t.used_by.length ? t.used_by.map((u) => h("div", {}, h("a", { href: link("user", u) }, u)))
      : t.completed ? h("span", { class: "muted" }, "before the panel was watching") : h("span", { class: "muted" }, "—")),
    h("td", {}, t.expiry_time ? fmt.day(t.expiry_time) : "never"),
    h("td", {}, tag(t.state, t.state === "valid" ? "ok" : "")),
    h("td", {}, t.state === "valid" ? h("div", { class: "row" },
      h("button", { onclick: async () => { const r = await api("GET", `/api/invites/${encodeURIComponent(t.token)}/qr`); result.replaceChildren(invite(r.link, r.svg, t.note ? `For ${t.note}` : null)); window.scrollTo(0, 0); } }, "Show"),
      h("button", { class: "danger", onclick: async () => { if (!await confirmBox({ title: "Cancel this invite?", ok: "Cancel invite", danger: true })) return; try { await api("DELETE", `/api/invites/${encodeURIComponent(t.token)}`); toast("Invite cancelled"); render(); } catch (e) { toast(e.message, true); } } }, "Cancel")) : null))));
}

VIEWS.users = async () => {
  const params = new URLSearchParams(location.hash.split("?")[1] || "");
  const search = h("input", { class: "grow", placeholder: "Search by name or username", value: params.get("search") || "", "aria-label": "Search" });
  const show = h("select", { "aria-label": "Show" }, ["active", "locked", "deactivated"].map((v) => h("option", { value: v, selected: params.get("show") === v }, v === "active" ? "Active accounts" : v === "locked" ? "Banned" : "Removed")));
  const list = h("div", {});
  let from = "0";
  const load = async (append) => {
    const q = new URLSearchParams({ search: search.value, show: show.value, from });
    const r = await api("GET", "/api/users?" + q);
    const rows = r.users.map((u) => h("tr", { class: "click", onclick: () => { location.hash = link("user", u.name); } },
      h("td", {}, u.displayname || h("span", { class: "muted" }, "(no name)"), h("div", { class: "mono muted" }, u.name)),
      h("td", {}, u.admin ? tag("admin", "ok") : null, u.locked ? tag("banned", "bad") : null, u.suspended ? tag("muted", "warn") : null, u.deactivated ? tag("removed", "bad") : null, u.user_type ? tag(u.user_type) : null),
      h("td", {}, fmt.day(u.creation_ts)),
      h("td", {}, fmt.ago(u.last_seen_ts))));
    if (!append) list.replaceChildren(h("p", { class: "muted small" }, `${fmt.num(r.total)} account(s)`), table(["Person", "", "Joined", "Last seen"], rows));
    else list.querySelector("tbody").append(...rows);
    list.querySelector(".more")?.remove();
    if (r.next !== null && r.next !== undefined) { from = String(r.next); list.append(h("p", { class: "more" }, h("button", { onclick: () => load(true) }, "Show more"))); }
  };
  let timer;
  search.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(() => { from = "0"; load(false); }, 300); });
  show.addEventListener("change", () => { from = "0"; load(false); });
  await load(false);
  return h("div", {},
    h("div", { class: "row" }, h("h1", { class: "title" }, "Users"), h("button", { onclick: createUser }, "Create an account")),
    h("p", { class: "muted small" }, "Most people should join with an invite. Create an account by hand only for someone who can't."),
    h("div", { class: "row" }, search, show), list);
};

function removeUser(uid, act) {
  const msgs = h("input", { type: "checkbox", id: "rm-msgs", checked: true });
  const files = h("input", { type: "checkbox", id: "rm-files", checked: true });
  const field = h("input", { placeholder: uid, "aria-label": `Type ${uid}` });
  const go = h("button", { class: "danger", onclick: () => {
    if (field.value.trim() !== uid) { field.focus(); return; }
    d.close();
    act("remove", { confirm: uid, delete_messages: msgs.checked, delete_files: files.checked });
  } }, "Remove for good");
  const d = h("dialog", {},
    h("h2", {}, "Remove from the network?"),
    h("p", {}, "They're signed out everywhere straight away. Then their account is closed and erased: name and photo removed, left every room, and the username can never be used again. This can't be undone."),
    h("label", { class: "check", for: "rm-msgs" }, msgs, "Delete their messages from every room"),
    h("label", { class: "check", for: "rm-files" }, files, "Delete the photos and files they uploaded"),
    h("p", { class: "muted small" }, "Leave these unticked if you may need them as evidence. Deleting messages needs Synapse 1.116 or newer."),
    h("label", {}, `Type ${uid} to confirm`), field,
    h("div", { class: "dialog-buttons" }, h("button", { onclick: () => d.close() }, "Cancel"), go));
  d.addEventListener("close", () => setTimeout(() => d.remove(), 50));
  document.body.append(d);
  d.showModal();
  field.focus();
}

async function createUser() {
  const local = await confirmBox({ title: "Create an account", text: "A password is made for you and shown once.", ok: "Next", input: { label: "Username (lower-case, no spaces)", placeholder: "mary" } });
  if (!local) return;
  const name = await confirmBox({ title: "Their name", ok: "Create", input: { label: "Display name", placeholder: "Mary Lopez" } });
  if (name === null) return;
  try {
    const r = await api("POST", "/api/users", { localpart: local, displayname: name || local });
    showSecret("Account created", [{ text: "Give them these to sign in. The password is shown only now." }, { text: r.user_id, mono: true }, { text: r.password, mono: true }]);
  } catch (e) { toast(e.message, true); }
}

VIEWS.user = async (uid) => {
  const u = await api("GET", "/api/users/" + encodeURIComponent(uid));
  const act = async (action, extra = {}) => {
    try {
      const r = await api("POST", `/api/users/${encodeURIComponent(uid)}/action`, { action, ...extra });
      if (r.password) showSecret("New password", [{ text: "Shown only now. All their devices were signed out." }, { text: r.password, mono: true }]);
      else if (action === "remove") toast(r.removed ? "Removed from the network" : "Signed out and being removed. It finishes when their messages are deleted.");
      else toast("Done");
      render();
    } catch (e) { toast(e.message, true); }
  };
  const ask = async (title, text, action, extra) => { if (await confirmBox({ title, text, ok: "Yes", danger: true })) act(action, extra); };
  const fixed = u.is_me || u.panel_account;  // the account the panel works with: changing it would lock the panel out
  const buttons = u.deactivated || u.panel_account ? [] : [
    u.admin
      ? h("button", { disabled: fixed, onclick: () => ask("Remove admin?", "They will no longer be able to manage the server.", "unadmin") }, "Remove admin")
      : h("button", { onclick: () => ask("Make admin?", "They will be able to manage the server, including this panel.", "admin") }, "Make admin"),
    u.is_me ? null : h("button", { onclick: () => ask("Reset their password?", "A new password is made and shown once. All their devices are signed out. A PeerChat user who set a safety phrase will need it changed again in the app.", "reset_password") }, "Reset password"),
  ];
  const rules = u.deactivated || u.removing || fixed ? null : h("div", { class: "box mt" },
    h("h2", {}, "Not following the rules?"),
    h("p", { class: "muted small" }, "Start with the mildest step that works. Everything here is logged."),
    h("div", { class: "row" },
      u.suspended
        ? h("button", { onclick: () => act("unsuspend") }, "Unmute")
        : h("button", { class: "danger", onclick: () => ask("Mute this person?", "They stay signed in and can read, but can't send messages, join rooms or invite anyone until you unmute them. Needs msc3823_account_suspension turned on in homeserver.yaml.", "suspend") }, "Mute"),
      u.locked
        ? h("button", { onclick: () => act("unlock") }, "Unban")
        : h("button", { class: "danger", onclick: () => ask("Ban this person for now?", "Their account is locked: they're signed out on every device and can't sign in until you unban them. Nothing is deleted.", "lock") }, "Ban"),
      h("button", { class: "danger", onclick: () => removeUser(uid, act) }, "Remove from the network")),
    h("p", { class: "muted small" }, h("b", {}, "Mute"), " can read but not post. ", h("b", {}, "Ban"), " is locked out until you undo it. ",
      h("b", {}, "Remove"), " is for good: signed out, optionally their messages and files deleted, then the account is closed and the username can never be used again."));
  return h("div", {},
    h("p", {}, h("a", { href: link("users") }, "← Users")),
    h("h1", {}, u.displayname || uid),
    h("p", { class: "mono muted" }, uid),
    h("p", {}, u.admin ? tag("admin", "ok") : null, u.locked ? tag("banned", "bad") : null, u.suspended ? tag("muted", "warn") : null,
      u.deactivated ? tag("deactivated", "bad") : null, u.shadow_banned ? tag("shadow-banned", "warn") : null),
    h("div", { class: "cards" },
      h("div", { class: "card" }, h("div", { class: "num" }, fmt.day(u.creation_ts)), h("div", { class: "label" }, "Joined")),
      h("div", { class: "card" }, h("div", { class: "num" }, fmt.ago(u.last_seen_ts)), h("div", { class: "label" }, "Last seen")),
      h("div", { class: "card" }, h("div", { class: "num" }, fmt.num(u.joined_rooms)), h("div", { class: "label" }, "Rooms")),
      h("div", { class: "card" }, h("div", { class: "num" }, fmt.bytes(u.media_bytes)), h("div", { class: "label" }, `${fmt.num(u.media_count)} uploads`))),
    u.panel_account ? h("div", { class: "notice" }, "The panel manages this server with this account (its admin key). It can't be banned, muted, removed or changed here, so the panel keeps working. Nobody needs to sign in with it.") : null,
    u.removing ? h("div", { class: "notice warn" }, "Being removed: their messages are being deleted. The account closes when that's done.") : null,
    u.joined_with ? h("p", { class: "muted small" }, u.joined_with.by_hand ? "Account made by hand in the panel."
      : `Joined with invite ${u.joined_with.invite}` + (u.joined_with.note ? ` (for ${u.joined_with.note})` : "")) : null,
    buttons.length ? h("div", { class: "row mt" }, buttons) : null,
    rules,
    h("h2", {}, "Devices"),
    u.devices.length ? table(["Device", "App", "Last seen", ""], u.devices.map((d) => h("tr", {},
      h("td", {}, d.display_name || "Unnamed", h("div", { class: "mono muted" }, d.device_id)),
      h("td", { class: "small" }, d.last_seen_user_agent || "—", h("div", { class: "muted" }, d.last_seen_ip || "")),
      h("td", {}, fmt.ago(d.last_seen_ts)),
      h("td", {}, fixed ? null : h("button", { class: "danger", onclick: () => ask("Remove this device?", "It is signed out straight away.", "delete_device", { device_id: d.device_id }) }, "Remove"))))) : h("p", { class: "muted" }, "No devices."),
    h("h2", {}, "Send a message"),
    announceBox(uid));
};

VIEWS.rooms = async () => {
  const search = h("input", { class: "grow", placeholder: "Search rooms", "aria-label": "Search rooms" });
  const list = h("div", {});
  const load = async () => {
    const r = await api("GET", "/api/rooms?" + new URLSearchParams({ search: search.value }));
    list.replaceChildren(h("p", { class: "muted small" }, `${fmt.num(r.total)} room(s). Message content is never shown.`),
      table(["Room", "Members", "", ""], r.rooms.map((x) => h("tr", {},
        h("td", {}, x.name || x.canonical_alias || h("span", { class: "muted" }, "(no name: private chat)"), h("div", { class: "mono muted" }, x.room_id)),
        h("td", {}, fmt.num(x.joined_members), x.joined_local_members !== x.joined_members ? h("div", { class: "muted small" }, `${x.joined_local_members} from here`) : null),
        h("td", {}, x.encryption ? tag("encrypted", "ok") : tag("not encrypted", "warn"), x.public ? tag("public") : null, x.federatable === false ? tag("local only") : null),
        h("td", {}, h("div", { class: "row" },
          h("button", { onclick: () => roomAct(x.room_id, "block", "Block this room?", "Nobody on this server can join it.") }, "Block"),
          h("button", {
            class: "danger",
            onclick: async () => {
              const v = await confirmBox({ title: "Delete this room?", text: "Everyone is removed and its history is purged from this server.", ok: "Delete", danger: true, typed: "DELETE" });
              if (v) roomAct(x.room_id, "delete", null, null, { confirm: "DELETE", block: true });
            },
          }, "Delete")))))));
  };
  let timer;
  search.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(load, 300); });
  await load();
  return h("div", {}, h("h1", {}, "Rooms"), h("div", { class: "row" }, search), list);
};

async function roomAct(roomId, action, title, text, extra = {}) {
  if (title && !await confirmBox({ title, text, ok: "Yes", danger: true })) return;
  try { await api("POST", `/api/rooms/${encodeURIComponent(roomId)}/action`, { action, ...extra }); toast(action === "delete" ? "Deleting: it may take a minute" : "Done"); render(); } catch (e) { toast(e.message, true); }
}

VIEWS.reports = async () => {
  const r = await api("GET", "/api/reports");
  return h("div", {}, h("h1", {}, "Reports"),
    h("p", { class: "muted" }, "Messages people reported. In encrypted chats the server sees only who reported and why, not the message."),
    r.reports.length ? table(["When", "Reported", "By", "Reason", ""], r.reports.map((x) => h("tr", {},
      h("td", {}, fmt.date(x.received_ts)),
      h("td", {}, h("a", { href: link("user", x.sender) }, x.sender), h("div", { class: "muted small" }, "in ", x.name || x.canonical_alias || x.room_id)),
      h("td", { class: "small" }, x.user_id),
      h("td", {}, x.reason || h("span", { class: "muted" }, "(no reason given)")),
      h("td", {}, h("button", { onclick: async () => { try { await api("DELETE", "/api/reports/" + encodeURIComponent(x.id)); toast("Dismissed"); render(); } catch (e) { toast(e.message, true); } } }, "Dismiss"))))) : h("p", { class: "muted" }, "No reports."));
};

function announceBox(to) {
  const text = h("textarea", { maxlength: 2000, placeholder: to === "all" ? "Maintenance tonight at 10 pm. Chat will be back in about 15 minutes." : "Write a message from the server", "aria-label": "Message" });
  return h("div", { class: "box" }, text, h("div", { class: "row mt" },
    h("button", {
      class: "primary",
      onclick: async (e) => {
        if (!text.value.trim()) return;
        if (to === "all" && !await confirmBox({ title: "Send to everyone?", text: "Every person on the server gets this as a message from the server.", ok: "Send" })) return;
        e.target.disabled = true;
        try { const r = await api("POST", "/api/announce", { to, text: text.value }); toast(`Sent to ${r.sent}` + (r.failed.length ? `, ${r.failed.length} failed: ${r.failed[0]}` : ""), r.failed.length > 0); text.value = ""; } catch (ex) { toast(ex.message, true); }
        e.target.disabled = false;
      },
    }, to === "all" ? "Send to everyone" : "Send")));
}

VIEWS.announce = () => h("div", {}, h("h1", {}, "Announcements"),
  h("p", { class: "muted" }, "Send a message from the server. It arrives in a \"Server notices\" chat. Server notices must be turned on in homeserver.yaml (server_notices)."),
  announceBox("all"));

VIEWS.media = async () => {
  const r = await api("GET", "/api/media");
  const days = h("input", { type: "number", min: 30, value: 180, class: "w6", "aria-label": "Days" });
  const size = h("input", { type: "number", min: 0, value: 0, class: "w6", "aria-label": "Size in MB" });
  return h("div", {}, h("h1", {}, "Media"),
    h("h2", {}, "Storage by person"),
    r.users.length ? table(["Person", "Uploads", "Space", ""], r.users.map((u) => h("tr", {},
      h("td", {}, h("a", { href: link("user", u.user_id) }, u.displayname || u.user_id), h("div", { class: "mono muted" }, u.user_id)),
      h("td", {}, fmt.num(u.media_count)), h("td", {}, fmt.bytes(u.media_length)),
      h("td", {}, h("button", {
        class: "danger",
        onclick: async () => {
          if (!await confirmBox({ title: "Quarantine all their uploads?", text: "Their files stop being served to anyone. Use this for abusive uploads.", ok: "Quarantine", danger: true })) return;
          try { const x = await api("POST", "/api/media", { action: "quarantine_user", user_id: u.user_id }); toast(`${x.num_quarantined} file(s) quarantined`); } catch (e) { toast(e.message, true); }
        },
      }, "Quarantine"))))) : h("p", { class: "muted" }, "No uploads yet."),
    h("h2", {}, "Clean up old media"),
    h("div", { class: "box" },
      h("div", { class: "row" }, "Delete files nobody has opened for", days, "days and larger than", size, "MB",
        h("button", {
          class: "danger",
          onclick: async () => {
            if (!await confirmBox({ title: "Delete old media?", text: `Files unused for ${days.value}+ days are deleted for good. Profile photos are kept.`, ok: "Delete", danger: true, typed: "DELETE" })) return;
            try { const x = await api("POST", "/api/media", { action: "delete_old", days: +days.value, size_mb: +size.value }); toast(`${x.total} file(s) deleted`); } catch (e) { toast(e.message, true); }
          },
        }, "Delete")),
      h("p", { class: "muted small" }, "Encrypted photos are stored encrypted; the server can't see what they show.")));
};

function chart(points, keys, labels) {
  const W = 640, H = 180, P = 28;
  if (points.length < 2) return h("p", { class: "muted" }, "The chart appears after two days of snapshots.");
  const max = Math.max(1, ...points.flatMap((p) => keys.map((k) => p[k] || 0)));
  const x = (i) => P + (i * (W - P * 2)) / (points.length - 1);
  const y = (v) => H - P - ((v || 0) * (H - P * 2)) / max;
  const ns = "http://www.w3.org/2000/svg";
  const s = (tagName, attrs, text) => { const e = document.createElementNS(ns, tagName); for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v); if (text) e.textContent = text; return e; };
  const svg = s("svg", { class: "chart", viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": labels.join(", ") });
  for (const v of [0, max / 2, max]) { svg.append(s("line", { class: "grid", x1: P, x2: W - P, y1: y(v), y2: y(v) }), s("text", { x: 2, y: y(v) + 4 }, String(Math.round(v)))); }
  keys.forEach((k, i) => svg.append(s("polyline", { class: i ? "line2" : "line", points: points.map((p, j) => `${x(j)},${y(p[k])}`).join(" ") })));
  svg.append(s("text", { x: P, y: H - 6 }, points[0].day), s("text", { x: W - P - 70, y: H - 6 }, points[points.length - 1].day));
  return h("div", { class: "box" }, svg, h("div", { class: "legend" }, labels.map((l, i) => h("span", {}, h("i", { class: i ? "l2" : "l1" }), l))));
}

VIEWS.tracking = async () => {
  const r = await api("GET", "/api/tracking?days=180");
  // Call peaks can arrive for a day before its user snapshot does: chart each series only where it exists.
  const people = r.snapshots.filter((p) => p.users !== undefined);
  const calls = r.snapshots.filter((p) => p.calls_peak !== undefined);
  const last = people[people.length - 1];
  return h("div", {}, h("h1", {}, "User tracking"),
    h("p", { class: "muted" }, "A snapshot is saved once a day. Synapse doesn't keep this history itself."),
    last ? h("div", { class: "cards" },
      [["users", "People"], ["active_day", "Active today"], ["active_week", "Active this week"], ["active_month", "Active this month"], ["new_today", "New in the last day"], ["locked", "Locked"]]
        .map(([k, l]) => h("div", { class: "card" }, h("div", { class: "num" }, fmt.num(last[k])), h("div", { class: "label" }, l)))) : h("div", { class: "notice" }, "No snapshot yet. Run the checks on the Specs & versions page, or wait for the daily run."),
    h("h2", {}, "People and weekly activity"), chart(people, ["users", "active_week"], ["People", "Active this week"]),
    h("h2", {}, "Storage"), chart(people.map((p) => ({ ...p, mb: Math.round((p.media_bytes || 0) / 1048576) })), ["mb"], ["Media (MB)"]),
    calls.length ? [h("h2", {}, "Calls (busiest moment each day)"), chart(calls, ["calls_peak", "call_participants_peak"], ["Calls at once", "People in calls at once"])] : null,
    h("p", { class: "muted small" }, "Which invite each person joined with is on the Sign-up page (Joined as) and on their own page."));
};

const LEVEL = { ok: ["pass", "ok"], warn: ["check", "warn"], bad: ["fail", "bad"], info: ["info", ""] };

VIEWS.calls = async () => {
  const r = await api("GET", "/api/calls");
  const live = r.live || {};
  const peak = r.peak_today || {};
  const card = (num, label) => h("div", { class: "card" }, h("div", { class: "num" }, num), h("div", { class: "label" }, label));
  const failing = r.checks.filter((c) => c.level === "bad" || c.level === "warn").length;
  let liveBox;
  if (!r.configured) liveBox = h("div", { class: "notice" }, "Set PANEL_LIVEKIT_URL, PANEL_LIVEKIT_API_KEY and PANEL_LIVEKIT_SECRET_FILE to see live calls.");
  else if (live.error) liveBox = h("div", { class: "notice bad" }, "Can't read live calls: " + live.error);
  else if (!live.calls.length) liveBox = h("p", { class: "muted" }, "No calls right now.");
  else liveBox = table(["Call", "People", "Started", "Running for"], live.calls.map((c) => h("tr", {},
    h("td", { class: "mono" }, c.id), h("td", {}, fmt.num(c.participants)), h("td", {}, fmt.date(c.started)), h("td", {}, fmt.duration(c.seconds)))));
  return h("div", {},
    h("div", { class: "row" }, h("h1", { class: "title" }, "Calls"), h("button", { onclick: () => render() }, "Check again")),
    r.enabled ? null : h("div", { class: "notice" }, "Calls are off for the Overview (PANEL_CALLS_ENABLED=false): it shows no call warnings. Everything here still works."),
    h("div", { class: "cards" },
      card(r.configured && !live.error ? fmt.num(live.total_calls) : "—", "Calls now"),
      card(r.configured && !live.error ? fmt.num(live.total_participants) : "—", "People in calls now"),
      card(r.configured ? fmt.num(peak.calls) : "—", "Most calls at once today"),
      card(r.configured ? fmt.num(peak.participants) : "—", "Most people at once today"),
      card(failing ? `${failing} to fix` : "All good", "Setup checks")),
    h("h2", {}, "Live calls"),
    liveBox,
    r.configured && !live.error ? h("p", { class: "muted small" }, "Calls show as random codes from LiveKit. Who is in a call, and what is said, is never shown: calls are end-to-end encrypted.",
      live.empty_rooms ? ` ${live.empty_rooms} empty call room(s) are waiting to close.` : "") : null,
    h("h2", {}, "Setup"),
    table(["Check", "Result"], r.checks.map((c) => h("tr", {},
      h("td", {}, c.name),
      h("td", {}, tag(LEVEL[c.level][0], LEVEL[c.level][1]), " ", c.detail, c.fix ? h("div", { class: "muted small" }, c.fix) : null)))),
    h("h2", {}, "Busiest moment each day"),
    r.configured ? chart(r.snapshots, ["calls_peak", "call_participants_peak"], ["Calls at once", "People in calls at once"])
      : h("p", { class: "muted" }, "Daily peaks are kept once live calls can be read."),
    h("p", { class: "muted small" }, "Calls need LiveKit (the media server), lk-jwt-service (signs people in to LiveKit with their Matrix account), rtc_foci in /.well-known/matrix/client, and Synapse's delayed events, room summary and state_after features. See the README."));
};

VIEWS.versions = async () => {
  const r = await api("GET", "/api/versions");
  const v = r.versions || {};
  const run = h("button", {
    class: "primary",
    onclick: async (e) => { e.target.disabled = true; e.target.textContent = "Running…"; try { const x = await api("POST", "/api/checks"); toast(x.ok ? "Checks done" : "Checks finished with problems: " + JSON.stringify(x), !x.ok); render(); } catch (ex) { toast(ex.message, true); e.target.disabled = false; } },
  }, "Run checks now");
  const latestSpec = v.latest_spec ? v.latest_spec.replace(/^v/, "") : null;
  const ourBest = (v.spec_versions || []).filter((x) => /^v\d/.test(x)).sort((a, b) => a.localeCompare(b, undefined, { numeric: true })).pop();
  return h("div", {},
    h("div", { class: "row" }, h("h1", { class: "title" }, "Specs & versions"), run),
    v.checked ? null : h("div", { class: "notice" }, "Not checked yet."),
    (v.advisories || []).filter((a) => a.affects_us).map((a) => h("div", { class: "notice bad" }, `Security: ${a.summary} (${a.severity}). Fixed in ${a.patched}.`)),
    h("div", { class: "cards" },
      h("div", { class: "card" }, h("div", { class: "num" }, (v.synapse || "—").split(" ")[0]), h("div", { class: "label" }, "Synapse here")),
      h("div", { class: "card" }, h("div", { class: "num" }, v.latest_synapse || "—"), h("div", { class: "label" }, "Latest Synapse")),
      h("div", { class: "card" }, h("div", { class: "num" }, ourBest || "—"), h("div", { class: "label" }, "Newest spec supported")),
      h("div", { class: "card" }, h("div", { class: "num" }, latestSpec ? "v" + latestSpec : "—"), h("div", { class: "label" }, "Latest Matrix spec"))),
    r.outside_checks ? (v.outside_error ? h("div", { class: "notice warn" }, "Couldn't check GitHub: " + v.outside_error) : null)
      : h("div", { class: "notice" }, "Outside checks are off (PANEL_OUTSIDE_CHECKS=false), so latest versions aren't known."),
    h("h2", {}, "Spec versions this server supports"),
    h("div", { class: "box" }, (v.spec_versions || []).map((x) => tag(x)), v.spec_versions ? null : "—"),
    h("h2", {}, "Room versions"),
    h("div", { class: "box" }, h("p", {}, "New rooms use version ", h("b", {}, v.room_default || "—")),
      Object.entries(v.room_available || {}).map(([k, s]) => tag(`${k} ${s}`, s === "stable" ? "ok" : "warn"))),
    h("h2", {}, `Unstable features turned on (${(v.unstable_features || []).length})`),
    h("div", { class: "box small" }, (v.unstable_features || []).map((x) => tag(x))),
    h("h2", {}, "Security advisories for Synapse"),
    (v.advisories || []).length ? table(["Advisory", "Severity", "Fixed in", ""], v.advisories.slice(0, 12).map((a) => h("tr", {},
      h("td", {}, a.summary, h("div", { class: "muted small" }, fmt.day(Date.parse(a.published)))),
      h("td", {}, tag(a.severity || "?", a.severity === "high" || a.severity === "critical" ? "bad" : "warn")),
      h("td", {}, a.patched || "—"),
      h("td", {}, a.affects_us ? tag("update needed", "bad") : tag("not affected", "ok"))))) : h("p", { class: "muted" }, "None known."),
    h("h2", {}, "History"),
    r.history.length ? table(["When", "Change"], r.history.map((x) => h("tr", {}, h("td", {}, fmt.date(x.ts)), h("td", {}, x.text)))) : h("p", { class: "muted" }, "Nothing yet."));
};

VIEWS.federation = async () => {
  const r = await api("GET", "/api/federation");
  const here = state.cur;
  if (r.pending) setTimeout(() => { if (route().page === "federation" && state.cur === here) render(); }, 6000);
  const sc = r.selfcheck;
  const w = r.wanted || { enabled: false, servers: [] };
  const applied = r.applied;
  const allowedNow = new Set(applied && applied.enabled ? applied.allowed || [] : []);
  const change = async (body, done) => {
    try { await api("POST", "/api/federation/change", body); toast(done); render(); } catch (e) { toast(e.message, true); }
  };

  const status = r.enabled
    ? h("div", { class: "notice" }, `Federation is on with ${allowedNow.size} server(s). Every other Matrix server is refused.`)
    : h("div", { class: "notice ok" }, "Federation is off. This is a private server; other Matrix servers can't reach its people.");
  const pending = !r.managed ? null
    : applied && applied.error && !r.pending ? h("div", { class: "notice bad" }, "The last change couldn't be applied, so the server kept its old settings: " + applied.error)
    : r.pending ? h("div", { class: "notice warn" }, "Saved. The node is applying it: it restarts this server's Synapse, which takes about a minute. Phones reconnect by themselves.")
    : null;

  let controls;
  if (!r.managed) {
    controls = h("p", { class: "muted small" }, "This node can't change federation from the panel yet. Copy the new mx.py, compose.yaml and install-node.sh to it, then run install-node.sh.");
  } else {
    const name = h("input", { class: "grow", placeholder: "Server name, e.g. chat.example.org", "aria-label": "Server name", maxlength: 253 });
    const note = h("input", { class: "grow", placeholder: "Note (who runs it)", "aria-label": "Note", maxlength: 120 });
    const add = (n) => change({ action: "add", name: n, note: note.value }, `${n} added`);
    const listed = new Set(w.servers.map((x) => x.name));
    const sugg = (r.siblings || []).filter((x) => !listed.has(x.name));
    controls = h("div", {},
      h("div", { class: "box" },
        h("div", { class: "row" },
          h("b", {}, w.enabled ? "Federation switch: on" : "Federation switch: off"),
          w.enabled
            ? h("button", { class: "danger", onclick: async () => { if (!await confirmBox({ title: "Turn federation off?", text: "People here stop receiving messages from every other server. Shared rooms stay, but only this server's copy keeps updating.", ok: "Turn off", danger: true })) return; change({ action: "off" }, "Federation turned off"); } }, "Turn off")
            : h("button", { class: "primary", onclick: async () => { if (!await confirmBox({ title: "Turn federation on?", text: "Only the servers allowed below can talk to this one. People on them can message people here, and join any public room here by its address.", ok: "Turn on" })) return; change({ action: "on" }, "Federation turned on"); } }, "Turn on")),
        h("p", { class: "muted small" }, "Allow-list only: this server talks to the servers switched on below and refuses every other. The other server must allow this one too (", h("span", { class: "mono" }, r.server_name || serverName(state.cur)), ")."),
        w.enabled && !w.servers.some((x) => x.enabled) ? h("div", { class: "notice warn" }, "No servers are allowed yet, so nothing changes until you add one.") : null),
      h("h2", {}, `Allowed servers (${w.servers.filter((x) => x.enabled).length} of ${w.servers.length})`),
      w.servers.length ? table(["Server", "State", ""], w.servers.map((x) => {
        const sib = (r.siblings || []).find((s) => s.name === x.name);
        return h("tr", {},
          h("td", {}, h("span", { class: "mono" }, x.name), x.note ? h("div", { class: "muted small" }, x.note) : null,
            h("div", { class: "muted small" }, `added ${fmt.day(x.added_ts)}` + (x.added_by ? ` by ${x.added_by}` : ""))),
          h("td", {},
            x.enabled ? tag("allowed", "ok") : tag("blocked"),
            r.enabled && allowedNow.has(x.name) ? tag("live", "ok") : (x.enabled && w.enabled ? tag("not live yet", "warn") : null),
            sib ? (sib.allows_us ? tag("allows us back", "ok") : tag("doesn't allow us yet", "warn")) : null),
          h("td", {}, h("div", { class: "row" },
            x.enabled ? h("button", { onclick: () => change({ action: "block", name: x.name }, `${x.name} blocked`) }, "Block")
              : h("button", { onclick: () => change({ action: "allow", name: x.name }, `${x.name} allowed`) }, "Allow"),
            h("button", { class: "danger", onclick: async () => { if (!await confirmBox({ title: `Remove ${x.name}?`, ok: "Remove", danger: true })) return; change({ action: "remove", name: x.name }, `${x.name} removed`); } }, "Remove"))));
      })) : h("p", { class: "muted" }, "No servers yet."),
      h("div", { class: "box" },
        h("div", { class: "row" }, name, note, h("button", { class: "primary", onclick: () => { if (name.value.trim()) add(name.value.trim()); } }, "Add server")),
        sugg.length ? h("div", { class: "row" }, h("span", { class: "muted small" }, "On this node:"),
          sugg.map((x) => h("button", { onclick: () => add(x.name) }, "+ " + x.name))) : null));
  }

  const openRooms = r.open_rooms || [];
  return h("div", {}, h("h1", {}, "Federation"), status, pending, controls,
    openRooms.length ? h("div", {},
      h("h2", {}, `Rooms people on allowed servers could join (${openRooms.length})`),
      h("div", { class: "notice warn" }, "These rooms are public, so anyone on an allowed server can join them by address and see who's in them. That includes the Everyone room behind the People tab. To stop that, make the room invite-only in a Matrix app such as Element."),
      table(["Room", "People here"], openRooms.map((x) => h("tr", {}, h("td", {}, x.name, h("div", { class: "muted small mono" }, x.room_id)), h("td", {}, fmt.num(x.members)))))) : null,
    h("h2", {}, "Our setup"),
    sc ? table(["Check", "Result"], sc.results.map((c) => h("tr", {}, h("td", {}, c.name), h("td", {}, tag(c.ok ? "pass" : "fail", c.ok ? "ok" : "bad"), " ", c.detail))))
      : h("p", { class: "muted" }, "Not checked yet."),
    sc ? h("p", { class: "muted small" }, "Checked " + fmt.ago(sc.ts)) : null,
    h("h2", {}, `Servers that connected (${r.destinations.length})`),
    r.destinations.length ? table(["Server", "Software", "Status", ""], r.destinations.map((d) => h("tr", {},
      h("td", {}, d.destination, h("div", { class: "muted small" }, "first seen " + fmt.day(d.first_seen))),
      h("td", {}, d.software ? `${d.software} ${d.version || ""}` : "—"),
      h("td", {},
        d.retry_last_ts ? tag("retrying", "warn") : tag("ok", "ok"),
        d.reachable === 0 ? tag("unreachable", "bad") : null,
        d.failure_ts ? h("div", { class: "muted small" }, "failing since " + fmt.date(d.failure_ts)) : null,
        d.error ? h("div", { class: "muted small" }, d.error) : null),
      h("td", {}, d.retry_last_ts ? h("button", { onclick: async () => { try { await api("POST", `/api/federation/${encodeURIComponent(d.destination)}/reset`); toast("Retrying in the background"); } catch (e) { toast(e.message, true); } } }, "Retry now") : null))))
      : h("p", { class: "muted" }, r.enabled ? "No other servers have connected yet." : "None: federation is off."));
};

VIEWS.activity = async () => {
  const r = await api("GET", "/api/activity");
  return h("div", {}, h("h1", {}, "Activity log"), h("p", { class: "muted" }, "Everything done in this panel."),
    r.items.length ? table(["When", "Who", "What", "Target", ""], r.items.map((x) => h("tr", {},
      h("td", { class: "small" }, fmt.date(x.ts)), h("td", { class: "small" }, x.admin), h("td", {}, x.action),
      h("td", { class: "mono" }, x.target || ""), h("td", { class: "small muted" }, x.detail || "")))) : h("p", { class: "muted" }, "Nothing yet."));
};


// ---------- adding and removing servers (the operator only) ----------

// Two questions before anything is removed: "are you sure?", then the whole server name typed out (no pasting).
// The panel checks the typed name again before it removes anything.
async function removeServer(x) {
  const sure = await confirmBox({
    title: `Remove ${x.server_name}?`, danger: true, ok: "Yes, continue",
    text: `Are you sure you want to remove ${x.server_name} from the panel? The panel deletes everything it keeps about it: its activity log, daily figures, invite notes` +
      (x.source === "panel" ? " and the admin key saved here." : ".") +
      " The Matrix server itself keeps running: nobody's account, message or room changes. This can't be undone.",
    more: x.source === "panel" ? null : h("p", { class: "notice warn" }, "This server comes from the servers file on the server (on a node, mx.py makes it). Removing it here hides it from the panel; Show again brings it back with empty records."),
  });
  if (!sure) return;
  const typed = await confirmBox({
    title: "Type the server name", danger: true, ok: "Remove server", typed: x.server_name, noPaste: true,
    text: `Last check. To remove ${x.server_name} (id ${x.id}), type its whole name below.`,
  });
  if (typed !== x.server_name) return;
  try {
    const r = await api("POST", `/api/manage/servers/${encodeURIComponent(x.id)}/remove`, { confirm: typed });
    toast(`Removed ${r.server_name} from the panel` + (r.not_deleted.length ? `; ${r.not_deleted.length} file(s) couldn't be deleted` : ""), r.not_deleted.length > 0);
    if (state.cur === x.id) state.cur = null;
    await loadMe();
    render();
  } catch (e) { toast(e.message, true); }
}

VIEWS.servers = async (arg) => {
  const r = await api("GET", "/api/manage/servers");
  if (arg === "new" && r.create) return createServer(r.create);
  if (arg) return serverForm(r, arg === "new" || arg === "connect" ? null : r.servers.find((x) => x.id === arg));
  const where = (x) => x.source === "panel" ? tag("added here") : tag("servers file", "warn");
  return h("div", {},
    h("div", { class: "row" }, h("h1", { class: "title" }, "Add or remove servers"),
      r.can_manage ? h("button", { class: "primary", onclick: () => { location.hash = "#/servers/new"; } }, "Add a server") : null),
    r.can_manage ? null : h("div", { class: "notice warn" }, r.why_not),
    h("p", { class: "muted" }, "The Matrix servers this panel manages. Removing one deletes what the panel keeps about it, never the Matrix server itself."),
    table(["Server", "Id", "Synapse address", "Settings from", "Admin key", ""], r.servers.map((x) => h("tr", {},
      h("td", {}, h("b", {}, x.server_name), x.public_host !== x.server_name ? h("div", { class: "muted small" }, "phones use " + x.public_host) : null),
      h("td", { class: "mono" }, x.id),
      h("td", { class: "mono" }, x.synapse_url),
      h("td", {}, where(x)),
      h("td", {}, x.has_key ? tag("saved", "ok") : tag("missing", "bad")),
      h("td", { class: "nowrap" },
        r.can_manage && x.source === "panel" ? h("button", { onclick: () => { location.hash = `#/servers/${encodeURIComponent(x.id)}`; } }, "Edit") : null, " ",
        r.can_manage ? h("button", { class: "danger", disabled: !x.removable, title: x.removable ? null : "The panel's only server: add another one first", onclick: () => removeServer(x) }, "Remove") : null)))),
    r.hidden.length ? h("div", {}, h("h2", {}, "Removed from the panel"),
      h("p", { class: "muted" }, "Servers from the servers file that were removed here. They're still on the server; show one again to manage it (its records start empty)."),
      table(["Server", "Id", ""], r.hidden.map((x) => h("tr", {}, h("td", {}, x.server_name), h("td", { class: "mono" }, x.id),
        h("td", {}, h("button", { onclick: async () => {
          if (!await confirmBox({ title: `Show ${x.server_name} again?`, text: "The panel manages it again, with its admin key from the servers file.", ok: "Show again" })) return;
          try { await api("POST", `/api/manage/servers/${encodeURIComponent(x.id)}/restore`); toast(`${x.server_name} is back`); await loadMe(); render(); } catch (e) { toast(e.message, true); }
        } }, "Show again")))))) : null,
    r.folder ? h("p", { class: "muted small" }, "Servers added here are kept in ", h("span", { class: "mono" }, r.folder), ".") : null);
};

// A new Matrix server on the panel's own machine. Only its name is asked: the machine makes the rest, keys included.
function createServer(c) {
  const body = h("div", {});
  const root = h("div", {}, h("h1", {}, "Add a server"), body);
  const send = async (what, btn, err) => {
    btn.disabled = true; err.replaceChildren();
    try { show((await api("POST", "/api/manage/create", what)).job); }
    catch (e) { err.replaceChildren(h("div", { class: "notice bad", role: "alert" }, e.message)); btn.disabled = false; }
  };
  const form = () => {
    let ip = false;
    const name = h("input", { id: "new-name", class: "wide", placeholder: "For example: friends.example.org", required: true, autocomplete: "off", autocapitalize: "off", spellcheck: "false", "aria-describedby": "new-name-help" });
    const domain = h("div", { class: "field" }, h("label", { for: "new-name" }, "Domain name"),
      h("p", { class: "help", id: "new-name-help" }, "First add a DNS A record for it that points to ", c.public_ip ? h("b", { class: "mono" }, c.public_ip) : "this machine", ". On Cloudflare, choose DNS only."), name);
    const noDomain = h("p", { class: "help", hidden: true }, "People sign in to ", h("b", { class: "mono" }, c.ip_name || ""), " in their Matrix app.");
    const pick = (v) => { ip = v; domain.hidden = v; noDomain.hidden = !v; name.required = !v; };
    const way = (label, v) => h("label", { class: "choice" }, h("input", { type: "radio", name: "address", checked: v === ip, onchange: () => pick(v) }), " " + label);
    const err = h("div", {});
    const btn = h("button", { class: "primary", type: "submit" }, "Create server");
    body.replaceChildren(
      h("p", { class: "muted" }, "Makes a new Matrix server on this machine. The panel can manage it right away, with no other username, password or key."),
      h("form", { class: "server-form", onsubmit: (e) => { e.preventDefault(); send(ip ? { ip: true } : { server_name: name.value.trim() }, btn, err); } },
        h("fieldset", {}, h("legend", {}, "Server name"),
          h("p", { class: "help intro" }, "It's part of every user ID, like @mary:friends.example.org, and can't be changed later."),
          c.ip_name ? h("div", { class: "choices", role: "radiogroup", "aria-label": "Server name" }, way("Use a domain", false), way("No domain", true)) : null,
          domain, noDomain),
        h("p", { class: "help" }, "This takes a minute or two. Calls in progress on your other servers are cut off while the shared services restart."),
        err,
        h("div", { class: "dialog-buttons" }, h("button", { type: "button", onclick: () => { location.hash = "#/servers"; } }, "Cancel"), btn)),
      h("p", { class: "muted" }, "Is the server already running on another machine? ", h("a", { href: "#/servers/connect" }, "Connect it instead"), "."));
  };
  const clear = async () => { try { await api("POST", "/api/manage/create", { clear: true }); form(); } catch (e) { toast(e.message, true); } };
  const show = (job) => {
    if (job.state === "failed") {
      const err = h("div", {});
      const again = h("button", { class: "primary", onclick: () => send({ server_name: job.server_name }, again, err) }, "Try again");
      body.replaceChildren(h("div", { class: "server-form" },
        h("div", { class: "notice bad", role: "alert" }, h("b", {}, `${job.server_name} isn't ready. `), job.error || "Setting it up stopped."),
        job.log.length ? h("pre", { class: "job-log" }, job.log.join("\n")) : null, err,
        h("div", { class: "dialog-buttons" }, h("button", { onclick: clear }, "Use another name"), again)));
      return;
    }
    if (job.state === "done") {
      const open = h("button", { class: "primary", onclick: async () => {
        open.disabled = true;
        try { await api("POST", "/api/manage/create", { clear: true }); } catch (_) { /* only tidying up */ }
        state.cur = job.id; location.hash = link("signup");
      } }, "Invite people");
      body.replaceChildren(h("div", { class: "server-form" },
        h("div", { class: "notice ok", role: "status" }, h("b", {}, `${job.server_name} is ready. `), "Its certificate can take another minute."),
        h("div", { class: "dialog-buttons" }, h("button", { onclick: () => { location.hash = "#/servers"; } }, "All servers"), open)));
      api("GET", "/api/me").then((me) => { state.servers = me.servers || state.servers; }).catch(() => {});
      return;
    }
    const step = h("p", { class: "muted", role: "status" }, "");
    const say = (j) => { const t = (j.step || "Starting") + "…"; if (step.textContent !== t) step.textContent = t; };
    say(job);
    body.replaceChildren(h("div", { class: "server-form" }, h("h2", {}, `Setting up ${job.server_name}`), h("progress", { "aria-label": "Setting up" }), step,
      h("p", { class: "muted small" }, "You can leave this page. Setting up carries on.")));
    const look = async () => {
      if (!root.isConnected) return;
      let j;
      try { j = (await api("GET", "/api/manage/create")).job; } catch (_) { /* the web server restarts on the way: ask again */ }
      if (!root.isConnected) return;
      if (j === null) return form();   // cleared in another tab
      if (j && (j.state === "done" || j.state === "failed")) return show(j);
      if (j) say(j);
      setTimeout(look, 2000);
    };
    setTimeout(look, 2000);
  };
  if (c.job && c.job.state !== "done") show(c.job); else form();
  return root;
}

function serverForm(r, x) {
  if (!r.can_manage) return h("div", { class: "notice warn" }, r.why_not);
  if (x === undefined) return h("div", { class: "notice bad" }, "No such server.");
  const editing = !!x;
  if (editing && x.source !== "panel") return h("div", { class: "notice warn" }, "This server's settings come from the servers file on the server. Change them there (on a node: mx.py).");
  const v = x || { outside_checks: true };
  let n = 0;
  // One setting: its name, what it's for, then the field. opts.example shows as "For example: ..." inside the field.
  const input = (key, label, opts = {}) => {
    const id = "sf-" + (++n);
    const el = h("input", { id, name: key, value: opts.secret ? "" : (v[key] ?? ""), type: opts.secret ? "password" : "text",
      placeholder: opts.example ? "For example: " + opts.example : opts.placeholder || "", "aria-describedby": opts.help ? id + "-help" : null,
      autocomplete: opts.secret ? "new-password" : "off", autocapitalize: "off", spellcheck: "false", required: opts.required || null, class: "wide" });
    return { key, el, nodes: [h("div", { class: "field" }, h("label", { for: id }, label), opts.help ? h("p", { class: "help", id: id + "-help" }, opts.help) : null, el)] };
  };
  const check = (key, label, help) => {
    const id = "sf-" + (++n);
    const el = h("input", { id, type: "checkbox", checked: !!v[key], "aria-describedby": help ? id + "-help" : null });
    return { key, el, check: true, nodes: [h("div", { class: "field" }, h("label", { for: id, class: "check" }, el, " " + label), help ? h("p", { class: "help", id: id + "-help" }, help) : null)] };
  };
  const f = {
    server_name: input("server_name", "Matrix server name", { required: true, example: "chat.example.org", help: "The part after the : in user IDs, like @mary:chat.example.org." }),
    id: editing ? null : input("id", "Short name", { required: true, example: "friends", help: "A short name for the panel's own use: lower-case letters, digits and dashes. It can't be changed later." }),
    synapse_url: input("synapse_url", "Synapse address", { placeholder: "Found automatically", help: "The panel finds this from the server name. Only fill it in if that doesn't work, for example http://127.0.0.1:8008 for a server on this machine." }),
    admin_token: input("admin_token", "Access token", { secret: true, help: "From a server admin account. It's kept on this server and never shown again." }),
    admin_user: input("admin_user", "Admin username", { example: "admin" }),
    admin_password: input("admin_password", "Admin password", { secret: true, help: "Used once, to make the panel its own key. The password isn't saved." }),
    public_host: input("public_host", "Public address for phones", { placeholder: "Same as the server name", help: "Only if phones connect to a different address. Used in invite links." }),
    media_path: input("media_path", "Media folder", { example: "/var/lib/synapse/media_store", help: "Shows its disk space on the Overview. Use the path as the panel sees it." }),
    data_path: input("data_path", "Data folder", { example: "/var/lib/synapse", help: "Shows its disk space on the Overview." }),
    outside_checks: check("outside_checks", "Check daily for Synapse updates and security advisories", "Reads GitHub's public pages. Sends nothing about the server."),
    federation_enabled: check("federation_enabled", "Federation is on in this server's homeserver.yaml"),
    calls_enabled: check("calls_enabled", "This server has voice and video calls", "Shows calls and call warnings on the Overview."),
    livekit_url: input("livekit_url", "LiveKit address", { example: "http://127.0.0.1:7880" }),
    livekit_api_key: input("livekit_api_key", "LiveKit API key"),
    livekit_secret: input("livekit_secret", "LiveKit API secret", { secret: true, help: editing && x.has_livekit_secret ? "One is saved. Leave this empty to keep it." : "Kept on this server and never shown again." }),
    clear_livekit_secret: editing && x.has_livekit_secret ? check("clear_livekit_secret", "Delete the saved LiveKit secret") : null,
    rtc_jwt_url: input("rtc_jwt_url", "Call sign-in service address", { placeholder: "Found automatically", help: "The address of lk-jwt-service, if the panel can't find it from the server's .well-known." }),
    skip_check: check("skip_check", "Save without checking", "Normally the panel tests the address and admin key first, and only saves if they work."),
  };
  // The admin key: one way at a time. Only the chosen way's fields are shown, needed and sent.
  const ways = [editing ? ["keep", "Keep the saved key", []] : null, ["login", "Sign in as an admin", ["admin_user", "admin_password"]],
    ["token", "Paste an access token", ["admin_token"]]].filter(Boolean);
  let way = ways[0][0];
  const wayFields = {};
  const pickWay = (w) => {
    way = w;
    for (const [name, , keys] of ways) {
      wayFields[name].hidden = name !== w;
      for (const k of keys) { f[k].el.required = name === w; f[k].el.disabled = name !== w; }
    }
  };
  const keyChoice = [h("div", { class: "choices", role: "radiogroup", "aria-label": "How to give the admin key" }, ways.map(([name, label]) => h("label", { class: "choice" },
    h("input", { type: "radio", name: "admin_way", value: name, checked: name === way, onchange: () => pickWay(name) }), " " + label))),
    ways.map(([name, , keys]) => wayFields[name] = h("div", {}, keys.flatMap((k) => f[k].nodes)))].flat();
  pickWay(way);
  const err = h("div", {});
  const btn = h("button", { class: "primary", type: "submit" }, editing ? "Save changes" : "Check and add");
  const nodes = (keys) => keys.flatMap((k) => f[k] ? f[k].nodes : []);
  const group = (title, intro, ...kids) => h("fieldset", {}, h("legend", {}, title), intro ? h("p", { class: "help intro" }, intro) : null, kids.flat());
  const more = (title, hint, ...keys) => h("details", {}, h("summary", {}, title, h("span", {}, hint)), nodes(keys));
  const addressBox = more("Synapse address", "Found automatically", "synapse_url");
  return h("div", {},
    h("h1", {}, editing ? `Edit ${x.server_name}` : r.create ? "Connect a server from another machine" : "Add a server"),
    editing ? h("p", { class: "muted" }, "Id ", h("span", { class: "mono" }, x.id), ". Its records (activity log, figures, invite notes) stay as they are.")
      : h("p", { class: "muted" }, "Connect a Matrix server that's already running, so you can manage it here. It needs an admin sign-in once, to show that the server is yours."),
    h("form", {
      class: "server-form",
      onsubmit: async (e) => {
        e.preventDefault(); err.replaceChildren(); btn.disabled = true;
        const body = {};
        for (const it of Object.values(f)) if (it) body[it.key] = it.check ? it.el.checked : it.el.disabled ? "" : it.el.value.trim();
        try {
          const res = await api("POST", editing ? `/api/manage/servers/${encodeURIComponent(x.id)}` : "/api/manage/servers", body);
          f.admin_token.el.value = f.admin_password.el.value = f.livekit_secret.el.value = "";
          toast((editing ? "Saved " : "Added ") + res.server_name + (res.checked ? ` (Synapse ${(res.checked.synapse || "").split(" ")[0]}, key of ${res.checked.user_id})` : " (not checked)"));
          await loadMe();
          if (!editing) state.cur = res.id;
          location.hash = "#/servers";
          render();
        } catch (ex) { err.replaceChildren(h("div", { class: "notice bad" }, ex.message)); btn.disabled = false; if (ex.message.includes("Synapse address")) addressBox.open = true; err.scrollIntoView({ block: "nearest" }); }
      },
    },
      group("Server", null, nodes(["server_name", "id"])),
      group("Admin key", "The panel manages the server with the key of one of its admin accounts.", keyChoice),
      group("Optional settings", "You can skip these and change them later.",
        addressBox,
        more("Public address", "If phones use another address", "public_host"),
        more("Calls", "LiveKit, for live call numbers", "calls_enabled", "livekit_url", "livekit_api_key", "livekit_secret", "clear_livekit_secret", "rtc_jwt_url"),
        more("Disk space", "Folders to watch", "media_path", "data_path"),
        more("Updates and federation", "Daily checks", "outside_checks", "federation_enabled"),
        more("If the server is offline now", "Save without checking", "skip_check")),
      err,
      h("div", { class: "dialog-buttons" }, h("button", { type: "button", onclick: () => { location.hash = "#/servers"; } }, "Cancel"), btn)));
}

start();
