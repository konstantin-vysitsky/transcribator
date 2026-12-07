"""Куда живой проверке писать записи: только во временную папку.

Живые проверки нажимают F7 настоящему приложению, поэтому папку записей ему
задают переменной окружения `TRANSCRIBATOR_RECORDS_DIR` при запуске. Проверка
требует её и отказывается работать без неё: иначе она заняла бы место в
«записях», где лежит голос человека, а предел в 40 файлов вытеснил бы старые.

Пример:

    $env:TRANSCRIBATOR_RECORDS_DIR = Join-Path $env:TEMP "transcribator-live"
    powershell -File restart.ps1          # приложение пишет туда же
    .venv\\Scripts\\python.exe tests\\check_live_cycle.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dictation.recording_store import RECORDS_DIR_ENV  # noqa: E402


def require_records_dir() -> Path:
    """Папка записей для живой проверки; без переменной — отказ, не запись."""
    value = os.environ.get(RECORDS_DIR_ENV, "").strip()
    if not value:
        print("ПРОВАЛ: живой прогон писал бы в рабочие «записи».")
        print(
            f"Запустите приложение и проверку с {RECORDS_DIR_ENV}=<временная папка>: "
            "иначе живые прогоны занимают место голоса человека."
        )
        raise SystemExit(1)
    directory = Path(value)
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def wav_names(directory: Path) -> set[str]:
    """Имена записей в папке: по ним видно, появилась ли новая."""
    return {path.name for path in directory.glob("*.wav")}
