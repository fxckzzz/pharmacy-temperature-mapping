"""Бланки для бота: бот присылает бланк, вы копируете, заполняете, отправляете.
Разбор устойчив к регистру, лишним пробелам, «ё», порядку строк. Пустые обязательные поля — переспрос."""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass
class Field:
    key: str            # ключ в данных
    label: str          # подпись в бланке
    required: bool = False
    hint: str = ""      # пример значения
    aliases: tuple = ()


FORMS: dict[str, list[Field]] = {
    "организация": [
        Field("название", "Организация", True, "ИП «Примерова А.А.»"),
        Field("вид", "Вид объекта", False, "Аптека"),
        Field("адрес", "Адрес", True, "г. Город, ул. Примерная, 1"),
        Field("представитель", "Представитель (должность ФИО)", True, "Заведующего аптекой Примеровой А.А.",
              aliases=("представитель",)),
        Field("договор", "Договор", False, "Договор №1 от 01.08.2025 г."),
        Field("год_постройки", "Год постройки", False, "1985"),
        Field("материал_стен", "Материал стен", False, "кирпич"),
        Field("деятельность", "Деятельность", False, "розничная реализация ЛС и МИ"),
        Field("площадь_общая", "Общая площадь, м²", False, "30,0"),
        Field("площадь_хранения", "Площадь хранения, м²", False, "25,6"),
        Field("площади_помещений", "Площади помещений", False, "торговый зал – 16,4 м², помещение хранения – 9,2 м²"),
    ],
    "помещение": [
        Field("название", "Помещение", True, "Торговый зал", aliases=("название", "название и номер кабинета")),
        Field("этаж", "Этаж", False, "1"),
        Field("пол", "Пол", False, "плитка"),
        Field("стены", "Стены", False, "окрашены"),
        Field("вентиляция", "Вентиляция", False, "естественная"),
        Field("кондиционер", "Кондиционер (модель, зима/лето)", False, "MIDEA настенный, лето", aliases=("кондиционер",)),
        Field("t_установка", "t при установке", False, "22,5"),
        Field("t_снятие", "t при снятии", False, ""),
        Field("наблюдения", "Наблюдения", False, "Потоки теплого воздуха от дверей влияют на температуру"),
        Field("рекомендация", "Рекомендация", False, "в зоне хранения – приборы в точке А1 1,6"),
    ],
    "холодильник": [
        Field("название", "Холодильник №", True, "Холодильник №1", aliases=("холодильник",)),
        Field("в_помещении", "В помещении", True, "Помещение хранения"),
        Field("модель", "Марка, модель", False, "БИРЮСА 290", aliases=("марка", "модель")),
        Field("серийный", "Серийный №", False, "000000000001", aliases=("сер", "серийный")),
        Field("режим", "Режим (2-8 или 8-15)", True, "2-8", aliases=("режим", "t требуемая", "t по приказу")),
        Field("t_установка", "t по термометру при установке", False, "5,0", aliases=("t по термометру", "t при установке")),
        Field("полок", "Кол-во полок", False, "6"),
        Field("наполненность", "Наполненность", False, "50%", aliases=("наполн",)),
        Field("время_сохранения", "Время сохранения t при отключении", False, "1 часа 30 минут",
              aliases=("время сохранения", "время откл")),
        Field("время_нагнетания", "Время нагнетания t при включении", False, "30 минут",
              aliases=("время нагнетания", "время вкл")),
        Field("рекомендация", "Рекомендация", False, "1 прибор на второй полке"),
    ],
    "логгер": [
        Field("логгер", "Логгер №", True, "34712", aliases=("логгер",)),
        Field("точка", "Точка", True, "А4-п1"),
        Field("полка", "Полка", False, "1"),
        Field("t_термометр", "t по термометру", False, "5,2", aliases=("t по термометру", "t термометр")),
    ],
    "прибор": [
        Field("логгер", "Логгер №", True, "34712"),
        Field("серийный", "Заводской №", True, "46675210132034712", aliases=("заводской", "серийный")),
        Field("поверка", "Дата поверки", True, "29.01.2025"),
        Field("поверка_до", "Поверка до", True, "29.01.2026", aliases=("поверка до", "следующая поверка")),
    ],
}


def blank(kind: str) -> str:
    """Бланк для копирования (значения — подсказки после «:», их нужно заменить)."""
    lines = [f"{f.label}: " for f in FORMS[kind]]
    return "\n".join(lines)


def example(kind: str) -> str:
    return "\n".join(f"{f.label}: {f.hint}" for f in FORMS[kind] if f.hint)


def _norm(s: str) -> str:
    s = s.lower().replace("ё", "е").replace("°", "")
    s = re.sub(r"[^\w№ ]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _match(key: str, fields: list[Field]) -> Field | None:
    k = _norm(key)
    if not k:
        return None
    # точное совпадение подписи, затем по префиксу подписи/синонима (самый длинный)
    for f in fields:
        if k == _norm(f.label):
            return f
    best, blen = None, 0
    for f in fields:
        for cand in (f.label,) + f.aliases:
            c = _norm(cand)
            if c and (k.startswith(c) or c.startswith(k)) and len(c) > blen:
                best, blen = f, len(c)
    return best


def parse(kind: str, text: str) -> tuple[dict, list[str], list[str]]:
    """→ (данные, пропущенные обязательные подписи, непонятые строки)."""
    fields = FORMS[kind]
    data, unknown = {}, []
    for line in text.splitlines():
        if not line.strip():
            continue
        if ":" not in line:
            unknown.append(line.strip())
            continue
        k, v = line.split(":", 1)
        f = _match(k, fields)
        if f is None:
            unknown.append(line.strip())
            continue
        v = v.strip()
        if v:
            data[f.key] = v
    missing = [f.label for f in fields if f.required and not data.get(f.key)]
    return data, missing, unknown


def parse_mode(s: str) -> tuple[int, int] | None:
    nums = re.findall(r"\d+", s or "")
    if len(nums) >= 2:
        a, b = int(nums[0]), int(nums[1])
        if (a, b) in ((2, 8), (8, 15)):
            return a, b
    return None
