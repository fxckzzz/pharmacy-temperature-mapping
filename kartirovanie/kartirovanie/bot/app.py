"""Telegram-бот. Запуск: python -m kartirovanie.bot  (нужны BOT_TOKEN и ALLOWED_IDS в .env или окружении)."""
from __future__ import annotations

import asyncio
import io
import logging
import os
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command
from aiogram.types import (BotCommand, CallbackQuery, FSInputFile, InlineKeyboardButton,
                           InlineKeyboardMarkup, Message)

from ..cli import run
from .forms import FORMS, blank, example, parse
from .storage import BotError, Store

log = logging.getLogger("bot")
TZ = ZoneInfo(os.environ.get("TZ_NAME", "Asia/Almaty"))
ROOT = Path(__file__).resolve().parents[2]


def now() -> datetime:
    return datetime.now(TZ).replace(tzinfo=None, second=0, microsecond=0)


HELP = """Как пользоваться:
1. /new — новый выезд (бланк организации)
2. /room — добавить помещение
3. /fridge — добавить холодильник
4. /logger — поставить логгер (время установки = момент отправки)
5. /status — что уже внесено
6. /remove — «Снял» по логгерам (время снятия = момент нажатия)
7. Пришлите файлы выгрузок (.xls) документами
8. /report — собрать Отчет, Протокол и отклонения.xlsx
9. Заполните в отклонения.xlsx причины и действия и пришлите файл обратно — отчёт пересоберётся.

/device — добавить прибор в реестр (заводской №, поверка)
/visits — список выездов, переключить активный
/cancel — отменить ввод бланка"""


class App:
    def __init__(self, store: Store, allowed: set[int]):
        self.store, self.allowed = store, allowed
        self.waiting: dict[int, tuple[str, dict]] = {}   # chat → (вид бланка, контекст)
        self.partial: dict[int, dict] = {}               # уже разобранные поля бланка

    # ---------- доступ ----------
    def ok(self, uid: int) -> bool:
        return uid in self.allowed

    def ask_form(self, chat: int, kind: str, ctx: dict | None = None) -> str:
        self.waiting[chat] = (kind, ctx or {})
        self.partial.pop(chat, None)
        return blank(kind)

    # ---------- приём заполненного бланка ----------
    def handle_form(self, chat: int, text: str) -> str:
        kind, ctx = self.waiting[chat]
        data, missing, unknown = parse(kind, text)
        data = {**self.partial.get(chat, {}), **data}
        missing = [f.label for f in FORMS[kind] if f.required and not data.get(f.key)]
        if missing:
            self.partial[chat] = data
            return ("Не хватает: " + ", ".join(missing) + ".\nПришлите только эти строки, например:\n" +
                    "\n".join(f"{m}: ..." for m in missing))
        self.waiting.pop(chat, None); self.partial.pop(chat, None)
        s, t = self.store, now()
        notes = [f"Не понял строки: {'; '.join(unknown)}"] if unknown else []
        if kind == "организация":
            vid = s.new_visit(data, t) if ctx.get("new") else (s.update_org(data) or s.active_id())
            return f"Выезд создан: {vid}.\nДальше: /room для помещений, /fridge для холодильников." + _n(notes)
        if kind == "помещение":
            notes += s.add_room(data)
            return f"Помещение «{data['название']}» записано. Ещё /room, или /fridge, или /logger." + _n(notes)
        if kind == "холодильник":
            notes += s.add_fridge(data)
            return f"Холодильник записан. Логгеры в него: /logger." + _n(notes)
        if kind == "логгер":
            notes += s.add_logger(ctx["room"], data, t)
            return (f"Логгер {data['логгер']} поставлен: {ctx['room']}, точка {data['точка']}, "
                    f"установка {t:%d.%m.%Y %H:%M}.\nСледующий: /logger" + _n(notes))
        if kind == "прибор":
            num = s.add_device(data)
            return f"Прибор {num} добавлен в реестр." + _n(notes)
        return "?"

    def status(self) -> str:
        s = self.store
        v = s.visit()
        org = v["организация"]
        lines = [f"Выезд: {s.active_id()}", f"{org.get('вид', '')} {org.get('название', '')}, {org.get('адрес', '')}", ""]
        for r in v.get("помещения", []):
            kind = "❄️" if r.get("тип") == "холодильник" else "🏠"
            extra = f" ({r['норма_t'][0]}–{r['норма_t'][1]} °C, в «{r.get('в_помещении', '')}»)" if r.get("норма_t") else ""
            lines.append(f"{kind} {r['название']}{extra}")
            for p in r.get("точки", []):
                st = f"снят {p['снятие']}" if p.get("снятие") else "стоит"
                lines.append(f"   • {p['точка']} — логгер {p['логгер']}, уст. {p['установка']}, {st}")
        have, miss = s.files_status()
        lines += ["", f"Файлы выгрузок: есть {len(have)}, нет {len(miss)}" + (f" ({', '.join(miss)})" if miss else "")]
        return "\n".join(lines)

    def build(self, answers: Path | None = None):
        s = self.store
        vd = s.vdir()
        v = s.visit()
        v.setdefault("дата_отчёта", f"{now():%d.%m.%Y}")
        s.save_visit(v)
        out = vd / "результат"
        tpl = Path(os.environ.get("TEMPLATES_DIR", ROOT / "шаблоны"))
        prev = answers or ((out / "отклонения.xlsx") if (out / "отклонения.xlsx").exists() else None)
        if prev and prev == out / "отклонения.xlsx":
            keep = vd / "отклонения_ответы.xlsx"; keep.write_bytes(prev.read_bytes()); prev = keep
        p, w = run(vd / "выезд.yaml", vd / "логгеры", out, prev, tpl)
        return out, p, w


def _n(notes):
    return ("\n\n⚠️ " + "\n⚠️ ".join(notes)) if notes else ""


def summary(p, w) -> str:
    kinds = {}
    for d in p.deviations:
        kinds.setdefault(d.kind, []).append(d)
    lines = ["Готово. Отчет и Протокол — ниже."]
    if not p.deviations:
        lines.append("Замечаний нет.")
    for k, ds in kinds.items():
        lines.append(f"\n<b>{k}</b> ({len(ds)}):")
        for d in ds[:15]:
            t = f" {d.start:%d.%m %H:%M}–{d.end:%H:%M}" if d.start and d.end else ""
            lines.append(f"• {d.room}, {d.point} ({d.logger}){t} {d.extreme}".rstrip())
        if len(ds) > 15:
            lines.append(f"… ещё {len(ds) - 15}, см. отклонения.xlsx")
    if any(d.in_report for d in p.deviations):
        lines.append("\nЗаполните в отклонения.xlsx жёлтые ячейки (причина и корректирующее действие) "
                     "и пришлите файл обратно — отчёт пересоберётся.")
    for s in w:
        lines.append("⚠️ " + s)
    return "\n".join(lines)


def build_dispatcher(app: App) -> Dispatcher:
    dp = Dispatcher()

    @dp.message.outer_middleware()
    async def guard(handler, event: Message, data):
        if not app.ok(event.from_user.id):
            await event.answer(f"Нет доступа. Ваш ID: {event.from_user.id} — передайте его владельцу бота.")
            return
        try:
            return await handler(event, data)
        except BotError as e:
            await event.answer("❗ " + str(e))
        except Exception:
            log.exception("ошибка")
            await event.answer("❗ Внутренняя ошибка, подробности в логе бота.")

    @dp.callback_query.outer_middleware()
    async def guard_cb(handler, event: CallbackQuery, data):
        if not app.ok(event.from_user.id):
            await event.answer("Нет доступа"); return
        try:
            return await handler(event, data)
        except BotError as e:
            await event.message.answer("❗ " + str(e)); await event.answer()

    @dp.message(Command("start", "help"))
    async def start(m: Message):
        await m.answer(HELP)

    @dp.message(Command("cancel"))
    async def cancel(m: Message):
        app.waiting.pop(m.chat.id, None); app.partial.pop(m.chat.id, None)
        await m.answer("Ок, отменил.")

    async def send_blank(m: Message, kind: str, ctx=None, title=""):
        b = app.ask_form(m.chat.id, kind, ctx)
        await m.answer(f"{title}Скопируйте, заполните и отправьте:")
        await m.answer(f"<code>{b}</code>", parse_mode="HTML")
        await m.answer("Пример:\n" + example(kind))

    @dp.message(Command("new"))
    async def new(m: Message):
        await send_blank(m, "организация", {"new": True}, "Новый выезд. ")

    @dp.message(Command("room"))
    async def room(m: Message):
        app.store.vdir(); await send_blank(m, "помещение")

    @dp.message(Command("fridge"))
    async def fridge(m: Message):
        app.store.vdir()
        rooms = app.store.room_names(fridges=False)
        await send_blank(m, "холодильник", title=("Помещения: " + ", ".join(rooms) + ".\n") if rooms else "")

    @dp.message(Command("device"))
    async def device(m: Message):
        await send_blank(m, "прибор")

    @dp.message(Command("logger"))
    async def logger(m: Message):
        names = app.store.room_names()
        if not names:
            raise BotError("Сначала добавьте помещение (/room) или холодильник (/fridge).")
        kb = [[InlineKeyboardButton(text=n, callback_data=f"lg:{i}")] for i, n in enumerate(names)]
        await m.answer("Куда ставим логгер?", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))

    @dp.callback_query(F.data.startswith("lg:"))
    async def logger_room(c: CallbackQuery):
        name = app.store.room_names()[int(c.data[3:])]
        await c.answer()
        await send_blank(c.message, "логгер", {"room": name}, f"{name}. ")

    @dp.message(Command("remove"))
    async def remove(m: Message):
        items = [(r, t, n) for r, t, n, s in app.store.installed() if not s]
        if not items:
            await m.answer("Все логгеры уже сняты."); return
        kb = [[InlineKeyboardButton(text=f"Снял {n} — {r}, {t}", callback_data=f"rm:{n}")] for r, t, n in items]
        kb.append([InlineKeyboardButton(text="Снял все", callback_data="rm:all")])
        await m.answer("Нажмите в момент снятия:", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))

    @dp.callback_query(F.data.startswith("rm:"))
    async def removed(c: CallbackQuery):
        n = c.data[3:]
        t = now()
        done = app.store.remove_logger(None if n == "all" else n, t)
        await c.answer("Записал")
        if done:
            kb = [[InlineKeyboardButton(text=f"↩️ Отменить ({x})", callback_data=f"un:{x}")] for x in done[:8]]
            await c.message.answer(f"Снято {t:%d.%m.%Y %H:%M}: {', '.join(done)}.\nТеперь пришлите файлы выгрузок.",
                                   reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))

    @dp.callback_query(F.data.startswith("un:"))
    async def undo(c: CallbackQuery):
        app.store.undo_remove(c.data[3:]); await c.answer("Отменил")
        await c.message.answer(f"Логгер {c.data[3:]} снова «стоит».")

    @dp.message(Command("status"))
    async def status(m: Message):
        await m.answer(app.status())

    @dp.message(Command("visits"))
    async def visits(m: Message):
        vs = app.store.list_visits()[:15]
        if not vs:
            await m.answer("Выездов пока нет. /new"); return
        cur = app.store.active_id()
        kb = [[InlineKeyboardButton(text=("✅ " if v == cur else "") + v, callback_data=f"vs:{v[:60]}")] for v in vs]
        await m.answer("Выберите активный выезд:", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))

    @dp.callback_query(F.data.startswith("vs:"))
    async def pick(c: CallbackQuery):
        vid = next(v for v in app.store.list_visits() if v.startswith(c.data[3:]))
        app.store.set_active(vid); await c.answer("Ок")
        await c.message.answer(f"Активный выезд: {vid}")

    async def send_results(m: Message, answers: Path | None = None):
        await m.answer("Собираю отчёт…")
        out, p, w = await asyncio.to_thread(app.build, answers)
        for f in ("Отчет.docx", "Протокол.docx", "отклонения.xlsx"):
            await m.answer_document(FSInputFile(out / f))
        await m.answer(summary(p, w), parse_mode="HTML")

    @dp.message(Command("report"))
    async def report(m: Message):
        app.store.vdir()
        _, miss = app.store.files_status()
        if miss:
            await m.answer(f"⚠️ Нет файлов для логгеров: {', '.join(miss)} — в отчёте будет «н/д».")
        await send_results(m)

    @dp.message(F.document)
    async def doc(m: Message, bot: Bot):
        name = m.document.file_name or "file"
        buf = io.BytesIO()
        await bot.download(m.document, destination=buf)
        if name.lower().startswith("отклонения") and name.lower().endswith(".xlsx"):
            p = app.store.vdir() / "отклонения_ответы.xlsx"
            p.write_bytes(buf.getvalue())
            await send_results(m, p)
            return
        _, msg = app.store.save_logger_file(name, buf.getvalue())
        _, miss = app.store.files_status()
        await m.answer(msg + (f"\nЕщё нет файлов: {', '.join(miss)}" if miss else "\nВсе файлы на месте — /report"))

    @dp.message(F.text)
    async def text(m: Message):
        if m.chat.id in app.waiting:
            await m.answer(app.handle_form(m.chat.id, m.text))
        else:
            await m.answer("Не понял. Команды: /help")

    return dp


def _env():
    envf = ROOT / ".env"
    if envf.exists():
        for line in envf.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


async def main():
    _env()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    token = os.environ.get("BOT_TOKEN")
    if not token:
        raise SystemExit("Нет BOT_TOKEN. Создайте файл .env (см. .env.example).")
    allowed = {int(x) for x in os.environ.get("ALLOWED_IDS", "").replace(" ", "").split(",") if x}
    app = App(Store(os.environ.get("DATA_DIR", ROOT / "data")), allowed)
    bot = Bot(token)
    await bot.set_my_commands([BotCommand(command=c, description=d) for c, d in [
        ("new", "Новый выезд"), ("room", "Добавить помещение"), ("fridge", "Добавить холодильник"),
        ("logger", "Поставить логгер"), ("status", "Что внесено"), ("remove", "Снял логгеры"),
        ("report", "Собрать отчёт"), ("device", "Прибор в реестр"), ("visits", "Выезды"), ("help", "Помощь")]])
    if not allowed:
        log.warning("ALLOWED_IDS пуст — бот ответит каждому его ID, но ничего делать не будет.")
    await build_dispatcher(app).start_polling(bot)
