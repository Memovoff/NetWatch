"""Запуск приложения: журналирование, QApplication, контекст и главное окно."""

from __future__ import annotations

import logging
import sys
import traceback
from logging.handlers import RotatingFileHandler
from types import TracebackType

from PySide6.QtGui import QFont, QGuiApplication
from PySide6.QtWidgets import QApplication, QMessageBox

from app.application import AppContext, build_context
from app.config import AppConfig
from app.constants import APP_NAME, APP_VERSION, ORGANIZATION_NAME
from ui.main_window import MainWindow
from ui.styles.theme import ThemeManager

logger = logging.getLogger(__name__)


def configure_logging(config: AppConfig) -> None:
    config.ensure_directories()
    root = logging.getLogger()
    root.setLevel(getattr(logging, config.log_level, logging.INFO))
    for existing in list(root.handlers):
        if isinstance(existing, RotatingFileHandler):
            root.removeHandler(existing)
            existing.close()
    handler = RotatingFileHandler(config.log_path, maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root.addHandler(handler)
    logging.getLogger("scapy").setLevel(logging.ERROR)


def create_application(argv: list[str] | None = None) -> QApplication:
    app = QApplication.instance()
    if isinstance(app, QApplication):
        return app
    application = QApplication(sys.argv if argv is None else argv)
    application.setApplicationName(APP_NAME)
    application.setApplicationVersion(APP_VERSION)
    application.setOrganizationName(ORGANIZATION_NAME)
    application.setStyle("Fusion")
    font = QFont()
    font.setFamilies(["Segoe UI Variable Text", "Segoe UI", "Arial"])
    font.setPixelSize(13)
    application.setFont(font)
    return application


def install_exception_hook() -> None:
    def _hook(
        exc_type: type[BaseException],
        exc_value: BaseException,
        exc_tb: TracebackType | None,
    ) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return
        logger.critical(
            "Необработанное исключение:\n%s",
            "".join(traceback.format_exception(exc_type, exc_value, exc_tb)),
        )
        try:
            if QApplication.instance() is not None:
                QMessageBox.critical(
                    None,
                    APP_NAME,
                    "Произошла непредвиденная ошибка. Приложение может работать нестабильно.\n\n"
                    "Технические подробности сохранены в локальном журнале.",
                )
        except Exception:
            logger.debug("Не удалось показать диалог о необработанной ошибке", exc_info=True)

    sys.excepthook = _hook


def _center_window(window: MainWindow) -> None:
    screen = QGuiApplication.primaryScreen()
    if screen is None:
        return
    available = screen.availableGeometry()
    # На экранах с масштабированием 125–150% логический размер рабочего стола может быть
    # меньше минимального размера окна. Не позволяем окну вылезать за пределы экрана.
    min_width = min(window.minimumWidth(), max(1, available.width()))
    min_height = min(window.minimumHeight(), max(1, available.height()))
    if min_width != window.minimumWidth() or min_height != window.minimumHeight():
        window.setMinimumSize(min_width, min_height)
    target_width = min(window.width(), max(min_width, available.width() - 40))
    target_height = min(window.height(), max(min_height, available.height() - 60))
    if target_width != window.width() or target_height != window.height():
        window.resize(target_width, target_height)
    frame = window.frameGeometry()
    frame.moveCenter(available.center())
    window.move(frame.topLeft())


def run(argv: list[str] | None = None) -> int:
    config = AppConfig()
    configure_logging(config)
    install_exception_hook()
    logger.info("Запуск %s %s", APP_NAME, APP_VERSION)
    application = create_application(argv)
    context: AppContext | None = None
    try:
        context = build_context(config, application)
        window = MainWindow(context)
        _center_window(window)
        window.show()
    except Exception as exc:
        logger.exception("Не удалось запустить приложение")
        QMessageBox.critical(
            None,
            APP_NAME,
            "Не удалось запустить NetWatch.\n\n"
            f"Причина: {exc.__class__.__name__}.\n"
            "Технические подробности сохранены в журнале приложения.",
        )
        if context is not None:
            context.close()
        return 1
    exit_code = application.exec()
    try:
        context.close()
    except Exception:
        logger.exception("Ошибка при завершении приложения")
    logger.info("Завершение работы, код %s", exit_code)
    return int(exit_code)


__all__ = [
    "ThemeManager",
    "configure_logging",
    "create_application",
    "install_exception_hook",
    "run",
]
