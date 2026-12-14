"""Обезличенный пример (пример/): синтетические выгрузки логгеров → отчёт, протокол и лог отклонений."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from kartirovanie.cli import run


def test_example_builds(tmp_path):
    p, _ = run(ROOT / "пример" / "выезд.yaml", ROOT / "пример" / "логгеры", tmp_path)
    for f in ("Отчет.docx", "Протокол.docx", "отклонения.xlsx", "журнал.json"):
        assert (tmp_path / f).exists(), f
    ex = [d for d in p.deviations if d.kind == "Выход за норму"]
    assert len(ex) == 1 and ex[0].logger == "10002"
