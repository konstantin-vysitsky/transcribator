"""Паузы в настоящих записях: где строка, где абзац, где ничего.

Запуск: `.venv\\Scripts\\python.exe tests\\check_pause_recordings.py [файл.wav ...]`

Без аргументов берёт до трёх записей из папки `записи` — свежие и разные
по длительности, — и по каждой печатает все паузы и места, где текст
разделится. Модель не грузится: смотрится только разбивка по звуку, и
это десятки миллисекунд работы.

Файл `tests/паузы/синтетика-паузы-0_5-3_5-8.wav` — проверочный звук с
известными паузами 0,5, 3,5 и 8 секунд (искусственная речь, для повтора
без микрофона).
"""
from __future__ import annotations

import sys
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

from dictation import config  # noqa: E402
from dictation.pauses import find_pauses, separators  # noqa: E402

SR = 16000


def read(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as wf:
        pcm = wf.readframes(wf.getnframes())
    return np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0


def report(path: Path, newline_s: float, paragraph_s: float) -> None:
    audio = read(path)
    seconds = len(audio) / SR
    found = find_pauses(audio, SR, min_pause_s=0.5)
    print(f"\n{path.name}: {seconds:.1f} с, пауз {len(found)}")
    for begin, _finish, length in found:
        mark = ""
        if paragraph_s > 0 and length >= paragraph_s:
            mark = "  → новый абзац"
        elif newline_s > 0 and length >= newline_s:
            mark = "  → новая строка"
        print(f"  пауза {length:4.1f} с на {begin:6.1f} с{mark}")
    if not found:
        print("  пауз длиннее половины секунды нет")


def main() -> int:
    cfg = config.load_config()
    newline_s = float(cfg.get("pause_newline_s", 2.0))
    paragraph_s = float(cfg.get("pause_paragraph_s", 6.0))
    print(f"пороги: строка {newline_s:g} с, абзац {paragraph_s:g} с")
    if len(sys.argv) > 1:
        paths = [Path(arg) for arg in sys.argv[1:]]
    else:
        synthetic = ROOT / "tests" / "паузы" / "синтетика-паузы-0_5-3_5-8.wav"
        paths = [synthetic] if synthetic.exists() else []
        files = sorted((ROOT / "записи").glob("*.wav"), key=lambda p: p.stat().st_mtime, reverse=True)
        picked: list[Path] = []
        for path in files:
            seconds = (path.stat().st_size - 44) / 2 / SR
            if seconds < 8:
                continue
            picked.append(path)
            if len(picked) >= 2:
                break
        paths.extend(picked)
    for path in paths:
        if not path.exists():
            print(f"нет файла: {path}")
            continue
        report(path, newline_s, paragraph_s)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
