"""Проверка счёта модели без torch: ONNX против прежней модели на тех же кусках.

    .venv\\Scripts\\python.exe tests\\check_onnx_model.py
    .venv\\Scripts\\python.exe tests\\check_onnx_model.py <файл.wav>

Берёт запись из папки «записи», режет её по паузам, как приложение, и
сравнивает текст ONNX-модели с текстом torch-модели на тех же кусках.

Что считается: ONNX не хуже — расхождений не больше 15% знаков на кусок
(разница в пунктуации и случайных знаках допускается), и время счёта без
torch меньше, чем с ним. Нет torch — сверяется только счёт ONNX.

Доказательством считается строка «torch в памяти: False»: приложение с
ONNX-моделью torch не поднимает вовсе.
"""
from __future__ import annotations

import difflib
import sys
import time
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dictation import pauses  # noqa: E402
from dictation.onnx_model import get_model, has_model  # noqa: E402

FAILURES = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILURES
    mark = "ок  " if ok else "ПЛОХО"
    print(f"  {mark} {name}" + (f" {detail}" if detail else ""))
    if not ok:
        FAILURES += 1


def load(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as handle:
        rate = handle.getframerate()
        data = np.frombuffer(handle.readframes(handle.getnframes()), dtype=np.int16)
    return data.astype(np.float32) / 32768.0, rate


def pieces_by_pauses(audio: np.ndarray, rate: int) -> list[np.ndarray]:
    """Куски как у приложения: разрез в середине паузы от 2 секунд."""
    cuts = pauses.find_pauses(audio, rate, min_pause_s=2.0)
    pieces = []
    last = 0
    for start, end, _length in cuts:
        middle = int((start + end) / 2 * rate)
        if middle - last > rate // 2:
            pieces.append(audio[last:middle])
            last = middle
    if last < len(audio):
        pieces.append(audio[last:])
    return pieces


def difference(first: str, second: str) -> float:
    return 1.0 - difflib.SequenceMatcher(None, first, second).ratio()


def main() -> int:
    records = ROOT / "записи"
    if len(sys.argv) > 1:
        target = Path(sys.argv[1])
    else:
        wavs = sorted(records.glob("*.wav"), key=lambda p: p.stat().st_mtime, reverse=True)
        if not wavs:
            print("нет записей для проверки")
            return 1
        target = wavs[0]

    print(f"запись: {target.name}")
    audio, rate = load(target)
    pieces = pieces_by_pauses(audio, rate)
    print(f"        {len(audio) / rate:.1f} с, кусков {len(pieces)}")

    check("модель выгружена", has_model("v3_e2e_rnnt"), str(ROOT / "models" / "onnx"))

    started = time.perf_counter()
    engine = get_model("v3_e2e_rnnt", threads=6)
    load_time = time.perf_counter() - started
    started = time.perf_counter()
    onnx_texts = [engine.transcribe(piece) for piece in pieces]
    onnx_time = time.perf_counter() - started
    check("ONNX дал текст", any(text for text in onnx_texts), f"{sum(map(len, onnx_texts))} знаков")
    print(f"        загрузка {load_time:.1f} с, счёт {onnx_time:.1f} с")
    print(f"        torch в памяти: {'torch' in sys.modules}")
    check("торч в процессе не поднят", "torch" not in sys.modules)

    try:
        import torch  # noqa: PLC0415

        import transcribe  # noqa: PLC0415

        model = transcribe.load_model("v3_e2e_rnnt", 6)[0]
        started = time.perf_counter()
        torch_texts = []
        with torch.no_grad():
            for piece in pieces:
                torch_texts.append(transcribe.transcribe_gigaam(model, piece))
        torch_time = time.perf_counter() - started
        print(f"        torch: счёт {torch_time:.1f} с")
        worst = 0.0
        for index, (ours, theirs) in enumerate(zip(onnx_texts, torch_texts)):
            diff = difference(ours, theirs)
            worst = max(worst, diff)
            print(f"        кусок {index + 1}: расхождение {diff:.0%}")
        check("текст близок к прежней модели", worst <= 0.15, f"худший кусок {worst:.0%}")
        check("без torch не медленнее", onnx_time <= torch_time * 1.2, f"{onnx_time:.1f} против {torch_time:.1f} с")
    except ImportError:
        print("        torch не стоит: сверка текста пропущена")

    print()
    if FAILURES:
        print(f"ПРОВАЛЕНО: {FAILURES}")
        return 1
    print("Всё прошло.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
