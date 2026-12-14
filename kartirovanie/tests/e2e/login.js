// Вход истёк посреди работы (сайт в интернете с паролем): введённое не пропадает,
// после повторного входа досылается само. Экран iPhone.
// Запуск: node tests/e2e/login.js http://127.0.0.1:8000 <пароль>  (сайт с паролем и пустой базой).
// Обычно его запускает pytest: tests/test_web_login_browser.py. Код выхода 1 — есть потери.
"use strict";
const { chromium } = require("playwright");

const BASE = process.argv[2] || "http://127.0.0.1:8000";
const PASSWORD = process.argv[3] || "";
const IPHONE = {
  viewport: { width: 390, height: 844 }, deviceScaleFactor: 1, isMobile: true, hasTouch: true, locale: "ru-RU",
  userAgent: "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1",
};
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
  const other = await browser.newContext(IPHONE);   // «другой телефон»: видит только то, что дошло до сервера
  const p = await ctx.newPage();
  let vid = 0;

  async function signIn(page) {
    await page.fill('input[name="password"]', PASSWORD);
    await Promise.all([page.waitForNavigation(), page.click('button[type="submit"]')]);
  }
  async function onServer(css) {
    const q = await other.newPage();
    await q.goto(BASE + `/visit/${vid}`);
    if (q.url().includes("/login")) await signIn(q);
    const v = await q.locator(css).first().inputValue();
    await q.close();
    return v;
  }
  const waitStatus = (re, ms = 12000) =>
    p.waitForFunction((src) => new RegExp(src).test(document.getElementById("save-status").textContent),
                      re.source, { timeout: ms });

  await check("без входа открывается только страница входа", async () => {
    await p.goto(BASE + "/");
    expect(p.url().includes("/login"), `открылось ${p.url()}`);
    await signIn(p);
    expect(!p.url().includes("/login"), "после входа осталась страница входа");
    expect(await p.locator("text=Новая аптека").count(), "нет главной после входа");
  });

  await check("неверный пароль не пускает", async () => {
    const q = await other.newPage();
    await q.goto(BASE + "/");
    await q.fill('input[name="password"]', "неверный-пароль");
    await Promise.all([q.waitForNavigation(), q.click('button[type="submit"]')]);
    expect(await q.locator("text=Неверный пароль").count(), "нет сообщения о неверном пароле");
    await q.close();
  });

  await check("вход истёк посреди ввода — значение в телефоне, после входа дошло", async () => {
    const r = await ctx.request.post(BASE + "/visits", { maxRedirects: 0 });
    vid = +r.headers()["location"].match(/visit\/(\d+)/)[1];
    await p.goto(BASE + `/visit/${vid}`);
    const css = sel("visit", vid, "name");
    await p.locator(css).fill("Аптека до истечения");
    await p.locator(css).evaluate((e) => e.blur());
    await waitStatus(/Сохранено/);

    await ctx.clearCookies();                         // 30 дней прошли / пароль сменили
    await p.locator(css).fill("Аптека после истечения");
    await p.locator(css).evaluate((e) => e.blur());
    await waitStatus(/Вход истёк/);
    const kept = await p.evaluate(() => localStorage.getItem("kart-unsaved") || "");
    expect(kept.includes("Аптека после истечения"), "значения нет в памяти телефона");
    expect(await onServer(css) === "Аптека до истечения", "на сервере неожиданное значение");

    const link = p.locator("#save-status a");
    expect(await link.count(), "нет ссылки «Войти» в строке статуса");
    await Promise.all([p.waitForNavigation(), link.click()]);
    expect(p.url().includes("/login"), "ссылка не ведёт на вход");
    await signIn(p);
    expect(p.url().includes(`/visit/${vid}`), `после входа не вернулись в аптеку: ${p.url()}`);
    await waitStatus(/Сохранено/);
    expect(await onServer(css) === "Аптека после истечения", "после входа значение не дошло до сервера");
    const left = await p.evaluate(() => localStorage.getItem("kart-unsaved") || "");
    expect(!left.includes("Аптека после истечения"), "дошедшее значение осталось в памяти телефона");
  });

  await check("«Все аптеки» без входа не вставляет страницу входа в список", async () => {
    await p.goto(BASE + "/");
    await ctx.clearCookies();
    const box = p.locator("details.all");
    if (!(await box.count())) return;
    await box.locator("summary").click();
    await p.waitForTimeout(1500);
    expect(!(await box.locator('input[type="password"]').count()), "в список попала страница входа");
  });

  await browser.close();
  if (failures.length) {
    console.log(`\nПотери: ${failures.length}`);
    process.exit(1);
  }
  console.log("\nВсё дошло.");
})().catch((e) => { console.error(e); process.exit(1); });
