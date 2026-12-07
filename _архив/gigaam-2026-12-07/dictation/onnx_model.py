"""Распознавание записи моделью GigaAM без torch.

Разовая выгрузка весов в ONNX делается отдельно (см. `tools/export_onnx.py`,
нужен torch). Здесь — только чтение готовой папки `models/onnx/<модель>`
через onnxruntime: признаки звука, энкодер, предсказатель и соединитель
RNN-T, затем поиск слов.

Соединитель выгружен без названия осей, но размеры сохранены: входы идут
порядком из файла, а в ответе лучший знак лежит в последней оси.
"""

from __future__ import annotations

import threading
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
ONNX_ROOT = ROOT / "models" / "onnx"

SAMPLE_RATE = 16000
# Один кадр энкодера — 40 мс звука.
FRAME_S = 0.04
# Сколько звука модель получает за проход: столько, сколько выгружено.
WINDOW_S = 12
# Сколько слов модель может сказать на одном кадре, прежде чем идти дальше.
MAX_SYMBOLS = 10
# Кусок короче этого не распознаётся: щелчок или обрезок.
MIN_PIECE_S = 0.5

_CACHE: dict[tuple[str, int], "OnnxGigaAM"] = {}
_CACHE_LOCK = threading.Lock()


def model_folder(model_name: str) -> Path:
    return ONNX_ROOT / model_name


def has_model(model_name: str) -> bool:
    return (model_folder(model_name) / f"{model_name}_e2e_encoder.onnx").exists()


def clear_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


def get_model(model_name: str, threads: int = 0) -> "OnnxGigaAM":
    """Модель одна на приложение: грузится при первом обращении."""
    key = (model_name, int(threads))
    with _CACHE_LOCK:
        model = _CACHE.get(key)
        if model is None:
            model = OnnxGigaAM(model_name, threads)
            _CACHE[key] = model
        return model


class OnnxGigaAM:
    """Модель GigaAM в формате ONNX."""

    def __init__(self, model_name: str, threads: int = 0) -> None:
        import onnxruntime as ort

        self.model_name = model_name
        folder = model_folder(model_name)
        if not has_model(model_name):
            raise FileNotFoundError(f"нет выгруженной модели в {folder}")
        options = ort.SessionOptions()
        if threads > 0:
            options.intra_op_num_threads = int(threads)
            options.inter_op_num_threads = 1
        options.log_severity_level = 3
        provider = ["CPUExecutionProvider"]
        self._encoder = ort.InferenceSession(
            str(folder / f"{model_name}_e2e_encoder.onnx"), options, providers=provider
        )
        self._decoder = ort.InferenceSession(
            str(folder / f"{model_name}_e2e_decoder.onnx"), options, providers=provider
        )
        self._joiner = ort.InferenceSession(
            str(folder / f"{model_name}_e2e_joiner.onnx"), options, providers=provider
        )
        self._words = _read_words(folder / f"{model_name}_words.txt")
        # Номер пустого знака — последний в таблице соединителя.
        self._blank = int(self._joiner.get_outputs()[0].shape[-1]) - 1
        self._lock = threading.Lock()

    @property
    def device(self) -> str:
        return "cpu"

    def runtime_label(self) -> str:
        return f"gigaam-onnx/{self.model_name}, cpu"

    def transcribe(self, audio: np.ndarray) -> str:
        """Текст фразы: звук по проходам не длиннее окна, куски склеиваются."""
        if not len(audio):
            return ""
        with self._lock:
            return self._transcribe(np.clip(np.asarray(audio, dtype=np.float32), -1.0, 1.0))

    def _transcribe(self, audio: np.ndarray) -> str:
        window = WINDOW_S * SAMPLE_RATE
        pieces = [audio[start : start + window] for start in range(0, len(audio), window)]
        texts = []
        for piece in pieces:
            if len(piece) < MIN_PIECE_S * SAMPLE_RATE:
                continue
            texts.append(self._piece(piece))
        return " ".join(text for text in texts if text).strip()

    def _piece(self, audio: np.ndarray) -> str:
        # Короткий кусок добивается тишиной до окна: на меньших размерах
        # выгрузка признаков в ONNX сбивается с осей.
        window = WINDOW_S * SAMPLE_RATE
        if len(audio) < window:
            audio = np.pad(audio, (0, window - len(audio)))
        wav = audio[None, :]
        lengths = np.array([wav.shape[-1]], dtype=np.int64)
        encoded, encoded_len = self._encoder.run(None, {"wav": wav, "wav_lengths": lengths})
        # Кадры энкодера — по 40 мс; звук идёт столько, сколько было на входе,
        # остальное в окне — набивка тишиной.
        total = int(lengths[0]) / SAMPLE_RATE
        frames = int(min(encoded_len[0], round(total / FRAME_S)))
        frames = max(1, frames)
        encoded = encoded.reshape(encoded.shape[1], -1)

        hidden = int(self._decoder.get_outputs()[2].shape[2])
        h = np.zeros((1, 1, hidden), dtype=np.float32)
        c = np.zeros((1, 1, hidden), dtype=np.float32)
        last = np.zeros((1, 1), dtype=np.int64)
        pieces: list[int] = []
        for frame in range(frames):
            for _ in range(MAX_SYMBOLS):
                dec, h_out, c_out = self._decoder.run(None, {"x": last, "h_in": h, "c_in": c})
                logits = self._joiner.run(
                    None,
                    {
                        "enc": encoded[None, :, frame : frame + 1],
                        "dec": dec.transpose(0, 2, 1),
                    },
                )[0]
                token = int(np.argmax(logits))
                if token >= self._blank:
                    break
                pieces.append(token)
                last = np.array([[token]], dtype=np.int64)
                h, c = h_out, c_out
        return _join_words(self._words, pieces)


def _join_words(table: list[str], pieces: list[int]) -> str:
    """Знаки → текст. Знак с пробелом впереди начинает слово, остальные к нему."""
    words: list[str] = []
    for token in pieces:
        piece = table[token] if token < len(table) else ""
        if piece.startswith("\u2581") or not words:
            words.append(piece.lstrip("\u2581"))
        else:
            words[-1] += piece
    return " ".join(word for word in words if word)


def _read_words(path: Path) -> list[str]:
    with open(path, encoding="utf-8") as file:
        return [line.rstrip("\n") for line in file]
