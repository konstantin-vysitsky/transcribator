"""Расшифровать запись из папки «записи» вручную.

Запуск:
  .venv\\Scripts\\python.exe tests\\транскрибировать.py              — самую свежую
  .venv\\Scripts\\python.exe tests\\транскрибировать.py <файл.wav>   — конкретную

Текст печатается на экран. В папку «записи» скрипт ничего не добавляет:
этот скрипт — не диктовка, и место в папке занято голосом человека. Нужен
файл с текстом — укажите `--out` и путь.

Сам WAV не трогается: папка «записи» хранит ещё и примеры своей речи.

Приложение расшифровывает записи само, поэтому этот скрипт нужен для двух
случаев: разобрать то, что не расшифровалось из-за сбоя, и перечитать старую
запись, не включая микрофон.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dictation.recorder import SAMPLE_RATE  # noqa: E402
from dictation.recording_store import load  # noqa: E402
from dictation.transcriber import Transcriber  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Расшифровать сохранённую запись")
    parser.add_argument("path", nargs="?", default=None, help="Файл .wav из папки «записи»")
    parser.add_argument("--threads", type=int, default=6)
    parser.add_argument(
        "--out",
        default=None,
        help="Куда записать текст. По умолчанию не пишется, только печать.",
    )
    parser.add_argument(
        "--no-fillers",
        action="store_true",
        help="Не убирать слова-паразиты",
    )
    args = parser.parse_args()

    root = Path(__file__).resolve().parent.parent
    recordings = root / "записи"

    if args.path:
        target = Path(args.path)
        if not target.is_file():
            target = recordings / args.path
    else:
        files = sorted(
            (p for p in recordings.glob("*.wav") if p.is_file()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if not files:
            print(f"В папке {recordings} нет записей.")
            return 1
        target = files[0]
        if len(files) > 1:
            print(f"Записей в папке: {len(files)}. Беру самую свежую.")

    if not target.is_file():
        print(f"Файл не найден: {target}")
        return 1

    print(f"Запись: {target.name}")
    audio = load(target)
    if audio is None:
        print("Не удалось прочитать файл.")
        return 1

    duration = len(audio) / SAMPLE_RATE
    print(f"Длительность: {duration:.1f} с")
    print("Загружаю движок tinyasr…")

    transcriber = Transcriber(
        cpu_threads=args.threads,
        remove_fillers_enabled=not args.no_fillers,
    )
    if not transcriber.available:
        print(f"Движок не загрузился: {transcriber.load_error}")
        print("Проверьте папку models/tinyasr: dll, модель, VAD.")
        return 1

    def on_chunk(done: int, total: int) -> None:
        print(f"  часть {done} из {total}")

    started = time.time()
    text = transcriber.transcribe(audio, on_progress=on_chunk)
    elapsed = time.time() - started

    out_path = Path(args.out) if args.out else None
    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text.rstrip() + "\n", encoding="utf-8")

    print()
    print(f"Готово за {elapsed:.1f} с")
    if out_path is not None:
        print(f"Текст записан: {out_path}")
    else:
        print("Текст не сохранён (нужен файл — добавьте --out путь):")
    print()
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
