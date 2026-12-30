"use strict";
// matrix-panel page. No libraries. Text from the server always goes in with textContent, never as HTML.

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

async function api(method, path, body) {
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

// A confirmation dialog. `typed` asks the admin to type a word to confirm dangerous actions.
function confirmBox({ title, text, ok = "OK", danger = false, typed = null, input = null }) {
  return new Promise((resolve) => {
    const field = (typed || input) ? h("input", { placeholder: typed || input.placeholder || "", "aria-label": typed ? `Type ${typed}` : (input.label || "Value") }) : null;
    const d = h("dialog", {},
      h("h2", {}, title),
      text ? h("p", {}, text) : null,
      typed ? h("label", {}, `Type ${typed} to confirm`) : input ? h("label", {}, input.label) : null,
      field,
      h("div", { class: "dialog-buttons" },
        h("button", { onclick: () => { d.close(); resolve(null); } }, "Cancel"),
        h("button", {
          class: danger ? "danger" : "primary",
          onclick: () => {
            if (typed && field.value.trim() !== typed) { field.focus(); return; }
            d.close(); resolve(field ? field.value.trim() : true);
          },
        }, ok)));
    d.addEventListener("close", () => setTimeout(() => d.remove(), 50));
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

const state = { me: null, server: "" };

const PAGES = [
  ["overview", "Overview"], ["signup", "Sign-up & invites"], ["users", "Users"], ["rooms", "Rooms"],
  ["reports", "Reports"], ["announce", "Announcements"], ["media", "Media"], ["calls", "Calls"], null,
  ["tracking", "User tracking"], ["versions", "Specs & versions"], ["federation", "Federation"], ["activity", "Activity log"],
];

function route() {
  const [page, ...rest] = location.hash.replace(/^#\/?/, "").split("/");
  return { page: page || "overview", arg: rest.length ? decodeURIComponent(rest.join("/")) : null };
}

window.addEventListener("hashchange", () => render());

async function start() {
  try { const me = await api("GET", "/api/me"); state.me = me.user_id; state.server = me.server_name || ""; } catch (_) { state.me = null; }
  render();
}

function render() {
  const app = document.getElementById("app");
  app.replaceChildren();
  if (!state.me) { app.append(loginView()); return; }
  const { page, arg } = route();
  const main = h("main", {}, h("p", { class: "loading" }, "Loading…"));
  const nav = h("nav", { "aria-label": "Sections" },
    h("div", { class: "brand" }, "Matrix panel", h("small", {}, state.server)),
    PAGES.map((p) => p ? h("a", { href: "#/" + p[0], class: p[0] === page || (page === "user" && p[0] === "users") ? "on" : "" }, p[1]) : h("div", { class: "sep" })),
    h("div", { class: "sep" }),
    h("div", { class: "me" }, state.me),
    h("a", { href: "#", onclick: async (e) => { e.preventDefault(); try { await api("POST", "/api/logout"); } catch (_) { } state.me = null; render(); } }, "Sign out"));
  app.append(h("div", { class: "layout" }, nav, main));
  const view = VIEWS[page] || VIEWS.overview;
  Promise.resolve(view(arg)).then((el) => main.replaceChildren(el)).catch((e) => main.replaceChildren(h("div", { class: "notice bad" }, e.message)));
}

function loginView() {
  const user = h("input", { id: "u", autocomplete: "username", required: true });
  const pass = h("input", { id: "p", type: "password", autocomplete: "current-password", required: true });
  const err = h("div", {});
  const btn = h("button", { class: "primary", type: "submit" }, "Sign in");
  const form = h("form", {
    class: "box login",
    onsubmit: async (e) => {
      e.preventDefault(); btn.disabled = true; err.replaceChildren();
      try {
        const r = await api("POST", "/api/login", { user: user.value, password: pass.value });
        pass.value = ""; state.me = r.user_id;
        const me = await api("GET", "/api/me"); state.server = me.server_name;
        render();
      } catch (ex) { err.replaceChildren(h("div", { class: "notice bad" }, ex.message)); btn.disabled = false; }
    },
  },
    h("h1", {}, "Matrix panel"),
    h("p", { class: "muted" }, "Sign in with a Matrix server admin account."),
    err,
    h("label", { for: "u" }, "Username"), user,
    h("label", { for: "p" }, "Password"), pass,
    btn);
  setTimeout(() => user.focus(), 0);
  return form;
}

// ---------- views ----------

const VIEWS = {};

VIEWS.overview = async () => {
  const o = await api("GET", "/api/overview");
  const stat = (num, label, href) => h(href ? "a" : "div", { class: "card stat", href }, h("div", { class: "num" }, num), h("div", { class: "label" }, label));
  return h("div", {},
    h("h1", {}, "Overview"),
    o.notices.map((n) => h("div", { class: "notice " + n.level }, n.text)),
    h("div", { class: "cards" },
      stat(fmt.num(o.users), "People", "#/users"),
      stat(o.active_week === null ? "—" : fmt.num(o.active_week), "Active this week", "#/tracking"),
      stat(fmt.num(o.rooms), o.unencrypted_rooms ? `Rooms · ${o.unencrypted_rooms} not encrypted` : "Rooms · all encrypted", "#/rooms"),
      stat(o.signup_locked ? "Locked" : "Open", `Sign-up · ${o.valid_invites} valid invite(s)`, "#/signup"),
      stat(fmt.bytes(o.media_bytes), "Media stored", "#/media"),
      o.calls ? stat(o.calls.configured && !o.calls.error ? fmt.num(o.calls.active) : "—",
        !o.calls.configured ? "Active calls · not set up" : o.calls.error ? "Active calls · can't read" : `Active calls · ${fmt.num(o.calls.participants)} people`, "#/calls") : null),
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
    h("td", { class: "small" }, t.used_by.length ? t.used_by.map((u) => h("div", {}, h("a", { href: "#/user/" + encodeURIComponent(u) }, u)))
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
    const rows = r.users.map((u) => h("tr", { class: "click", onclick: () => { location.hash = "#/user/" + encodeURIComponent(u.name); } },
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
  const buttons = u.deactivated ? [] : [
    u.admin
      ? h("button", { disabled: u.is_me, onclick: () => ask("Remove admin?", "They will no longer be able to manage the server.", "unadmin") }, "Remove admin")
      : h("button", { onclick: () => ask("Make admin?", "They will be able to manage the server, including this panel.", "admin") }, "Make admin"),
    h("button", { onclick: () => ask("Reset their password?", "A new password is made and shown once. All their devices are signed out. A PeerChat user who set a safety phrase will need it changed again in the app.", "reset_password") }, "Reset password"),
  ];
  const rules = u.deactivated || u.removing || u.is_me ? null : h("div", { class: "box mt" },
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
    h("p", {}, h("a", { href: "#/users" }, "← Users")),
    h("h1", {}, u.displayname || uid),
    h("p", { class: "mono muted" }, uid),
    h("p", {}, u.admin ? tag("admin", "ok") : null, u.locked ? tag("banned", "bad") : null, u.suspended ? tag("muted", "warn") : null,
      u.deactivated ? tag("deactivated", "bad") : null, u.shadow_banned ? tag("shadow-banned", "warn") : null),
    h("div", { class: "cards" },
      h("div", { class: "card" }, h("div", { class: "num" }, fmt.day(u.creation_ts)), h("div", { class: "label" }, "Joined")),
      h("div", { class: "card" }, h("div", { class: "num" }, fmt.ago(u.last_seen_ts)), h("div", { class: "label" }, "Last seen")),
      h("div", { class: "card" }, h("div", { class: "num" }, fmt.num(u.joined_rooms)), h("div", { class: "label" }, "Rooms")),
      h("div", { class: "card" }, h("div", { class: "num" }, fmt.bytes(u.media_bytes)), h("div", { class: "label" }, `${fmt.num(u.media_count)} uploads`))),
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
      h("td", {}, h("button", { class: "danger", onclick: () => ask("Remove this device?", "It is signed out straight away.", "delete_device", { device_id: d.device_id }) }, "Remove"))))) : h("p", { class: "muted" }, "No devices."),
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
      h("td", {}, h("a", { href: "#/user/" + encodeURIComponent(x.sender) }, x.sender), h("div", { class: "muted small" }, "in ", x.name || x.canonical_alias || x.room_id)),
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
      h("td", {}, h("a", { href: "#/user/" + encodeURIComponent(u.user_id) }, u.displayname || u.user_id), h("div", { class: "mono muted" }, u.user_id)),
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
  const sc = r.selfcheck;
  return h("div", {}, h("h1", {}, "Federation"),
    r.enabled ? h("div", { class: "notice" }, "Federation is on: other Matrix servers can talk to this one.")
      : h("div", { class: "notice ok" }, "Federation is off. This is a private server; other Matrix servers can't reach its people."),
    h("h2", {}, "Our setup"),
    sc ? table(["Check", "Result"], sc.results.map((c) => h("tr", {}, h("td", {}, c.name), h("td", {}, tag(c.ok ? "pass" : "fail", c.ok ? "ok" : "bad"), " ", c.detail))))
      : h("p", { class: "muted" }, "Not checked yet."),
    sc ? h("p", { class: "muted small" }, "Checked " + fmt.ago(sc.ts)) : null,
    h("h2", {}, `Other servers (${r.destinations.length})`),
    r.destinations.length ? table(["Server", "Software", "Status", ""], r.destinations.map((d) => h("tr", {},
      h("td", {}, d.destination, h("div", { class: "muted small" }, "first seen " + fmt.day(d.first_seen))),
      h("td", {}, d.software ? `${d.software} ${d.version || ""}` : "—"),
      h("td", {},
        d.retry_last_ts ? tag("retrying", "warn") : tag("ok", "ok"),
        d.reachable === 0 ? tag("unreachable", "bad") : null,
        d.failure_ts ? h("div", { class: "muted small" }, "failing since " + fmt.date(d.failure_ts)) : null,
        d.error ? h("div", { class: "muted small" }, d.error) : null),
      h("td", {}, d.retry_last_ts ? h("button", { onclick: async () => { try { await api("POST", `/api/federation/${encodeURIComponent(d.destination)}/reset`); toast("Retrying in the background"); } catch (e) { toast(e.message, true); } } }, "Retry now") : null))))
      : h("p", { class: "muted" }, r.enabled ? "No other servers have connected yet." : "None: federation is off."),
    h("p", { class: "muted small" }, "To block or allow a whole server, edit federation_domain_whitelist in homeserver.yaml (a settings editor comes in phase 2)."));
};

VIEWS.activity = async () => {
  const r = await api("GET", "/api/activity");
  return h("div", {}, h("h1", {}, "Activity log"), h("p", { class: "muted" }, "Everything done in this panel."),
    r.items.length ? table(["When", "Who", "What", "Target", ""], r.items.map((x) => h("tr", {},
      h("td", { class: "small" }, fmt.date(x.ts)), h("td", { class: "small" }, x.admin), h("td", {}, x.action),
      h("td", { class: "mono" }, x.target || ""), h("td", { class: "small muted" }, x.detail || "")))) : h("p", { class: "muted" }, "Nothing yet."));
};

start();
