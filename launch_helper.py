from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def project_root() -> Path:
    return Path(__file__).resolve().parent


def quiet_kwargs() -> dict:
    """Не дать Windows открыть окно консоли у дочернего процесса.

    `python.exe` запускает пакетный файл, `cmd`, `taskkill` и прочие консольные
    программы через окно консоли, если её не отключить явно. Окно живёт пару
    секунд и мигает поверх всего экрана — это и был видимый всплеск.
    """
    if sys.platform != "win32":
        return {}
    kwargs: dict = {"creationflags": subprocess.CREATE_NO_WINDOW}
    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startupinfo.wShowWindow = 0  # SW_HIDE: окно просится скрытым
    kwargs["startupinfo"] = startupinfo
    return kwargs


def venv_env(root: Path | None = None) -> dict[str, str]:
    base = (root or project_root()).resolve()
    venv = base / ".venv"
    site_packages = venv / "Lib" / "site-packages"
    env = dict(os.environ)
    env["VIRTUAL_ENV"] = str(venv)
    scripts = str(venv / "Scripts")
    path = env.get("PATH", "")
    if scripts.lower() not in path.lower():
        env["PATH"] = f"{scripts};{path}" if path else scripts
    if site_packages.is_dir():
        env["PYTHONPATH"] = str(site_packages)
    return env


def venv_python(root: Path | None = None) -> Path:
    """Интерпретатор, который умеет запускать код проекта.

    Запуск базовым `python.exe` без окружения venv обходит мост `.venv` и
    теряет пакеты проекта — так падает всё, что запущено через `-m`.
    """
    base = (root or project_root()).resolve()
    venv_python = base / ".venv" / "Scripts" / "python.exe"
    if venv_python.is_file():
        return venv_python.resolve()
    return Path(sys.executable).resolve()


def wait_for_process_exit(pid: int, timeout_s: float = 20.0) -> bool:
    """Дождаться выхода процесса — при перезапуске приложения.

    Новая копия рождается раньше, чем старая отпустит запрет на второй
    экземпляр. Без ожидания она видит запрет и молча сдаётся. В сборке это
    единственный путь перезапуска: `spawn_tray.py` рядом с exe нет.
    """
    if sys.platform != "win32":
        return True
    import ctypes

    kernel32 = ctypes.windll.kernel32
    kernel32.OpenProcess.restype = ctypes.c_void_p
    handle = kernel32.OpenProcess(0x00100000, False, int(pid))  # SYNCHRONIZE
    if not handle:
        return True
    try:
        return kernel32.WaitForSingleObject(ctypes.c_void_p(handle), int(timeout_s * 1000)) == 0
    finally:
        kernel32.CloseHandle(ctypes.c_void_p(handle))


def crash_log_path(root: Path | None = None) -> Path:
    """Куда писать поток вывода приложения, запущенного без консоли.

    Отдельный файл, а не `dictation.log`: журнал пишется с отметкой времени
    самим приложением, а здесь — всё, что выводится в stdout/stderr. Сюда
    попадает в том числе traceback, который интерпретатор печатает перед
    смертью процесса, если падение случится раньше, чем вступит в силу
    `sys.excepthook`.
    """
    return (root or project_root()).resolve() / "dictation-stderr.log"


def redirected_output(root: Path | None = None) -> dict:
    """Открыть файл для вывода дочернего процесса.

    Без этого stdout/stderr уходят в никуда: приложение стартует скрытым, и
    падение дочернего процесса выглядит как «нажал F7 — ничего не
    произошло». Файл открывается в режиме дозаписи и обрезается до разумного
    предела, чтобы не расти бесконечно.
    """
    path = crash_log_path(root)
    try:
        if path.is_file() and path.stat().st_size > 2 * 1024 * 1024:
            path.write_text("", encoding="utf-8")
        handle = path.open("a", encoding="utf-8", buffering=1)
    except OSError:
        return {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    return {"stdout": handle, "stderr": subprocess.STDOUT}


def spawn_detached(cmd: list[str], root: Path | None = None) -> subprocess.Popen:
    """Запустить копию приложения, которая переживёт вызвавшего.

    Широкое отключение окон (`DETACHED_PROCESS`) действует на всю порождённую
    от копии цепочку процессов: у неё не остаётся ни окна, ни собственной
    консоли. Первое же окно, которое ей понадобится, — служебное окно Tk с
    панелью — Windows тогда показывает на панели задач отдельной кнопкой, и
    закреплённый значок теряет полоску работы. Поэтому копия запускается с
    обычной, но скрытой консолью.
    """
    base = (root or project_root()).resolve()
    return subprocess.Popen(
        cmd,
        cwd=str(base),
        env=venv_env(base),
        close_fds=True,
        **quiet_kwargs(),
    )


def resolve_pythonw(root: Path | None = None) -> Path:
    """Return pythonw.exe that runs this project's venv.

    Важно: в pyvenv.cfg строка ``executable`` указывает на базовый Python
    (например ``C:\\Program Files\\Python312\\python.exe``), а не на venv.
    Запуск такого pythonw.exe идёт без моста venv: `python -m` не находит
    пакеты проекта (tinyasr, pystray) и приложение молча падает. Поэтому берём
    pythonw.exe самого venv. Он же в самом venv ссылается на python.exe venv,
    то есть мост на месте.
    """
    base = (root or project_root()).resolve()
    venv_pythonw = base / ".venv" / "Scripts" / "pythonw.exe"
    if venv_pythonw.is_file():
        return venv_pythonw.resolve()
    venv_python = base / ".venv" / "Scripts" / "python.exe"
    if venv_python.is_file():
        return venv_python.resolve()
    return Path(sys.executable).with_name("pythonw.exe").resolve()
