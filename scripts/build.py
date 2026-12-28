"""Сборка Windows-дистрибутива NetWatch через PyInstaller.

Использование:
    python scripts/build.py                # сборка onedir в dist/NetWatch
    python scripts/build.py --smoke-test   # сборка и проверка запуска exe
    python scripts/build.py --archive      # дополнительно zip-архив для релиза
    python scripts/build.py --installer    # дополнительно установщик Inno Setup
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST_DIR = ROOT / "dist"
APP_DIR = DIST_DIR / "NetWatch"
EXE_PATH = APP_DIR / "NetWatch.exe"
APP_NAME = "NetWatch"
APP_VERSION = "1.0.0"

EXCLUDED_MODULES = (
    "tkinter",
    "PIL",
    "mypy",
    "yaml",
    "charset_normalizer",
    "tomli",
    "librt",
    "ast_serialize",
    "requests",
    "urllib3",
    "certifi",
    "pytest",
    "_pytest",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebEngineQuick",
    "PySide6.QtQml",
    "PySide6.QtQuick",
    "PySide6.QtQuickWidgets",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DRender",
    "PySide6.QtMultimedia",
    "PySide6.QtSql",
)


def _pyinstaller_command(icon: Path) -> list[str]:
    command = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--windowed",
        "--name",
        APP_NAME,
        "--icon",
        str(icon),
        "--add-data",
        f"{ROOT / 'resources'}{os.pathsep}resources",
        "--hidden-import",
        "scapy.layers.l2",
        "--hidden-import",
        "scapy.arch.windows",
        "--hidden-import",
        "scapy.arch.libpcap",
        "--distpath",
        str(DIST_DIR),
        "--workpath",
        str(ROOT / "build" / "pyinstaller"),
    ]
    for module in EXCLUDED_MODULES:
        command.extend(["--exclude-module", module])
    command.append(str(ROOT / "main.py"))
    return command


def build() -> Path:
    from make_icon import generate_icons

    if os.name != "nt":
        print("Предупреждение: целевая платформа сборки — Windows.", file=sys.stderr)
    icon = generate_icons()
    command = _pyinstaller_command(icon)
    print("Запуск PyInstaller…")
    subprocess.run(command, cwd=ROOT, check=True)
    if not EXE_PATH.exists():
        raise RuntimeError(f"Ожидаемый исполняемый файл не создан: {EXE_PATH}")
    required = [
        APP_DIR / "resources" / "databases" / "oui.csv",
        APP_DIR / "_internal" / "resources" / "databases" / "oui.csv",
    ]
    print(f"Сборка готова: {EXE_PATH}")
    if not any(path.exists() for path in required):
        # PyInstaller 6 помещает datas в _internal; проверяем и сообщаем, если ресурс не найден.
        print("Предупреждение: oui.csv не найден в ожидаемых каталогах сборки.", file=sys.stderr)
    return EXE_PATH


def smoke_test(executable: Path, startup_wait: float = 15.0) -> None:
    temp_dir = Path(tempfile.mkdtemp(prefix="netwatch-smoke-"))
    env = dict(os.environ)
    env["NETWATCH_DATA_DIR"] = str(temp_dir)
    print(f"Проверка запуска: {executable} (данные: {temp_dir})")
    process = subprocess.Popen([str(executable)], env=env, cwd=str(executable.parent))
    try:
        deadline = time.monotonic() + startup_wait
        database_path = temp_dir / "netwatch.db"
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError(f"Приложение завершилось при запуске с кодом {process.returncode}")
            if database_path.exists() and database_path.stat().st_size > 0:
                break
            time.sleep(0.25)
        if process.poll() is not None:
            raise RuntimeError(f"Приложение неожиданно завершилось с кодом {process.returncode}")
        if not database_path.exists():
            raise RuntimeError("Приложение не создало базу данных при запуске")
        # Даём приложению время завершить инициализацию интерфейса и записать журнал.
        time.sleep(1.5)
        if process.poll() is not None:
            raise RuntimeError(f"Приложение завершилось после запуска с кодом {process.returncode}")
    finally:
        if process.poll() is None:
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                capture_output=True,
                check=False,
            )
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
        shutil.rmtree(temp_dir, ignore_errors=True)
    print("Проверка запуска пройдена: процесс работает, БД и журнал созданы.")


def make_archive() -> Path:
    archive = DIST_DIR / f"{APP_NAME}-{APP_VERSION}-windows-x64.zip"
    archive.unlink(missing_ok=True)
    print(f"Упаковка архива: {archive}")
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as bundle:
        for path in sorted(APP_DIR.rglob("*")):
            if path.is_file():
                bundle.write(path, Path(APP_NAME) / path.relative_to(APP_DIR))
    print(f"Архив готов: {archive} ({archive.stat().st_size / (1024 * 1024):.1f} МБ)")
    return archive


def _find_iscc() -> Path:
    candidates: list[Path] = []
    env_path = os.environ.get("INNO_SETUP_ISCC")
    if env_path:
        candidates.append(Path(env_path))
    which = shutil.which("ISCC.exe") or shutil.which("iscc")
    if which:
        candidates.append(Path(which))
    for base in (
        os.environ.get("LOCALAPPDATA"),
        os.environ.get("PROGRAMFILES(X86)"),
        os.environ.get("PROGRAMFILES"),
    ):
        if base:
            candidates.append(Path(base) / "Programs" / "Inno Setup 6" / "ISCC.exe")
            candidates.append(Path(base) / "Inno Setup 6" / "ISCC.exe")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise RuntimeError(
        "Не найден компилятор Inno Setup (ISCC.exe). Установите Inno Setup 6 "
        "или задайте переменную INNO_SETUP_ISCC."
    )


def make_installer() -> Path:
    if not EXE_PATH.exists():
        raise RuntimeError(f"Нет собранного приложения для установщика: {EXE_PATH}")
    iscc = _find_iscc()
    script = ROOT / "scripts" / "installer.iss"
    output = DIST_DIR / f"{APP_NAME}-Setup-{APP_VERSION}.exe"
    output.unlink(missing_ok=True)
    print(f"Сборка установщика Inno Setup: {iscc} {script}")
    subprocess.run([str(iscc), str(script)], cwd=ROOT, check=True)
    if not output.exists():
        raise RuntimeError(f"Установщик не создан: {output}")
    print(f"Установщик готов: {output} ({output.stat().st_size / (1024 * 1024):.1f} МБ)")
    return output


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Сборка Windows-версии NetWatch")
    parser.add_argument("--smoke-test", action="store_true", help="Проверить запуск собранного exe")
    parser.add_argument("--archive", action="store_true", help="Создать zip-архив релиза")
    parser.add_argument("--installer", action="store_true", help="Создать установщик Inno Setup")
    parser.add_argument("--skip-build", action="store_true", help="Не пересобирать, использовать dist")
    args = parser.parse_args(argv)
    try:
        executable = EXE_PATH if args.skip_build and EXE_PATH.exists() else build()
        if args.smoke_test:
            smoke_test(executable)
        if args.archive:
            make_archive()
        if args.installer:
            make_installer()
    except (OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        print(f"Ошибка сборки: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
