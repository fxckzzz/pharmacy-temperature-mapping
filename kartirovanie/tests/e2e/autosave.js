// Автосохранение полей аптеки в браузере с экраном iPhone: ничего не теряется при плохой сети.
// Запуск: node tests/e2e/autosave.js http://127.0.0.1:8000  (сайт с пустой тестовой базой).
// Обычно его запускает pytest: tests/test_web_autosave_browser.py. Код выхода 1 — есть потери.
"use strict";
const { chromium } = require("playwright");

const BASE = process.argv[2] || "http://127.0.0.1:8000";
const IPHONE = {
  viewport: { width: 390, height: 844 }, deviceScaleFactor: 1, isMobile: true, hasTouch: true, locale: "ru-RU",
  userAgent: "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1",
};
const sleep = (ms) => new Promise((ok) => setTimeout(ok, ms));
const sel = (kind, id, field) => `[data-save="/api/${kind}/${id}"][data-field="${field}"]`;
const failures = [];

async function check(name, fn) {
  try {
    await fn();
    console.log(`ок      ${name}`);
  } catch (e) {
    failures.push(name);
    console.log(`ПОТЕРЯ  ${name}: ${e.message.split("\n")[0]}`);
  }
}
function expect(cond, text) { if (!cond) throw new Error(text); }

(async () => {
  const browser = await chromium.launch();
  const ctx = await browser.newContext(IPHONE);
  const fresh = await browser.newContext(IPHONE);     // «другой телефон»: видит только то, что дошло до сервера
  const req = ctx.request;
  const loc = async (r) => r.headers()["location"];
  const post = async (url) => loc(await req.post(BASE + url, { maxRedirects: 0 }));
  const visitUrl = await post("/visits");
  const vid = +visitUrl.match(/visit\/(\d+)/)[1];
  const rid = +(await post(`/visit/${vid}/rooms`)).split("-").pop();
  const pids = [];
  for (let i = 0; i < 3; i++) pids.push(+(await post(`/room/${rid}/points`)).split("-").pop());

  async function onServer(css) {
    const p = await fresh.newPage();
    await p.goto(`${BASE}/visit/${vid}`);
    const el = p.locator(css).first();
    const v = (await el.getAttribute("type")) === "radio"
      ? await p.locator(css + ":checked").count() : await el.inputValue();
    await p.close();
    return v;
  }
  const status = (p) => p.locator("#save-status").innerText();
  const waitStatus = (p, re, ms = 12000) =>
    p.waitForFunction((src) => new RegExp(src).test(document.getElementById("save-status").textContent),
                      re.source, { timeout: ms });
  async function type(p, css, value, blur = true) {
    await p.locator(css).fill(value);
    if (blur) await p.locator(css).evaluate((e) => e.blur());
  }
  async function crash(p) {     // iOS выгрузил вкладку: страница умирает без pagehide
    const cdp = await ctx.newCDPSession(p);
    await Promise.race([cdp.send("Page.crash").catch(() => {}), sleep(1500)]);
  }
  const open = async () => { const p = await ctx.newPage(); await p.goto(`${BASE}/visit/${vid}`); return p; };

  let page = await open();

  await check("версия скрипта в адресе (телефон не держит старый app.js)", async () => {
    expect(await page.locator('script[src^="/static/app.js?v="]').count() === 1, "нет ?v= у app.js");
  });

  await check("нет сети при сохранении → связь вернулась → сохранилось само", async () => {
    await ctx.setOffline(true);
    await type(page, sel("visit", vid, "address"), "ул. Офлайн, 1");
    await waitStatus(page, /Нет связи/, 5000);
    await ctx.setOffline(false);
    await waitStatus(page, /^Сохранено/);
    expect(await onServer(sel("visit", vid, "address")) === "ул. Офлайн, 1", "на сервере нет адреса");
  });

  await check("значок не пишет «Сохранено», пока одно поле не дошло", async () => {
    const field = "representative";
    const route = (r) => (JSON.parse(r.request().postData() || "{}").field === field ? r.abort("internetdisconnected") : r.continue());
    await page.route(`**/api/visit/${vid}`, route);
    await type(page, sel("visit", vid, field), "Заведующая Тестова");
    await waitStatus(page, /Нет связи/, 5000);
    await type(page, sel("visit", vid, "build_year"), "1985");
    await sleep(800);
    const s = await status(page);
    expect(!/^Сохранено/.test(s), `вверху «${s}», хотя поле не сохранено`);
    await page.unroute(`**/api/visit/${vid}`, route);
    await waitStatus(page, /^Сохранено/);
    expect(await onServer(sel("visit", vid, field)) === "Заведующая Тестова", "представитель не дошёл");
  });

  await check("сайт перезапускался (ошибка 503) → повтор, сохранилось", async () => {
    let n = 0;
    const route = (r) => (n++ < 2 ? r.fulfill({ status: 503, body: "restart" }) : r.continue());
    await page.route(`**/api/visit/${vid}`, route);
    await type(page, sel("visit", vid, "wall_material"), "панель");
    await waitStatus(page, /^Сохранено/, 15000);
    await page.unroute(`**/api/visit/${vid}`, route);
    expect(await onServer(sel("visit", vid, "wall_material")) === "панель", "материал стен не дошёл");
  });

  await check("запрос повис (плохой Wi‑Fi): честно «Нет связи», потом сохранилось", async () => {
    let release, first = true;
    const held = new Promise((ok) => { release = ok; });
    const route = async (r) => {
      const b = JSON.parse(r.request().postData() || "{}");
      if (b.field === "name" && first) { first = false; await held; return r.continue().catch(() => {}); }
      return r.continue();
    };
    await page.route(`**/api/visit/${vid}`, route);
    await type(page, sel("visit", vid, "name"), "Аптека Висячая");
    await waitStatus(page, /Нет связи/, 20000);          // не «Сохраняю…» без конца
    release();
    await waitStatus(page, /^Сохранено/, 20000);
    await page.unroute(`**/api/visit/${vid}`, route);
    expect(await onServer(sel("visit", vid, "name")) === "Аптека Висячая", "название не дошло");
  });

  await check("плохая сеть: старое значение не затирает новое", async () => {
    const route = async (r) => {
      const b = JSON.parse(r.request().postData() || "{}");
      if (b.field === "activity" && b.value === "Хранение") await sleep(2500);
      await r.continue();
    };
    await page.route(`**/api/visit/${vid}`, route);
    await type(page, sel("visit", vid, "activity"), "Хранение", false);
    await sleep(1000);                                   // ушло по таймеру и застряло в сети
    await type(page, sel("visit", vid, "activity"), "Хранение и реализация");
    await sleep(3500);
    await waitStatus(page, /^Сохранено/);
    await page.unroute(`**/api/visit/${vid}`, route);
    const v = await onServer(sel("visit", vid, "activity"));
    expect(v === "Хранение и реализация", `на сервере «${v}»`);
  });

  await check("ввёл логгер → свернул Safari (камера) → iOS выгрузил вкладку", async () => {
    await type(page, sel("point", pids[0], "logger"), "45678", false);
    await sleep(100);
    await page.evaluate(() => {
      Object.defineProperty(document, "visibilityState", { value: "hidden", configurable: true });
      Object.defineProperty(document, "hidden", { value: true, configurable: true });
      document.dispatchEvent(new Event("visibilitychange"));
    });
    await sleep(400);
    await crash(page);
    expect(await onServer(sel("point", pids[0], "logger")) === "45678", "номер логгера пропал");
  });

  await check("вкладку убили без связи → при открытии аптеки восстановилось и сохранилось", async () => {
    page = await open();
    await page.route("**/api/**", (r) => r.abort("internetdisconnected"));
    await type(page, sel("point", pids[1], "logger"), "45679", false);
    await sleep(100);
    await crash(page);
    page = await open();
    await waitStatus(page, /^Сохранено/);
    expect(await page.locator(sel("point", pids[1], "logger")).inputValue() === "45679", "в поле пусто");
    expect(await onServer(sel("point", pids[1], "logger")) === "45679", "на сервере пусто");
  });

  await check("вкладку убили без связи → дошло, когда открыли главную", async () => {
    await page.route("**/api/**", (r) => r.abort("internetdisconnected"));
    await type(page, sel("point", pids[2], "logger"), "45680", false);
    await sleep(100);
    await crash(page);
    page = await ctx.newPage();
    await page.goto(BASE + "/");
    await page.waitForFunction(() => !localStorage.getItem("kart-unsaved"), null, { timeout: 12000 });
    expect(await onServer(sel("point", pids[2], "logger")) === "45680", "на сервере пусто");
  });

  await check("неверное значение: ошибка под полем, без вечных повторов", async () => {
    page = await open();
    await type(page, sel("room", rid, "t_install"), "abc");
    await waitStatus(page, /Не сохранено/, 5000);
    const msg = await page.locator(`#room-${rid} [data-msg]:has(${sel("room", rid, "t_install")}) .msg`).innerText();
    expect(/число/.test(msg), `под полем «${msg}»`);
    const kept = await page.evaluate(() => localStorage.getItem("kart-unsaved"));
    expect(!kept || !kept.includes("t_install"), "неверное значение осталось в очереди");
  });

  await check("переключатель «Наличие окон» сохраняется", async () => {
    page = await open();
    await page.locator(`label[for="room-${rid}-windows-1"]`).tap();
    await waitStatus(page, /^Сохранено/);
    expect(await onServer(`#room-${rid}-windows-1`) === 1, "«+» не сохранился");
  });

  await check("двойное нажатие «+ Точка» добавляет одну точку", async () => {
    page = await open();
    const count = async () => { const p = await fresh.newPage(); await p.goto(`${BASE}/visit/${vid}`);
      const n = await p.locator(`#room-${rid} .pt`).count(); await p.close(); return n; };
    const n0 = await count();
    await page.route(`**/room/${rid}/points`, async (r) => {   // медленная сеть: ответ идёт секунду
      const resp = await r.fetch({ maxRedirects: 0 }); await sleep(1000); await r.fulfill({ response: resp });
    });
    await page.evaluate((r) => {                        // два нажатия подряд, пока страница не перешла
      const b = document.querySelector(`form[action="/room/${r}/points"] button`);
      b.click(); setTimeout(() => b.click(), 300);
    }, rid);
    await sleep(2500);
    await page.waitForLoadState("load");
    await sleep(1000);
    const n1 = await count();
    expect(n1 - n0 === 1, `добавилось ${n1 - n0}`);
  });

  await browser.close();
  console.log(failures.length ? `\nПотерь: ${failures.length}` : "\nВсё сохранилось");
  process.exit(failures.length ? 1 : 0);
})().catch((e) => { console.error("СБОЙ ТЕСТА:", e); process.exit(2); });
