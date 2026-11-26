// Accounts and saved reports. Sign in, save each finished session to the account,
// list the account's reports and reopen one in the same Summary view (app.js), so
// its charts and PDF / CSV / PNG downloads work as they did on the day.
// Uses $, app, showScreen and showView from app.js; text goes in with textContent.
"use strict";

const account = {
  user: null,          // {id, username} while signed in
  creating: false,     // the form is in "create account" mode
  pending: [],         // finished sessions not yet stored (kept for retry)
  saving: false,
};

async function api(path, body) {
  const options = { cache: "no-store" };
  if (body !== undefined) {
    options.method = "POST";
    options.headers = { "Content-Type": "application/json", "X-Cuore-Client": "1" };
    options.body = JSON.stringify(body);
  }
  const r = await fetch(path, options).catch(() => null);
  if (!r) return { ok: false, status: 0, data: { error: "Can't reach the CUORE server." } };
  const data = await r.json().catch(() => ({}));
  if (!r.ok && !data.error) data.error = `The CUORE server answered ${r.status}.`;
  return { ok: r.ok, status: r.status, data };
}

// ---------------------------------------------------------------- signing in and out

function setUser(user) {
  account.user = user;
  for (const el of document.querySelectorAll("[data-who]")) el.textContent = user ? user.username : "";
  $("start-account").hidden = !user;
}

// On load, and after pairing in home Wi-Fi mode (401 = this device isn't paired yet).
async function refreshAccount() {
  const r = await api("/api/account");
  if (r.status === 401) { setUser(null); showPairForm(true); showScreen("start"); return; }
  if (r.ok && r.data.user) { signedIn(r.data.user); return; }
  showAuth(r.ok ? "" : r.data.error);
}

function showAuth(message) {
  setUser(null);
  setAuthMode(false);
  $("auth-error").textContent = message || "";
  $("auth-error").hidden = !message;
  showScreen("auth");
  $("auth-user").focus();
}

function setAuthMode(creating) {
  account.creating = creating;
  $("auth-title").textContent = creating ? "Create account" : "Sign in";
  $("btn-auth").textContent = creating ? "Create Account" : "Sign In";
  $("auth-switch-text").textContent = creating ? "Already have an account?" : "New to CUORE?";
  $("btn-auth-switch").textContent = creating ? "Sign In" : "Create an Account";
  $("auth-again-wrap").hidden = !creating;
  $("auth-again").required = creating;
  $("auth-pass").autocomplete = creating ? "new-password" : "current-password";
  $("auth-pass").minLength = creating ? 8 : 0;
  $("auth-pass").placeholder = creating ? "At least 8 characters" : "";
  $("auth-pass").value = $("auth-again").value = "";
  $("auth-error").hidden = true;
}

async function submitAuth() {
  const username = $("auth-user").value.trim(), password = $("auth-pass").value;
  const fail = (text) => { $("auth-error").textContent = text; $("auth-error").hidden = false; };
  if (account.creating && password !== $("auth-again").value) { fail("The two passwords don't match."); return; }
  $("btn-auth").disabled = true;
  const r = await api(`/api/account/${account.creating ? "register" : "login"}`, { username, password });
  $("btn-auth").disabled = false;
  if (r.status === 401) { refreshAccount(); return; }       // the pairing lapsed: pair again first
  if (!r.ok) { fail(r.data.error); return; }
  $("auth-pass").value = $("auth-again").value = "";
  signedIn(r.data.user);
}

function signedIn(user) {
  setUser(user);
  // Nothing from one account stays on screen, or waits to be saved, under another.
  if (app.ownerId !== null && app.ownerId !== user.id) clearSession();
  account.pending = account.pending.filter((p) => p.user_id === user.id);
  if (app.sessionEnded && app.sessionStart) {                // signed in again to finish saving
    showScreen("app"); showView("summary");
  } else showScreen("start");
  flushSaves();
}

function clearSession() {
  app.sessionStart = app.sessionEnd = app.sessionId = app.last = app.ownerId = null;
  app.sessionEnded = false;
  app.saved = false;
  app.history = []; app.events = []; app.exercises = [];
  resetNotices();
  $("save-bar").hidden = true;
  $("report-list").replaceChildren();
}

async function signOut() {
  if (account.pending.length && !window.confirm("A report hasn't been saved yet and will be lost. Sign out anyway?")) return;
  const r = await api("/api/account/logout", {});
  if (!r.ok && r.status !== 401) { window.alert(`Couldn't sign out. ${r.data.error}`); return; }
  account.pending = [];
  clearSession();
  refreshAccount();
}

// ---------------------------------------------------------------- saving a finished session

app.ownerId = null;
app.saved = false;

function newSessionRecord() {
  app.ownerId = account.user ? account.user.id : null;
  app.saved = false;
  // 32 random hex characters (getRandomValues works on every page, secure or not)
  app.clientId = [...crypto.getRandomValues(new Uint8Array(16))].map((b) => b.toString(16).padStart(2, "0")).join("");
  $("save-bar").hidden = true;
}

// Everything the Summary view needs to draw this session again, copied now.
function sessionRecord() {
  const S = summaryData(), last = app.last || {}, b = last.baseline || null;
  return JSON.parse(JSON.stringify({
    user_id: app.ownerId,
    client_id: app.clientId,
    started_at: app.sessionStart / 1000,
    ended_at: app.sessionEnd / 1000,
    quick: app.quick,
    summary: {
      hr_avg: S.hrMean,
      br_avg: S.brMean,
      blink_avg: S.blinkValue,
      calm_pct: S.judged.length ? (S.calm / S.judged.length) * 100 : null,
      findings: findings(S, b || {}),
    },
    session: {
      history: app.history,
      events: app.events,
      exercises: app.exercises,
      baseline: b,
      signal_quality_threshold: last.signal_quality_threshold ?? null,
    },
  }));
}

function saveSession() {
  if (app.ownerId === null) return;
  if (!app.history.length) { showSave("Nothing to save: no readings arrived in this session.", ""); return; }
  account.pending.push(sessionRecord());
  flushSaves();
}

function showSave(text, state, retry) {
  $("save-bar").hidden = !text;
  $("save-bar").dataset.state = state;
  $("save-text").textContent = text;
  $("btn-save-retry").hidden = !retry;
  $("btn-save-retry").textContent = retry || "";
}

async function flushSaves() {
  if (account.saving || !account.pending.length) return;
  account.saving = true;
  showSave("Saving to your reports…", "");
  while (account.pending.length) {
    const record = account.pending[0];
    const r = await api("/api/reports", record);
    if (r.ok) {
      account.pending = account.pending.filter((p) => p !== record);
      showSave("Saved to your reports.", "ok");
    } else if (r.status === 400 || r.status === 413) {        // retrying can't help; keep the downloads
      account.pending = account.pending.filter((p) => p !== record);
      showSave(`Not saved. ${r.data.error} Use Download Report to keep a copy.`, "bad");
    } else if (r.status === 403 || r.status === 409) {        // signed out, or another account signed in
      showSave("Not saved yet: sign in again to save this report.", "bad", "Sign In");
      break;
    } else {
      showSave(`Not saved yet. ${r.data.error}`, "bad", "Try Again");
      break;
    }
  }
  account.saving = false;
}

function retrySave() {
  if ($("btn-save-retry").textContent === "Sign In") showAuth("");
  else flushSaves();
}

// ---------------------------------------------------------------- my reports

async function openReports() {
  showScreen("reports");
  $("report-list").replaceChildren();
  $("reports-status").textContent = "Loading…";
  const r = await api("/api/reports");
  if (r.status === 403 || r.status === 401) { refreshAccount(); return; }
  if (!r.ok) { $("reports-status").textContent = r.data.error; return; }
  const waiting = account.pending.length ? " A finished session is still waiting to be saved." : "";
  $("reports-status").textContent = (r.data.reports.length ? "" : "No saved reports yet. Finish a session and it will appear here.") + waiting;
  $("report-list").replaceChildren(...r.data.reports.map(reportItem));
  if (account.pending.length) flushSaves();
}

const dateTime = (seconds) => new Date(seconds * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });

function reportItem(rep) {
  const li = document.createElement("li");
  const title = document.createElement("b"), nums = document.createElement("span");
  const when = dateTime(rep.started_at);
  if (rep.deleted_at !== null) {                    // only the marker is left: nothing to open
    li.className = "report-deleted";
    title.textContent = `Report from ${when}`;
    nums.textContent = `Deleted ${dateTime(rep.deleted_at)}`;
    li.append(title, nums);
    return li;
  }
  li.className = "report-row";
  const btn = document.createElement("button"), del = document.createElement("button");
  btn.type = "button"; btn.className = "report-item";
  title.textContent = `${when} · ${rep.quick ? "Quick read" : "Session"} of ${mmss(rep.ended_at - rep.started_at)}`;
  const v = (x, d, unit) => (x === null ? "--" : x.toFixed(d) + unit);
  nums.textContent = `Heart ${v(rep.hr_avg, 0, " bpm")} · Breathing ${v(rep.br_avg, 1, " /min")} · Blinks ${v(rep.blink_avg, 0, " /min")} · Calm ${v(rep.calm_pct, 0, " %")}`;
  btn.append(title, nums);
  btn.addEventListener("click", () => openReport(rep.id));
  del.type = "button"; del.className = "btn btn-ghost btn-sm report-delete";
  del.textContent = "Delete";
  del.setAttribute("aria-label", `Delete the report from ${when}`);
  del.addEventListener("click", () => deleteReport(rep.id, when, del));
  li.append(btn, del);
  return li;
}

async function deleteReport(id, when, button) {
  if (!window.confirm(`Delete the report from ${when}?\n\nIts readings and summary are erased and can't be brought back. Your list will still show that a report from this date was deleted.`)) return;
  button.disabled = true;
  const r = await api(`/api/reports/${id}/delete`, {});
  if (r.status === 403 || r.status === 401) { refreshAccount(); return; }
  if (!r.ok && r.status !== 404) {                  // 404: already gone, so just reload the list
    button.disabled = false;
    $("reports-status").textContent = `Not deleted. ${r.data.error}`;
    return;
  }
  openReports();
}

async function openReport(id) {
  $("reports-status").textContent = "Opening…";
  const r = await api(`/api/reports/${id}`);
  if (r.status === 403 || r.status === 401) { refreshAccount(); return; }
  if (!r.ok) { $("reports-status").textContent = r.data.error; return; }
  const rep = r.data.report, s = rep.session;
  clearSession();
  app.ownerId = account.user.id;
  app.saved = true;
  app.sessionEnded = true;
  app.sessionStart = rep.started_at * 1000;
  app.sessionEnd = rep.ended_at * 1000;
  app.quick = rep.quick;
  app.history = s.history;
  app.events = s.events;
  app.exercises = s.exercises;
  app.last = { baseline: s.baseline, signal_quality_threshold: s.signal_quality_threshold };
  $("banner").hidden = true;
  $("quick-bar").hidden = true;
  $("dl-status").textContent = "";
  $("screen-app").classList.add("ended", "saved");
  showScreen("app");
  showView("summary");
}

// ---------------------------------------------------------------- wiring

document.addEventListener("DOMContentLoaded", () => {
  $("auth-form").addEventListener("submit", (e) => { e.preventDefault(); submitAuth(); });
  $("btn-auth-switch").addEventListener("click", () => setAuthMode(!account.creating));
  for (const b of document.querySelectorAll("[data-signout]")) b.addEventListener("click", signOut);
  $("btn-my-reports").addEventListener("click", openReports);
  $("btn-reports").addEventListener("click", openReports);
  $("btn-reports-new").addEventListener("click", () => { app.sessionStart = null; showScreen("start"); });
  $("btn-save-retry").addEventListener("click", retrySave);
  window.addEventListener("beforeunload", (e) => {
    if (account.pending.length) { e.preventDefault(); e.returnValue = ""; }
  });
  refreshAccount();
});
