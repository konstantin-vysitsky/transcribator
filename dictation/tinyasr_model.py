"""Распознавание записи движком tinyasr через его dll (GPL-3.0).

tinyasr — чужой движок (https://github.com/dkaraush/tinyasr), собранный под
Windows в виде `tinyasr.dll` с C-API. Модель и VAD лежат рядом с dll в
`models/tinyasr`: в git они не попадают, как и веса GigaAM в `models/onnx`
(см. `models/tinyasr/.gitignore`). Где взять файлы и как пересобрать dll —
в `NOTICE.md`.

Устройство:

- dll грузится один раз на процесс и живёт резидентно, как модель GigaAM:
  загрузка около 0,15 с против 4–6 с у GigaAM, память — около 50 МБ против
  900 МБ;
- по записи идёт один проход целиком (файловый режим): движок сам режет речь
  на куски по паузам и возвращает слова с таймкодами `start`/`end`; по
  промежуткам между кусками `Transcriber` ставит строки и абзацы;
- объект файла у dll не потокобезопасен, поэтому вызовы сериализуются
  замком. Модели при этом общие: второй объект файла не создаётся, пока
  идёт первый.
"""
from __future__ import annotations

import ctypes
import json
import threading
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
MODEL_ROOT = ROOT / "models" / "tinyasr"

DLL_NAME = "tinyasr.dll"
MODEL_NAME = "en-ru-uk.tzf"
VAD_NAME = "silero_vad.onnx"

SAMPLE_RATE = 16000
# Ширина поиска: 4 — умолчание движка и то, чем мерили качество. 1 — жадный,
# быстрее, но по словам хуже.
BEAM = 4
# Язык записи. В модели en/ru/uk; по умолчанию русский, как и диктовка.
LANG = "ru"

_CACHE: dict[tuple[str, int, bool], "TinyASR"] = {}
_CACHE_LOCK = threading.Lock()


def dll_path() -> Path:
    return MODEL_ROOT / DLL_NAME


def model_path() -> Path:
    return MODEL_ROOT / MODEL_NAME


def vad_path() -> Path:
    return MODEL_ROOT / VAD_NAME


def has_model() -> bool:
    """Все файлы на месте: dll, модель и VAD. Модель абзацев необязательна."""
    return dll_path().exists() and model_path().exists() and vad_path().exists()


def clear_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


def get_model(threads: int = 4) -> "TinyASR":
    """Движок один на приложение: грузится при первом обращении."""
    key = (str(MODEL_ROOT), int(threads))
    with _CACHE_LOCK:
        model = _CACHE.get(key)
        if model is None:
            model = TinyASR(threads=threads)
            _CACHE[key] = model
        return model


class TinyASR:
    """Обёртка над C-API tinyasr: загрузка моделей и проход по записи."""

    def __init__(self, threads: int = 4) -> None:
        if not has_model():
            raise FileNotFoundError(f"нет файлов tinyasr в {MODEL_ROOT}")
        self._lock = threading.Lock()
        self._lib = ctypes.WinDLL(str(dll_path()))
        lib = self._lib
        lib.tinyasr_version.restype = ctypes.c_uint32
        lib.tinyasr_load.restype = ctypes.c_void_p
        lib.tinyasr_load.argtypes = [
            ctypes.c_char_p,
            ctypes.c_size_t,
            ctypes.c_char_p,
            ctypes.c_size_t,
            ctypes.c_char_p,
            ctypes.c_size_t,
        ]
        lib.tinyasr_free.argtypes = [ctypes.c_void_p]
        lib.tinyasr_set_threads.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        lib.tinyasr_file_new.restype = ctypes.c_void_p
        lib.tinyasr_file_new.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_float),
            ctypes.c_size_t,
            ctypes.c_char_p,
            ctypes.c_uint32,
        ]
        lib.tinyasr_file_next.argtypes = [ctypes.c_void_p]
        lib.tinyasr_file_next.restype = ctypes.c_char_p
        lib.tinyasr_file_free.argtypes = [ctypes.c_void_p]

        self.version = int(lib.tinyasr_version())
        asr = model_path().read_bytes()
        vad = vad_path().read_bytes()
        error = ctypes.create_string_buffer(512)
        self._models = lib.tinyasr_load(asr, len(asr), vad, len(vad), error, 512)
        if not self._models:
            reason = error.value.decode("utf-8", "replace")
            raise RuntimeError(f"tinyasr_load: {reason}")
        lib.tinyasr_set_threads(self._models, max(1, int(threads)))

    @property
    def device(self) -> str:
        return "cpu"

    def runtime_label(self) -> str:
        return f"tinyasr/{model_path().stem}, cpu"

    def transcribe_pieces(self, audio: np.ndarray) -> list[list[dict[str, float | str]]]:
        """Куски записи: `[[{text, start, end}, ...], ...]` (секунды).

        Пустой список — речи не нашлось. Куски с пустым текстом тоже
        возвращаются: по их таймкодам видно паузу, и разбивка не съезжает.
        """
        if not len(audio):
            return []
        pcm = np.ascontiguousarray(
            np.clip(np.asarray(audio, dtype=np.float32), -1.0, 1.0)
        )
        with self._lock:
            handle = self._lib.tinyasr_file_new(
                self._models,
                pcm.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
                len(pcm),
                LANG.encode(),
                BEAM,
            )
            if not handle:
                raise RuntimeError("tinyasr_file_new вернул NULL")
            pieces: list[list[dict[str, float | str]]] = []
            try:
                while True:
                    raw = self._lib.tinyasr_file_next(handle)
                    if not raw:
                        break
                    pieces.append(json.loads(raw.decode("utf-8")))
            finally:
                self._lib.tinyasr_file_free(handle)
        return pieces

    def transcribe(self, audio: np.ndarray) -> str:
        """Голый текст без разбивки: так движок удобно проверять."""
        pieces = self.transcribe_pieces(audio)
        return " ".join(
            str(word.get("text", "")) for piece in pieces for word in piece
        ).strip()


def piece_text(piece: list[dict[str, float | str]]) -> str:
    """Текст одного куска, собранный из слов."""
    return " ".join(str(word.get("text", "")) for word in piece).strip()


def piece_span(piece: list[dict[str, float | str]]) -> tuple[float, float] | None:
    """Начало и конец куска в секундах."""
    if not piece:
        return None
    start = float(piece[0].get("start", 0.0))
    end = float(piece[-1].get("end", start))
    return start, end
