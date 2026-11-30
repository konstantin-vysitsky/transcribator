"""Саботаж: ломаем правку и смотрим, что проверка падает. Всё возвращаем.

Запуск: `.venv\\Scripts\\python.exe tests\\sabotage.py`

Каждый опыт: заменить кусок кода в `dictation/...`, прогнать проверку,
вернуть файл как было. Файл восстанавливается в `finally`, даже если
проверка не запустилась.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

CASES = [
    (
        "порог абзаца выключен",
        "dictation/pauses.py",
        "        if paragraph_s > 0 and gap >= paragraph_s:",
        "        if False:",
        "check_pauses.py",
    ),
    (
        "порог строки выключен",
        "dictation/pauses.py",
        "        elif newline_s > 0 and gap >= newline_s:",
        "        elif False:",
        "check_pauses.py",
    ),
    (
        "порог абзаца обнулён: всё абзац",
        "dictation/pauses.py",
        "        if paragraph_s > 0 and gap >= paragraph_s:",
        "        if gap >= 0:",
        "check_pauses.py",
    ),
    (
        "разбивка после ИИ не восстанавливается",
        "dictation/ai.py",
        "    return pauses.rebuild(edited, text), None",
        "    return \" \".join(edited), None",
        "check_pauses.py",
    ),
    (
        "нижняя полоса скрыта на распознавании",
        "dictation/status_panel.py",
        "        if self._state in (\"recording\", \"transcribing\", \"processing\"):\n"
        "            # Ползунки внизу.",
        "        if self._state == \"recording\":\n"
        "            # Ползунки внизу.",
        "test_status_panel.py",
    ),
    (
        "переключатель ИИ на ходу не срабатывает",
        "dictation/status_panel.py",
        "            self._long_press = {\"until\": now + _LONG_PRESS_S}\n            self._on_toggle_ai()",
        "            self._long_press = {\"until\": now + _LONG_PRESS_S}",
        "test_status_panel.py",
    ),
    (
        "в меню вернули T-one",
        "dictation/tray.py",
        "    \"GigaAM\": \"gigaam\",\n}",
        "    \"GigaAM\": \"gigaam\",\n    \"T-one, по ходу речи\": \"t-one\",\n}",
        "check_wiring.py",
    ),
    (
        "пункт промпта вернули в меню",
        "dictation/tray.py",
        "            pystray.MenuItem(\n                \"Микрофон\",",
        "            pystray.MenuItem(\"Промпт обработки…\", self._edit_prompt),\n"
        "            pystray.MenuItem(\n                \"Микрофон\",",
        "check_wiring.py",
    ),
    (
        "обработку через ИИ вернули галочкой",
        "dictation/tray.py",
        "                pystray.Menu(\n                    pystray.MenuItem(\n                        \"Включена\",",
        "                self._toggle_ai,\n"
        "                checked=lambda _item: self._ai_enabled,\n"
        "            ),\n"
        "            pystray.MenuItem(\n"
        "                \"Промпт\",\n"
        "                pystray.Menu(\n                    pystray.MenuItem(\n                        \"Включена\",",
        "check_wiring.py",
    ),
]


def run(case) -> str:
    label, rel, old, new, test = case
    path = ROOT / rel
    original = path.read_text(encoding="utf-8")
    if old not in original:
        return f"  ???  {label}: кусок кода не найден, опыт не проведён"
    try:
        path.write_text(original.replace(old, new, 1), encoding="utf-8")
        result = subprocess.run(
            [sys.executable, str(ROOT / "tests" / test)],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    finally:
        path.write_text(original, encoding="utf-8")
    bad = result.stdout.count("ПЛОХО")
    state = "УПАЛА" if result.returncode != 0 else "НЕ УПАЛА"
    return f"  {state:9} {label}: exit={result.returncode}, плохо={bad}"


def main() -> int:
    print("саботаж (файлы возвращаются как были):")
    lines = [run(case) for case in CASES]
    print("\n".join(lines))
    failed = [line for line in lines if "НЕ УПАЛА" in line or "???" in line]
    print()
    if failed:
        print(f"ПРОВЕРОК, КОТОРЫЕ НЕ ПОЙМАЛИ САБОТАЖ: {len(failed)}")
        return 1
    print("Все саботажи пойманы.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
