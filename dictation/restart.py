from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

from dictation.app_paths import is_frozen


def relaunch(
    project_root: Path,
    config_path: Path | None = None,
    *,
    delay_s: float = 0.8,
    parent_pid: int | None = None,
) -> None:
    """Запускает новый экземпляр приложения и завершает текущий.

    Из исходников копия поднимается через `spawn_tray.py` и `.venv`: только
    так `-m dictation.main` находит пакеты проекта. В сборке exe запускает
    сам себя — там ни venv, ни spawn_tray рядом нет. Признак «новый экземпляр
    родился раньше старого» обходится `--parent-pid`: новая копия ждёт, пока
    эта завершится, и только потом берёт запрет на единственный экземпляр.
    """
    root = project_root.resolve()
    if is_frozen():
        cmd = [str(Path(sys.executable)), "--tray"]
        if config_path is not None:
            cmd.extend(["--config", str(config_path.resolve())])
        if parent_pid is not None:
            cmd.extend(["--parent-pid", str(parent_pid)])

        time.sleep(delay_s)

        from launch_helper import quiet_kwargs  # noqa: PLC0415 — модуль рядом с exe

        try:
            subprocess.Popen(cmd, cwd=str(root), close_fds=True, **quiet_kwargs())
        except OSError:
            pass
        return

    from launch_helper import spawn_detached

    cmd = [str(root / ".venv" / "Scripts" / "pythonw.exe"), str(root / "spawn_tray.py")]
    if config_path is not None:
        cmd.extend(["--config", str(config_path.resolve())])
    if parent_pid is not None:
        cmd.extend(["--parent-pid", str(parent_pid)])

    time.sleep(delay_s)

    # Отсоединённый запуск (`DETACHED_PROCESS`) отнимает окна у новой копии
    # целиком — и панель диктовки Windows начинает держать на панели задач
    # отдельной кнопкой. `spawn_detached` скрывает окно, но оставляет консоль.
    spawn_detached(cmd, root)
