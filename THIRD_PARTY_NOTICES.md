# Сторонние компоненты и данные

NetWatch распространяется по лицензии MIT (см. [LICENSE](LICENSE)). В дистрибутив и репозиторий
входят или используются следующие сторонние компоненты.

| Компонент | Назначение | Лицензия |
|-----------|------------|----------|
| [Python](https://www.python.org/) 3.12 | Среда выполнения | PSF License |
| [PySide6 / Qt 6](https://doc.qt.io/qtforpython-6/) | Графический интерфейс | LGPLv3 / коммерческая |
| [SQLAlchemy](https://www.sqlalchemy.org/) 2.x | ORM и доступ к SQLite | MIT |
| [Scapy](https://scapy.net/) | ARP-опрос (при наличии Npcap) | GPLv2 |
| [psutil](https://github.com/giampaolo/psutil) | Сетевые интерфейсы и статистика | BSD-3-Clause |
| [PyQtGraph](https://www.pyqtgraph.org/) | График активности | MIT |
| [Pydantic / pydantic-settings](https://docs.pydantic.dev/) | Конфигурация и валидация | MIT |
| [NumPy](https://numpy.org/) | Транзитивная зависимость PyQtGraph | BSD-3-Clause |
| [Npcap](https://npcap.com/) (не поставляется) | L2-доступ для Scapy на Windows | Собственная лицензия Npcap |
| Системные API Windows: реестр (`winreg`), IP Helper (`iphlpapi.SendARP`), `ping.exe`, `arp.exe` | Чтение параметров интерфейсов, подтверждение ARP-кандидатов, ICMP/ARP-проверки | Входят в состав Windows |
| [Pillow](https://python-pillow.org/) | Только этап сборки: генерация иконки (dev-зависимость, в сборку не входит — `PIL` исключён из PyInstaller) | MIT-CMU |
| [PyInstaller](https://pyinstaller.org/) | Только этап сборки: Windows exe | GPLv2 с исключением для сборок |
| [pytest](https://pytest.org/), [Ruff](https://docs.astral.sh/ruff/), [mypy](https://mypy-lang.org/), [Bandit](https://bandit.readthedocs.io/), [pip-audit](https://github.com/pypa/pip-audit) | Инструменты разработки и аудита | Не входят в дистрибутив |

## Данные IEEE OUI

Файл `resources/databases/oui.csv` содержит 38 930 префиксов производителей MAC-адресов,
полученных из открытого реестра IEEE OUI через список `nmap-mac-prefixes` проекта Nmap
(`https://github.com/nmap/nmap`). Названия организаций принадлежат их правообладателям. Скрипт
`scripts/update_oui.py` позволяет обновить базу вручную.

## Иконки

Векторные иконки в `ui/styles/icons.py` и иконка приложения `resources/icons/netwatch.*` созданы
для NetWatch в единой стилистике тонких линейных иконок (визуальный язык, близкий к Lucide / SF
Symbols). Сторонние проприетарные шрифты и наборы иконок в дистрибутив не включаются; интерфейс
использует системные шрифты Windows (Segoe UI Variable / Segoe UI).
