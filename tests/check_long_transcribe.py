"""РЎРєРІРѕР·РЅР°СЏ РїСЂРѕРІРµСЂРєР° СЂР°СЃРїРѕР·РЅР°РІР°РЅРёСЏ РґР»РёРЅРЅРѕР№ Р·Р°РїРёСЃРё РЅР°СЃС‚РѕСЏС‰РёРј РєРѕРґРѕРј РїСЂРёР»РѕР¶РµРЅРёСЏ.

Р—Р°РїСѓСЃРє:
  .venv\\Scripts\\python.exe tests\\check_long_transcribe.py            вЂ” СЃР°РјР°СЏ СЃРІРµР¶Р°СЏ
  .venv\\Scripts\\python.exe tests\\check_long_transcribe.py <С„Р°Р№Р».wav>

РџСЂРѕРІРµСЂСЏРµС‚СЃСЏ С‚Рѕ, РЅР° С‡С‘Рј РїСЂРѕРїР°Р»Р° РґР»РёРЅРЅР°СЏ РґРёРєС‚РѕРІРєР°: `Transcriber.transcribe`
РїРѕР»СѓС‡Р°РµС‚ РЅРµСЃРєРѕР»СЊРєРѕ РјРёРЅСѓС‚ Р·РІСѓРєР° Рё РѕР±СЏР·Р°РЅ РІРµСЂРЅСѓС‚СЊ С‚РµРєСЃС‚, Р° РЅРµ Р·Р°РІРёСЃРЅСѓС‚СЊ.

РћС‚РґРµР»СЊРЅРѕ РїСЂРѕРІРµСЂСЏРµС‚СЃСЏ РЅР°СЂРµР·РєР°: РєСѓСЃРєРё РЅРµ РґР»РёРЅРЅРµРµ РїСЂРµРґРµР»Р°, РєРѕСЂРѕС‚РєР°СЏ Р·Р°РїРёСЃСЊ РёРґС‘С‚
С†РµР»РёРєРѕРј, СЃРєР»РµР№РєР° С‚РµРєСЃС‚Р° РЅРµ РѕСЃС‚Р°РІР»СЏРµС‚ РґРІРѕР№РЅС‹С… РїСЂРѕР±РµР»РѕРІ.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dictation import chunking  # noqa: E402
from dictation.recorder import SAMPLE_RATE  # noqa: E402
from dictation.recording_store import load  # noqa: E402
from dictation.transcriber import Transcriber  # noqa: E402

FAILURES: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    print(("  РѕРє   " if condition else "  РџР›РћРҐРћ ") + name + ("" if condition else f" {detail}"))
    if not condition:
        FAILURES.append(name)


def test_split_rules() -> None:
    print("РїСЂР°РІРёР»Р° РЅР°СЂРµР·РєРё:")
    silence = np.zeros(int(40 * SAMPLE_RATE), dtype=np.float32)
    pieces = chunking.split(silence, SAMPLE_RATE)
    check("РґР»РёРЅРЅР°СЏ Р·Р°РїРёСЃСЊ СЂРµР¶РµС‚СЃСЏ", len(pieces) > 1, str(len(pieces)))
    longest = max(len(p) for p in pieces)
    check(
        "РєСѓСЃРѕРє РЅРµ РґР»РёРЅРЅРµРµ РїСЂРµРґРµР»Р°",
        longest <= int(chunking.MAX_CHUNK_S * SAMPLE_RATE) + 1,
        f"{longest / SAMPLE_RATE:.1f} СЃ",
    )
    covered = sum(len(p) for p in pieces)
    check("РЅРёС‡РµРіРѕ РЅРµ РїРѕС‚РµСЂСЏРЅРѕ РїСЂРё РЅР°СЂРµР·РєРµ", covered == len(silence), f"{covered} != {len(silence)}")

    short = np.zeros(int(5 * SAMPLE_RATE), dtype=np.float32)
    check("РєРѕСЂРѕС‚РєР°СЏ РёРґС‘С‚ РѕРґРЅРёРј РєСѓСЃРєРѕРј", len(chunking.split(short, SAMPLE_RATE)) == 1)

    empty = np.zeros(0, dtype=np.float32)
    check("РїСѓСЃС‚Р°СЏ РЅРµ РґР°С‘С‚ РєСѓСЃРєРѕРІ", chunking.split(empty, SAMPLE_RATE) == [])

    check("СЃРєР»РµР№РєР° СѓР±РёСЂР°РµС‚ РґРІРѕР№РЅС‹Рµ РїСЂРѕР±РµР»С‹", chunking.join_texts(["Р°  Р±", " РІ "]) == "Р° Р± РІ")
    check("СЃРєР»РµР№РєР° РїСЂРѕРїСѓСЃРєР°РµС‚ РїСѓСЃС‚С‹Рµ", chunking.join_texts(["Р°", "", "  ", "Р±"]) == "Р° Р±")


def test_split_on_pause() -> None:
    print("СЂРµР· РїРѕ РїР°СѓР·Р°Рј:")
    # Р“СЂРѕРјРєРёР№ Р·РІСѓРє СЃ С€РёСЂРѕРєРѕР№ С‚РёС€РёРЅРѕР№ РїРѕСЃРµСЂРµРґРёРЅРµ: СЂР°Р·СЂРµР· РґРѕР»Р¶РµРЅ РїРѕРїР°СЃС‚СЊ РІ РЅРµС‘.
    loud = (np.sin(np.linspace(0, 300, int(20 * SAMPLE_RATE))) * 0.4).astype(np.float32)
    pause = np.zeros(int(6 * SAMPLE_RATE), dtype=np.float32)
    audio = np.concatenate([loud, pause, loud])

    cuts = chunking.find_cuts(audio, SAMPLE_RATE)
    check("СЂР°Р·СЂРµР· РЅР°Р№РґРµРЅ", len(cuts) >= 1, str(len(cuts)))
    quiet_zone = range(int(20 * SAMPLE_RATE), int(26 * SAMPLE_RATE))
    check(
        "СЂР°Р·СЂРµР· РїРѕРїР°Р» РІ С‚РёС€РёРЅСѓ, Р° РЅРµ РІ СЂРµС‡СЊ",
        any(cut in quiet_zone for cut in cuts),
        f"СЂР°Р·СЂРµР·С‹: {[round(c / SAMPLE_RATE, 1) for c in cuts]}",
    )


def main() -> int:
    test_split_rules()
    test_split_on_pause()

    root = Path(__file__).resolve().parent.parent
    recordings = root / "записи"

    if len(sys.argv) > 1:
        target = Path(sys.argv[1])
        if not target.is_file():
            target = recordings / sys.argv[1]
    else:
        files = sorted(
            (p for p in recordings.glob("*.wav") if p.is_file()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if not files:
            print()
            print("Р’ РїР°РїРєРµ В«Р·Р°РїРёСЃРёВ» РЅРµС‚ С„Р°Р№Р»РѕРІ вЂ” РїСЂРѕРІРµСЂСЊС‚Рµ РЅР°СЂРµР·РєСѓ Рё Р·Р°РІРµСЂС€Р°Р№С‚Рµ.")
            return 1 if FAILURES else 0
        target = files[0]

    print()
    print(f"Р¶РёРІРѕРµ СЂР°СЃРїРѕР·РЅР°РІР°РЅРёРµ: {target.name}")
    audio = load(target)
    if audio is None:
        check("С„Р°Р№Р» С‡РёС‚Р°РµС‚СЃСЏ", False, str(target))
        return 1

    duration = len(audio) / SAMPLE_RATE
    print(f"       РґР»РёС‚РµР»СЊРЅРѕСЃС‚СЊ {duration:.1f} СЃ")
    pieces = chunking.split(audio, SAMPLE_RATE)
    print(f"       РєСѓСЃРєРѕРІ {len(pieces)}")

    transcriber = Transcriber(model="v3_e2e_rnnt", cpu_threads=6, remove_fillers_enabled=True)
    # РљСѓСЃРєРѕРІ Сѓ СЂР°СЃРїРѕР·РЅР°РІР°РЅРёСЏ СЃС‚РѕР»СЊРєРѕ Р¶Рµ, СЃРєРѕР»СЊРєРѕ РёС… РґР°Р» `_split`: СЃ
    # СЂР°Р·Р±РёРІРєРѕР№ РїРѕ РїР°СѓР·Р°Рј РєСѓСЃРєРё СЃРѕР±РёСЂР°СЋС‚СЃСЏ Р·Р°РЅРѕРІРѕ (СЃРј. `merge_pieces`), Рё
    # РїСЂРµР¶РЅСЏСЏ РЅР°СЂРµР·РєР° С‚СѓС‚ РЅРµ РІ СЃС‡С‘С‚.
    pieces = transcriber._split(audio)
    seen: list[tuple[int, int]] = []
    started = time.time()
    text = transcriber.transcribe(audio, on_progress=lambda d, t: seen.append((d, t)))
    elapsed = time.time() - started

    print(f"       СЂР°СЃРїРѕР·РЅР°РЅРѕ Р·Р° {elapsed:.1f} СЃ")
    check("С‚РµРєСЃС‚ РїРѕР»СѓС‡РµРЅ", bool(text.strip()), "РїСѓСЃС‚Рѕ")
    check("С‚РµРєСЃС‚ РґР»РёРЅРЅС‹Р№", len(text) > 120, f"{len(text)} Р·РЅР°РєРѕРІ")
    check("РїСЂРѕРіСЂРµСЃСЃ РїРѕ РєСѓСЃРєР°Рј СЃРѕРѕР±С‰Р°Р»СЃСЏ", len(seen) == len(pieces), f"{len(seen)} РёР· {len(pieces)}")
    check("РїСЂРѕРіСЂРµСЃСЃ РґРѕС…РѕРґРёС‚ РґРѕ РєРѕРЅС†Р°", seen and seen[-1] == (len(pieces), len(pieces)), str(seen[-1:]))
    check("Р±С‹СЃС‚СЂРµРµ СЂРµР°Р»СЊРЅРѕРіРѕ РІСЂРµРјРµРЅРё", elapsed < duration, f"{elapsed:.1f} РїСЂРѕС‚РёРІ {duration:.1f}")
    check("РґРІРѕР№РЅС‹С… РїСЂРѕР±РµР»РѕРІ РЅРµС‚", "  " not in text)

    print()
    print("РїРµСЂРІС‹Рµ 300 Р·РЅР°РєРѕРІ:")
    print(text[:300])

    print()
    if FAILURES:
        print(f"РџР РћР’РђР›Р•РќРћ: {len(FAILURES)}")
        for name in FAILURES:
            print(f"  - {name}")
        return 1
    print("Р’СЃС‘ РїСЂРѕС€Р»Рѕ: РґР»РёРЅРЅР°СЏ Р·Р°РїРёСЃСЊ СЂР°СЃРїРѕР·РЅР°С‘С‚СЃСЏ.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

