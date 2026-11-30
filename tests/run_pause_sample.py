"""Настоящее распознавание синтетики с известными паузами.

Запуск: `.venv\\Scripts\\python.exe tests\\run_pause_sample.py`

Берёт `tests/паузы/синтетика-паузы-0_5-3_5-8.wav` (22 с: речь, пауза
0,5 с, речь, пауза 3,5 с, речь, пауза 8 с, речь) и прогоняет через
настоящий распознаватель с настоящим GigaAM. Это один короткий прогон
модели — не замер: несколько секунд работы одного процесса.

Печатает паузы, найденные по звуку, и какой текст вышел. Если GigaAM
ничего не нашла в синтетическом звуке, текст будет пустым — тогда
смотрится только разбивка (её видно по паузам).
"""
from __future__ import annotations

import sys
import time
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

from dictation import config  # noqa: E402
from dictation.pauses import find_pauses  # noqa: E402
from dictation.transcriber import Transcriber  # noqa: E402

SAMPLE = ROOT / "tests" / "паузы" / "синтетика-паузы-0_5-3_5-8.wav"


def main() -> int:
    if not SAMPLE.exists():
        print(f"нет файла: {SAMPLE}")
        return 1
    with wave.open(str(SAMPLE), "rb") as wf:
        audio = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
    cfg = config.load_config()
    newline_s = float(cfg.get("pause_newline_s", 3.5))
    paragraph_s = float(cfg.get("pause_paragraph_s", 7.0))
    print(f"звук: {len(audio) / 16000:.1f} с; пороги: строка {newline_s:g} с, абзац {paragraph_s:g} с")
    print("паузы по звуку:", [length for _a, _b, length in find_pauses(audio, 16000)])

    started = time.monotonic()
    transcriber = Transcriber(
        cpu_threads=cfg["cpu_threads"],
        pause_newline_s=newline_s,
        pause_paragraph_s=paragraph_s,
    )
    text = transcriber.transcribe(audio)
    print(f"распознавание: {time.monotonic() - started:.1f} с")
    print(f"строки: {len(text.splitlines())}, пустые строки: {text.count(chr(10) * 2)}")
    print("текст:")
    print(text if text else "(пусто: модель не нашла в этом звуке речи)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
