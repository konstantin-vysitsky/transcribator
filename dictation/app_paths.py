"""Где лежат файлы приложения — из исходников и после упаковки в exe.

Из исходников корень проекта — папка над пакетом `dictation`, и её легко
найти от `__file__`. В сборке PyInstaller `__file__` указывает внутрь
служебной папки (`_internal`), а не туда, где лежат `models`, `config.json` и
журнал. Поэтому корень берётся от самого exe: всё, что нужно человеку,
лежит рядом с ним.

Одна функция на всё приложение: иначе `models/tinyasr` ищется в одном месте,
а `config.json` пишется в другом, и сборка «работает» только на машине
разработчика.
"""
from __future__ import annotations

import sys
from pathlib import Path


def is_frozen() -> bool:
    """Запущено ли приложение из собранного exe, а не из исходников."""
    return bool(getattr(sys, "frozen", False))


def app_root() -> Path:
    """Корень приложения: папка рядом с exe либо корень проекта."""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def resource(*parts: str) -> Path:
    """Путь к файлу приложения (`models`, `ui`, `assets`, `config.json`)."""
    return app_root().joinpath(*parts)
