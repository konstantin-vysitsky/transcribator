"""Выгрузка модели GigaAM (Сбер) в ONNX: распознавание речи без torch.

Вход: веса, уже скачанные пакетом `gigaam` (кэш `~/.cache/gigaam`).
Выход: папка `models/onnx/<модель>`:
  - `<модель>_e2e_encoder.onnx`  — звук → признаки RNN-T (предобработка + энкодер);
  - `<модель>_e2e_decoder.onnx`  — предсказатель RNN-T, шаг за шагом;
  - `<модель>_e2e_joiner.onnx`   — соединитель RNN-T, шаг за шагом;
  - `<модель>_tokens.txt`        — знаки речи по номерам.

Разовая работа, выполняется ПРИ УСТАНОВЛЕННОМ `torch`. Само приложение torch
не зовёт: оно читает готовую папку через onnxruntime (см. `dictation/onnx_model.py`).

Запуск:
    .venv\\Scripts\\python.exe tools\\export_onnx.py
"""

from __future__ import annotations

import argparse
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import torch  # noqa: E402

import transcribe  # noqa: E402

ONNX_DIR = ROOT / "models" / "onnx"

# Сколько звука модель получает за раз, секунд. Звук режется на такие куски
# тем же питоном (см. `dictation/onnx_model.py`), а не внутри ONNX.
SAMPLE_RATE = 16000
WINDOW_S = 12


class _EncoderWithFeatures(torch.nn.Module):
    """Звук → выход энкодера RNN-T, с предобработкой из весов модели.

    Предобработка (окно, мел-фильтры, логарифм) лежит в весах и выгружается
    как есть. Своего расчёта признаков не делаем: даже расхождение в сотые
    доли логарифма заметно держит модель. Мел-признаки считаются умножением
    на весовые матрицы: выгрузка в ONNX не умеет ни стft, ни быстрое
    преобразование Фурье.
    """

    def __init__(self, model) -> None:
        super().__init__()
        preprocessor = model.preprocessor
        featurizer = preprocessor.featurizer
        self.hop_length = int(preprocessor.hop_length)
        self.n_fft = int(preprocessor.n_fft)
        self.center = bool(preprocessor.center)
        self.log_floor = 1e-9
        self.window = featurizer[0].spectrogram.window.reshape(1, -1)
        self.mel_filters = featurizer[0].mel_scale.fb.clone()
        bins_count = self.n_fft // 2 + 1
        # Спектр — умножением на матрицу синусов и косинусов всех частот.
        times = torch.arange(self.n_fft, dtype=torch.float32).unsqueeze(1)
        bins = torch.arange(bins_count, dtype=torch.float32).unsqueeze(0)
        angle = 2 * math.pi * bins * times / self.n_fft
        self.dft_cos = torch.cos(angle)
        self.dft_sin = torch.sin(angle)
        self.encoder = model.encoder

    def forward(self, wav: torch.Tensor, wav_lengths: torch.Tensor):
        features = self.features(wav)
        frame_count = wav_lengths.div(self.hop_length, rounding_mode="floor") + 1
        frame_count = frame_count.clamp_max(features.shape[-1])
        return self.encoder(features, frame_count)

    def features(self, wav: torch.Tensor) -> torch.Tensor:
        """Мел-признаки: окна → спектр → мел-фильтры → логарифм.

        Вход — [партия, сэмплы]; выход — [партия, 64, кадры]. Окна нарезаются
        срезами: свойство `unfold` выгрузка в ONNX не умеет. Работает только
        при выгрузке: звук за раз — одно окно модели.
        """
        if self.center:
            padding = self.n_fft // 2
            wav = torch.nn.functional.pad(wav, (padding, padding), mode="reflect")
        frames = []
        for start in range(0, wav.shape[-1] - self.n_fft + 1, self.hop_length):
            frames.append(wav[:, start : start + self.n_fft][:, None, :])
        windowed = torch.cat(frames, dim=1) * self.window
        real = torch.matmul(windowed, self.dft_cos)
        imag = torch.matmul(windowed, self.dft_sin)
        spectrum = real.square() + imag.square()
        mel = torch.matmul(spectrum, self.mel_filters)
        return torch.log(mel.clamp_min(self.log_floor)).transpose(1, 2)


class _DecoderStep(torch.nn.Module):
    """Шаг предсказателя: прошлый знак и память → новое слово и память."""

    def __init__(self, decoder) -> None:
        super().__init__()
        self.decoder = decoder

    def forward(self, x: torch.Tensor, h: torch.Tensor, c: torch.Tensor):
        return self.decoder(x, h, c)


class _JoinerStep(torch.nn.Module):
    """Шаг соединителя: кусок энкодера и слово → вероятности знаков."""

    def __init__(self, joint) -> None:
        super().__init__()
        self.joint = joint

    def forward(self, enc: torch.Tensor, dec: torch.Tensor):
        # Соединитель ждёт ширину последней осью, а общий расчёт путает
        # порядок осей при партии больше одного.
        return self.joint.joint(enc.transpose(1, 2), dec.transpose(1, 2))


def export_model(model_name: str, destination: Path | None = None) -> Path:
    """Выгрузить модель в ONNX. Возвращает папку с файлами."""
    target = Path(destination) if destination else ONNX_DIR / model_name
    target.mkdir(parents=True, exist_ok=True)

    model, _device, _compute = transcribe.load_model(model_name, 1)
    model.eval()
    with torch.no_grad():
        wrapper = _EncoderWithFeatures(model)
        wav = torch.randn(1, SAMPLE_RATE * WINDOW_S) * 0.05
        wav_lengths = torch.full([1], wav.shape[-1], dtype=torch.long)
        torch.onnx.export(
            wrapper,
            (wav, wav_lengths),
            str(target / f"{model_name}_e2e_encoder.onnx"),
            input_names=["wav", "wav_lengths"],
            output_names=["encoded", "encoded_lengths"],
            dynamic_axes={
                "wav": {0: "batch", 1: "seconds"},
                "wav_lengths": {0: "batch"},
                "encoded": {0: "batch", 2: "frames"},
                "encoded_lengths": {0: "batch"},
            },
            opset_version=17,
            dynamo=False,
        )
        decoder = model.head.decoder
        hidden = decoder.pred_hidden
        torch.onnx.export(
            _DecoderStep(decoder),
            (
                torch.zeros(1, 1, dtype=torch.long),
                torch.zeros(1, 1, hidden),
                torch.zeros(1, 1, hidden),
            ),
            str(target / f"{model_name}_e2e_decoder.onnx"),
            input_names=["x", "h_in", "c_in"],
            output_names=["decoder_out", "h_out", "c_out"],
            dynamic_axes={
                "x": {0: "batch"},
                "h_in": {0: "batch"},
                "c_in": {0: "batch"},
                "decoder_out": {0: "batch"},
                "h_out": {0: "batch"},
                "c_out": {0: "batch"},
            },
            opset_version=17,
            dynamo=False,
        )
        joint = model.head.joint
        torch.onnx.export(
            _JoinerStep(joint),
            (
                # Соединитель: кусок энкодера [ширина, длина] и слово [ширина, 1].
                torch.randn(1, joint.enc_hidden, 1),
                torch.randn(1, joint.pred_hidden, 1),
            ),
            str(target / f"{model_name}_e2e_joiner.onnx"),
            input_names=["enc", "dec"],
            output_names=["joint"],
            # Соединитель работает по одному куску за раз: выгрузка с формой
            # «партия = 1» через него считает образцы по одному.
            dynamic_axes=None,
            opset_version=17,
            dynamo=False,
        )

    tokenizer = model.decoding.tokenizer
    size = tokenizer.model.vocab_size()
    with open(target / f"{model_name}_words.txt", "w", encoding="utf-8") as file:
        for index in range(size):
            file.write(f"{tokenizer.model.IdToPiece(index)}\n")
    return target


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", nargs="?", default=transcribe.DEFAULT_MODEL)
    parser.add_argument("--out", default=None, help="папка для выгрузки")
    args = parser.parse_args()
    target = export_model(args.model, Path(args.out) if args.out else None)
    print(f"готово: {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
