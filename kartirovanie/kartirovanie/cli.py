"""Запуск из командной строки.

  python -m kartirovanie выезд.yaml папка_логгеров папка_результата [--ответы отклонения.xlsx]

1-й запуск: создаёт «отклонения.xlsx» — впишите причины и корректирующие действия.
2-й запуск с --ответы: ответы переносятся в раздел отчёта «Отклонения и корректирующие действия».
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .process import apply_answers, process, write_deviation_log
from .protocol import ProtocolBuilder
from .report import ReportBuilder
from .visit import load_visit

HERE = Path(__file__).resolve().parent.parent


def run(visit_path, loggers, out, answers=None, templates=None):
    templates = Path(templates or HERE / "шаблоны")
    out = Path(out); out.mkdir(parents=True, exist_ok=True)
    v = load_visit(visit_path)
    p = process(v, loggers)
    if answers:
        apply_answers(p, answers)
    write_deviation_log(p, out / "отклонения.xlsx", previous=answers)
    w = ReportBuilder(templates / "отчет тестирования на теплое.docx", p, deviations=True).save(out / "Отчет.docx")
    w += ProtocolBuilder(templates / "Протокол тестирования на теплое.docx", p).save(out / "Протокол.docx")
    (out / "журнал.json").write_text(json.dumps({
        "файлы": p.files, "журнал": p.journal, "предупреждения": w,
        "отклонения": [d.__dict__ | {"start": str(d.start or ""), "end": str(d.end or "")} for d in p.deviations],
    }, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    return p, w


def main():
    ap = argparse.ArgumentParser(description="Отчёт и протокол картирования по данным логгеров")
    ap.add_argument("visit"); ap.add_argument("loggers"); ap.add_argument("out")
    ap.add_argument("--ответы", dest="answers"); ap.add_argument("--шаблоны", dest="templates")
    a = ap.parse_args()
    p, w = run(a.visit, a.loggers, a.out, a.answers, a.templates)
    print(f"Готово: {a.out}. Отклонений в логе: {len(p.deviations)}.")
    for d in p.deviations:
        print(f"  [{d.kind}] {d.room} / {d.point} / {d.logger}: {d.details} {d.extreme}")
    for s in w:
        print("  ! " + s)


if __name__ == "__main__":
    main()
