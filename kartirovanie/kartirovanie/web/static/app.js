// Автосохранение полей бланка. Каждое поле с data-save сохраняется само:
// текст — через 0,7 с после ввода и при уходе из поля, переключатели и списки — сразу.
//
// Чтобы ничего не терялось на выезде (плохая сеть, перезапуск сайта, iOS выгрузил вкладку):
// • каждое введённое значение сразу лежит в памяти телефона (localStorage, «kart-unsaved»),
//   пока сервер не ответит «сохранено»;
// • нет связи, сбой сервера или запрос завис дольше 15 с — повтор сам через 2, 4, 8… 30 с,
//   при появлении сети и при возврате в Safari;
// • страницу закрыли или вкладку выгрузили — при следующем открытии любой страницы сайта
//   несохранённое возвращается в поле и отправляется;
// • по одному полю за раз идёт один запрос: старое значение не затрёт новое;
// • Safari свернули (камера, звонок) — отправляем сразу, не ждём 0,7 с;
// • «Сохранено ✓» вверху — только когда сохранено всё;
// • вход истёк (сайт в интернете с паролем) — значения остаются в телефоне, вверху ссылка «Войти»,
//   после входа страница откроется снова и досохранит их сама.
"use strict";

const STORE = "kart-unsaved";
const KEEP_DAYS = 14;               // несохранённое старше — уже не отправляем
const WAIT_MS = 15000;              // запрос без ответа дольше — считаем, что связи нет, и повторяем
const timers = new Map();           // поле → отложенное сохранение текста
const jobs = new Map();             // «адрес|поле» → состояние сохранения (одно на поле)
let touched = false;                // на этой странице что-то сохраняли — можно показывать «Сохранено ✓»

const keyOf = (el) => el.dataset.save + "|" + el.dataset.field;

// ---------- память телефона: несохранённые значения ----------

function drafts() {
  try { return JSON.parse(localStorage.getItem(STORE)) || {}; } catch (_) { return {}; }
}
function writeDrafts(d) {
  try {
    if (Object.keys(d).length) localStorage.setItem(STORE, JSON.stringify(d));
    else localStorage.removeItem(STORE);
  } catch (_) { /* приватный режим: работаем без памяти телефона */ }
}
function keepDraft(url, field, value) {
  const d = drafts();
  d[url + "|" + field] = { url, field, value, at: Date.now() };
  writeDrafts(d);
}
function dropDraft(key, value) {    // только если с тех пор не ввели другое
  const d = drafts();
  if (d[key] && d[key].value === value) { delete d[key]; writeDrafts(d); }
}

// ---------- что видно на странице ----------

function setStatus(text, cls) {
  const s = document.getElementById("save-status");
  if (s) { s.textContent = text; s.className = "save-status " + (cls || ""); }
}

function needLogin(n) {
  const s = document.getElementById("save-status");
  if (!s) return;
  s.className = "save-status err";
  s.textContent = `Вход истёк — не сохранено: ${n}, но всё в памяти телефона. `;
  const a = document.createElement("a");
  a.href = "/login?next=" + encodeURIComponent(location.pathname + location.search);
  a.textContent = "Войти";
  s.appendChild(a);
}

function status() {
  let busy = timers.size, net = 0, bad = 0, auth = 0;
  for (const j of jobs.values()) {
    if (j.busy) busy++;
    if (j.failed === "net") net++;
    else if (j.failed === "bad") bad++;
    else if (j.failed === "auth") auth++;
  }
  if (auth) needLogin(auth);
  else if (net) setStatus(`Нет связи — не сохранено: ${net}. Повторяю сам`, "err");
  else if (bad) setStatus(`Не сохранено: ${bad} — см. поле с ошибкой`, "err");
  else if (busy) setStatus("Сохраняю…", "busy");
  else if (touched) setStatus("Сохранено ✓", "ok");
}

function msgFor(el) {
  if (el.dataset.msgTarget) return document.querySelector(el.dataset.msgTarget);
  const holder = el.closest("[data-row]") || el.closest("[data-msg]");
  return holder ? holder.querySelector(":scope > .msg") : null;
}

function showMsg(el, text, kind) {
  const m = msgFor(el);
  if (!m) return;
  m.textContent = text || "";
  m.className = "msg " + (text ? kind : "");
}

function mirror(el, value) {
  // название аптеки / помещения сразу видно в заголовках и списках
  if (!el.dataset.mirror) return;
  document.querySelectorAll(el.dataset.mirror).forEach((t) => {
    t.textContent = value || t.dataset.fallback || "";
  });
}

function radios(url, field) {
  return document.querySelectorAll(`input[type=radio][data-save="${url}"][data-field="${field}"]`);
}

function valueOf(el) {
  if (el.type === "radio") {
    const on = [...radios(el.dataset.save, el.dataset.field)].find((r) => r.checked);
    return on ? on.value : "";
  }
  return el.value;
}

// ---------- сохранение ----------

function save(el, final) {
  clearTimeout(timers.get(el));
  timers.delete(el);
  const key = keyOf(el), value = valueOf(el);
  let j = jobs.get(key);
  if (!final && j && !j.failed && j.value === value) return j.busy || Promise.resolve();
  if (!j) jobs.set(key, (j = { url: el.dataset.save, field: el.dataset.field, wait: 0 }));
  j.el = el;
  j.value = value;
  j.final = j.final || final;
  keepDraft(j.url, j.field, value);
  if (j.busy) { j.again = true; status(); return j.busy; }   // дождёмся ответа на прошлое значение
  return send(key);
}

function send(key) {
  const j = jobs.get(key);
  clearTimeout(j.retry);
  j.retry = null;
  j.again = false;
  const { el, value } = j, final = j.final;
  j.final = false;
  touched = true;
  const ctrl = window.AbortController ? new AbortController() : null;
  const stop = ctrl && setTimeout(() => ctrl.abort(), WAIT_MS);   // плохой Wi‑Fi: запрос может висеть минутами
  j.busy = fetch(j.url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ field: j.field, value }),
    keepalive: true,                // уйдёт, даже если страницу закрывают
    signal: ctrl ? ctrl.signal : undefined,
  })
    .then(async (r) => {
      const data = await r.json().catch(() => null);
      if (r.status === 401) throw Object.assign(new Error("вход истёк"), { auth: true });
      if (r.status >= 500 || !data) throw new Error("сбой сервера");   // перезапуск — повторим
      return { r, data };
    })
    .then(({ r, data }) => {
      j.wait = 0;
      if (!r.ok || !data.ok) {
        // сервер отказал: значение неверное или строку удалили — повтор не поможет, сообщение под полем
        j.failed = "bad";
        dropDraft(key, value);
        if (el) {
          el.classList.add("bad");
          showMsg(el, data.error || "Не сохранилось", "err");
        }
        return;
      }
      j.failed = false;
      dropDraft(key, value);
      if (!el || j.again) return;   // пока шёл запрос, ввели новое — покажем по его ответу
      el.classList.remove("bad");
      // нормализованное значение (например «+20°C» → «20») — когда пользователь закончил ввод
      if (final && document.activeElement !== el && el.type !== "radio" && el.tagName !== "SELECT") {
        el.value = data.value;
        j.value = data.value;
      }
      mirror(el, data.value);
      const row = el.closest("[data-row]") || document;
      for (const [field, v] of Object.entries(data.set || {})) {
        const t = row.querySelector(`[data-field="${field}"]`);
        if (!t) continue;
        t.value = v;
        const tj = jobs.get(keyOf(t));
        if (tj && !tj.busy) tj.value = v;
      }
      // в строке логгера сообщение общее: не стираем предупреждение о логгере при правке других полей
      const w = (data.warnings || []).join("\n");
      const m = msgFor(el);
      if (w || el.dataset.field === "logger" || !el.closest("[data-row]") || (m && m.classList.contains("err"))) {
        showMsg(el, w, "warn");
      }
      // режим «на тёплое / на холодное» меняет вид карточек холодильников — показать заново
      if (el.dataset.field === "season") flush().then(() => location.reload());
    })
    .catch((e) => {
      if (e && e.auth) {
        // вход истёк: значение остаётся в памяти телефона, отправится после входа
        j.failed = "auth";
        if (el) showMsg(el, "Вход истёк. Значение не потеряно — войдите (ссылка вверху), и оно отправится само.", "err");
        return;
      }
      // нет связи или сайт перезапускается: значение в памяти телефона, повторим сами
      j.failed = "net";
      j.wait = Math.min(j.wait ? j.wait * 2 : 2000, 30000);
      j.retry = setTimeout(() => { if (!j.busy) send(key); }, j.wait);
      if (el) showMsg(el, "Нет связи. Значение не потеряно — отправлю само, когда связь появится.", "err");
    })
    .finally(() => {
      clearTimeout(stop);
      j.busy = null;
      if (j.again) send(key);
      status();
    });
  status();
  return j.busy;
}

function flush() {
  for (const el of [...timers.keys()]) save(el, true);
  return Promise.allSettled([...jobs.values()].map((j) => j.busy).filter(Boolean));
}

function retryNow() {
  for (const [key, j] of jobs) if ((j.failed === "net" || j.failed === "auth") && !j.busy) send(key);
}

// Несохранённое с прошлого раза (вкладку закрыли, iOS её выгрузил, не было связи):
// поле есть на странице — вернуть в него и отправить; нет — отправить так.
function restore() {
  const old = Date.now() - KEEP_DAYS * 864e5;
  let n = 0;
  for (const [key, x] of Object.entries(drafts())) {
    if (!x || !/^\/api\/\w+\/\d+$/.test(x.url) || !/^\w+$/.test(x.field) || !(x.at > old)) {
      const d = drafts(); delete d[key]; writeDrafts(d);      // испорчено или слишком старое
      continue;
    }
    if (jobs.has(key)) continue;
    const els = document.querySelectorAll(`[data-save="${x.url}"][data-field="${x.field}"]`);
    if (!els.length) {
      jobs.set(key, { url: x.url, field: x.field, value: x.value, el: null, wait: 0 });
      send(key);
      n++;
      continue;
    }
    const el = els[0];
    if (el.type === "radio") {
      if (valueOf(el) === x.value) { dropDraft(key, x.value); continue; }
      els.forEach((r) => { r.checked = r.value === x.value; r.dataset.was = r.checked ? "1" : "0"; });
    } else {
      if (el.value === x.value) { dropDraft(key, x.value); continue; }   // уже дошло
      el.value = x.value;
      mirror(el, x.value);
    }
    save(el, true);
    n++;
  }
  if (n) setStatus(`Отправляю несохранённое с прошлого раза: ${n}`, "busy");
}

document.addEventListener("input", (e) => {
  const el = e.target;
  if (!el.dataset || !el.dataset.save || el.type === "radio" || el.tagName === "SELECT") return;
  mirror(el, el.value);
  keepDraft(el.dataset.save, el.dataset.field, el.value);   // до отправки — уже в памяти телефона
  clearTimeout(timers.get(el));
  timers.set(el, setTimeout(() => save(el, false), 700));
  status();
});

document.addEventListener("change", (e) => {
  const el = e.target;
  if (!el.dataset || !el.dataset.save || el.type === "radio") return;
  save(el, true);
});

// Переключатели: повторное нажатие на выбранный вариант снимает выбор.
document.addEventListener("click", (e) => {
  const el = e.target;
  if (!(el instanceof HTMLInputElement) || el.type !== "radio" || !el.dataset.save) return;
  if (el.dataset.was === "1") el.checked = false;
  document.querySelectorAll(`input[type=radio][name="${CSS.escape(el.name)}"]`)
    .forEach((r) => { r.dataset.was = r.checked ? "1" : "0"; });
  save(el, true);
});

// Кнопки «+ …» и «удалить»: сначала дождаться сохранения, потом перейти.
// Повторное нажатие, пока страница переходит, не создаёт вторую строку.
document.addEventListener("submit", (e) => {
  const form = e.target;
  if (form.method.toLowerCase() !== "post") return;
  e.preventDefault();
  if (form.dataset.busy) return;
  if (form.dataset.confirm && !window.confirm(form.dataset.confirm)) return;
  form.dataset.busy = "1";
  setTimeout(() => { delete form.dataset.busy; }, 5000);    // переход не случился (нет связи) — можно ещё раз
  flush().then(() => form.submit());
});
window.addEventListener("pageshow", () => {
  document.querySelectorAll("form[data-busy]").forEach((f) => { delete f.dataset.busy; });
});

// Уход со страницы и сворачивание Safari (на iPhone pagehide при переключении приложений не приходит).
window.addEventListener("pagehide", () => { flush(); });
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "hidden") flush();
  else retryNow();
});
window.addEventListener("online", retryNow);

restore();

// «Все аптеки» на главной: список грузится, только когда блок открыли (главная не тяжелеет).
// Поиск — через 0,3 с после ввода. Открыт ли блок и что искали, помнит вкладка (sessionStorage).
(function () {
  const box = document.querySelector("details.all[data-src]");
  if (!box) return;
  const q = box.querySelector(".all-q"), list = box.querySelector(".all-list");
  const keep = (k, v) => { try { v == null ? sessionStorage.removeItem(k) : sessionStorage.setItem(k, v); } catch (_) {} };
  const kept = (k) => { try { return sessionStorage.getItem(k); } catch (_) { return null; } };
  let seq = 0, timer = 0, loaded = false;

  function load(url, append) {
    const my = ++seq;
    return fetch(url, { headers: { Accept: "text/html" } })
      .then((r) => { if (!r.ok) throw new Error(r.status); return r.text(); })
      .then((html) => {
        if (my !== seq) return;          // пока ждали, ввели другой поиск
        if (!append) { list.innerHTML = html; return; }
        const t = document.createElement("template");
        t.innerHTML = html;
        const ul = list.querySelector("ul.visits"), more = list.querySelector("[data-more]");
        if (more) more.remove();
        t.content.querySelectorAll("ul.visits > li").forEach((li) => ul.appendChild(li));
        const next = t.content.querySelector("[data-more]");
        if (next) list.appendChild(next);
      })
      .catch(() => { if (my === seq) list.innerHTML = '<p class="msg err">Не загрузилось. Проверьте интернет и откройте ещё раз.</p>'; loaded = false; });
  }

  function search() {
    const v = q.value.trim();
    keep("all-q", v || null);
    loaded = true;
    load(box.dataset.src + (v ? "?q=" + encodeURIComponent(v) : ""), false);
  }

  box.addEventListener("toggle", () => {
    keep("all-open", box.open ? "1" : null);
    if (box.open && !loaded) search();
  });
  q.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(search, 300); });
  q.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); clearTimeout(timer); search(); } });
  list.addEventListener("click", (e) => {
    const b = e.target.closest("[data-more]");
    if (!b) return;
    b.disabled = true; b.textContent = "Загрузка…";
    load(b.dataset.more, true);
  });

  q.value = kept("all-q") || "";
  if (kept("all-open")) box.open = true;   // сработает toggle → список загрузится
})();
