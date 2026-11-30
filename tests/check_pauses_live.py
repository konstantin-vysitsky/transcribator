"""Сквозная проверка разбивки: GigaAM на длинных записях, с паузами.

Запуск: `.venv\\Scripts\\python.exe tests\\check_pauses_live.py [файл.wav ...]`

Без аргументов берёт две свежие записи из папки `записи`. Это настоящие
прогоны модели — по одному процессу и раз в проверку, не замер.
Сравнивается с нарезкой без пауз: сколько раз падает нарезка и сколько
строки выходят.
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
from dictation.chunking import defer_short_tail, split  # noqa: E402
from dictation.pauses import find_pauses  # noqa: E402
from dictation.transcriber import Transcriber  # noqa: E402

SR = 16000


def read(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as wf:
        pcm = wf.readframes(wf.getnframes())
    return np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0


def main() -> int:
    cfg = config.load_config()
    newline_s = float(cfg.get("pause_newline_s", 3.5))
    paragraph_s = float(cfg.get("pause_paragraph_s", 7.0))
    if len(sys.argv) > 1:
        paths = [Path(arg) for arg in sys.argv[1:]]
    else:
        files = sorted((ROOT / "записи").glob("*.wav"), key=lambda p: p.stat().st_mtime, reverse=True)
        paths = [p for p in files if (p.stat().st_size - 44) / 2 / SR > 32][:2]
    print(f"пороги: строка {newline_s:g} с, абзац {paragraph_s:g} с")
    for path in paths:
        audio = read(path)
        pauses = [length for _a, _b, length in find_pauses(audio, SR)]
        old = split(audio, SR)
        new = defer_short_tail(old, SR)
        print(f"\n{path.name}: {len(audio) / SR:.1f} с; пауз {len(pauses)}")
        print(f"  нарезка без пауз: {len(old)} кусков {[round(len(p) / SR, 1) for p in old]}")
        print(f"  с паузами:       {len(new)} кусков {[round(len(p) / SR, 1) for p in new]}")
        transcriber = Transcriber(
            cpu_threads=cfg["cpu_threads"],
            pause_newline_s=newline_s,
            pause_paragraph_s=paragraph_s,
        )
        started = time.monotonic()
        text = transcriber.transcribe(audio)
        seconds = time.monotonic() - started
        lines = text.splitlines()
        paragraphs = [block for block in text.split("\n\n") if block.strip()]
        print(f"  распознавание: {seconds:.1f} с; строк {len(lines)}, абзацев {len(paragraphs)}")
        for index, line in enumerate(lines, start=1):
            print(f"    {index}. {line[:90]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
