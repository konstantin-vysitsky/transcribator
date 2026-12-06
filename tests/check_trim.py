"""Проверка обрезки тихих краёв записи.

Запуск: `.venv\\Scripts\\python.exe tests\\check_trim.py`

Разбирается случай, из-за которого длинная диктовка превращалась в одно
слово: «громким» считался уровень выше 25 % полной шкалы, а у микрофона
fifine тихая речь идёт на 2–4 % шкалы. Громким оказывался один щелчок от
включения передачи, первое и последнее громкое место совпадали с ним, и от
23 секунд оставалось полсекунды до щелчка и полсекунды после.

Микрофон не нужен: запись строится из чисел.
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dictation.recorder import SAMPLE_RATE, trim_silence  # noqa: E402

FAILURES: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    print(("  ок   " if condition else "  ПЛОХО ") + name + ("" if condition else f" {detail}"))
    if not condition:
        FAILURES.append(name)


def _samples(seconds: float) -> int:
    return int(seconds * SAMPLE_RATE)


def _tone(seconds: float, amplitude: float, freq: float = 180.0) -> np.ndarray:
    """Тихая речь: ровный тон, будто человек говорит."""
    count = _samples(seconds)
    time = np.arange(count) / SAMPLE_RATE
    return (np.sin(2 * np.pi * freq * time) * amplitude).astype(np.float32)


def _click(seconds: float = 0.1, amplitude: float = 0.28) -> np.ndarray:
    """Щелчок от включения передачи: громко и коротко."""
    count = _samples(seconds)
    rng = np.random.default_rng(7)
    burst = rng.standard_normal(count)
    burst *= np.linspace(1.0, 0.0, count)
    burst /= float(np.max(np.abs(burst)))
    return (burst * amplitude).astype(np.float32)


def _quiet_dictation(seconds: float, amplitude: float = 0.03) -> np.ndarray:
    """Длинная тихая диктовка с паузами: 0.3 с тишины по краям."""
    talk = 1.2
    pause = 0.7
    parts: list[np.ndarray] = []
    while sum(len(part) for part in parts) / SAMPLE_RATE < seconds - 0.6:
        parts.append(_tone(talk, amplitude))
        parts.append(np.zeros(_samples(pause), np.float32))
    speech = np.concatenate(parts)[: _samples(seconds - 0.6)]
    # В конце речи — сказанное слово, а не случайная пауза: тогда обрезка
    # по краям обязана вернуть запись целиком.
    speech[-_samples(1.0):] = _tone(1.0, amplitude)
    return np.concatenate(
        [
            np.zeros(_samples(0.3), np.float32),
            speech,
            np.zeros(_samples(0.3), np.float32),
        ]
    )[: _samples(seconds)]


def test_long_quiet_dictation() -> None:
    print("длинная тихая диктовка со щелчком:")
    speech = _quiet_dictation(22.0)
    click = _click()
    middle = len(speech) // 2
    audio = np.concatenate([speech[:middle], click, speech[middle:]])
    trimmed = trim_silence(audio)
    limit = _samples(4.0)
    print(
        f"       речь 3 % шкалы, щелчок 28 %; исходная {len(audio) / SAMPLE_RATE:.2f} с, "
        f"после обрезки {len(trimmed) / SAMPLE_RATE:.2f} с"
    )
    check(
        "длина не меньше исходной минус 4 с",
        len(trimmed) >= len(audio) - limit,
        f"{len(audio) - len(trimmed)} отсчётов срезано",
    )
    check("длина равна исходной", len(trimmed) == len(audio), f"{len(trimmed)} из {len(audio)}")
    check(
        "середина записи на месте",
        float(np.max(np.abs(trimmed))) >= 0.25,
        f"пик {float(np.max(np.abs(trimmed))) * 100:.1f} %",
    )


def test_single_click_is_not_speech() -> None:
    print("одиночный щелчок в тишине:")
    audio = np.zeros(_samples(10.0), np.float32)
    click = _click()
    audio[_samples(5.0): _samples(5.0) + len(click)] = click
    trimmed = trim_silence(audio)
    print(
        f"       исходная {len(audio) / SAMPLE_RATE:.2f} с, "
        f"после обрезки {len(trimmed) / SAMPLE_RATE:.2f} с"
    )
    check("щелчок не принят за речь", len(trimmed) == len(audio), f"{len(trimmed)} из {len(audio)}")


def test_short_quiet_phrase_still_trimmed() -> None:
    print("короткая тихая фраза с длинной тишиной по краям:")
    phrase = _tone(1.4, 0.025)
    audio = np.concatenate(
        [
            np.zeros(_samples(3.0), np.float32),
            phrase,
            np.zeros(_samples(3.0), np.float32),
        ]
    )
    trimmed = trim_silence(audio)
    print(
        f"       исходная {len(audio) / SAMPLE_RATE:.2f} с, "
        f"после обрезки {len(trimmed) / SAMPLE_RATE:.2f} с"
    )
    check("тишина по краям срезана", len(trimmed) < len(audio), f"{len(trimmed)} из {len(audio)}")
    check("фраза осталась целиком", len(trimmed) >= len(phrase), f"{len(trimmed)} из {len(phrase)}")
    check(
        "осталась примерно одна фраза с запасом",
        len(trimmed) <= _samples(3.6),
        f"{len(trimmed) / SAMPLE_RATE:.2f} с",
    )


def test_no_speech_returns_everything() -> None:
    print("запись без громких мест:")
    audio = np.zeros(_samples(6.0), np.float32)
    trimmed = trim_silence(audio)
    check("запись возвращена целиком", len(trimmed) == len(audio), f"{len(trimmed)} из {len(audio)}")

    empty = np.zeros(0, np.float32)
    check("пустая запись не роняет обрезку", len(trim_silence(empty)) == 0)


def test_edge_cap() -> None:
    print("предел обрезки за вызов:")
    audio = np.zeros(_samples(30.0), np.float32)
    speech = _tone(2.0, 0.03)
    audio[_samples(14.0): _samples(14.0) + len(speech)] = speech
    trimmed = trim_silence(audio)
    cut = len(audio) - len(trimmed)
    print(
        f"       исходная 30.00 с, после обрезки {len(trimmed) / SAMPLE_RATE:.2f} с, "
        f"срезано {cut / SAMPLE_RATE:.2f} с"
    )
    check("всего срезано не больше 4 с", cut <= _samples(4.0), f"{cut / SAMPLE_RATE:.2f} с")
    check("длинная середина не потеряна", len(trimmed) >= _samples(25.0), f"{len(trimmed) / SAMPLE_RATE:.2f} с")


def test_noise_floor_used() -> None:
    print("порог по шуму комнаты:")
    rng = np.random.default_rng(3)
    noise = (rng.standard_normal(_samples(0.5)) * 0.20).astype(np.float32)
    audio = np.zeros(_samples(8.0), np.float32)
    audio[_samples(3.0): _samples(5.0)] = _tone(2.0, 0.8)
    trimmed = trim_silence(audio, noise)
    print(
        f"       шум комнаты ~23 % шкалы, речь 80 %; исходная 8.00 с, "
        f"после обрезки {len(trimmed) / SAMPLE_RATE:.2f} с"
    )
    check("речь выше шума осталась", len(trimmed) >= _samples(2.0), f"{len(trimmed) / SAMPLE_RATE:.2f} с")
    check("тишина по краям срезана", len(trimmed) < len(audio), f"{len(trimmed) / SAMPLE_RATE:.2f} с")


def main() -> int:
    test_long_quiet_dictation()
    test_single_click_is_not_speech()
    test_short_quiet_phrase_still_trimmed()
    test_no_speech_returns_everything()
    test_edge_cap()
    test_noise_floor_used()
    print()
    if FAILURES:
        print(f"ПРОВАЛЕНО: {len(FAILURES)}")
        for name in FAILURES:
            print(f"  - {name}")
        return 1
    print("Всё прошло.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
