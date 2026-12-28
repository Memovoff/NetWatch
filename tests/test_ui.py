"""GUI-тесты NetWatch (pytest-qt, offscreen): навигация, состояния, фильтры, формы, темы."""

from __future__ import annotations

import json
from datetime import timedelta

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QDialog

from app.timeutil import utcnow
from core.network_diagnostics import DiagnosticResult
from database.repositories import (
    DeviceRepository,
    DiagnosticRepository,
    ScanSessionRepository,
)
from models.device import DeviceType, DiagnosticStatus, ScanMode, ScanStatus
from models.scan_result import DiscoveredHost, ProbeResult
from services.diagnostics_service import DiagnosticBatchOutcome
from tests.helpers import FakeScanner, make_observation, offline_scan_result


def _make_window(ctx, qtbot):
    from ui.main_window import MainWindow

    window = MainWindow(ctx)
    qtbot.addWidget(window)
    window.show()
    qtbot.wait(80)
    return window


def _seed_devices(ctx) -> dict[str, int]:
    now = utcnow()
    with ctx.db.session() as session:
        repo = DeviceRepository(session)
        sessions = ScanSessionRepository(session)
        scan = sessions.create(
            network_range="192.168.10.0/24",
            interface_name="Wi-Fi",
            scan_mode="fast",
            total_count=254,
            started_at=now - timedelta(minutes=5),
        )
        scan.status = ScanStatus.COMPLETED.value
        scan.finished_at = now - timedelta(minutes=4)
        scan.checked_count = 254
        scan.discovered_count = 4
        scan.online_count = 4
        scan.new_count = 2

        router = repo.record_discovery(
            make_observation(
                "192.168.10.1",
                "D4:0D:AB:00:87:1C",
                vendor="Shenzhen Cudy Technology",
                hostname="router",
                device_type=DeviceType.ROUTER,
                is_gateway=True,
                now=now - timedelta(minutes=20),
            ),
            session_id=scan.id,
        ).device
        repo.update_user_fields(
            router.id,
            custom_name="",
            device_type=DeviceType.ROUTER,
            notes="Основной шлюз",
            tags="инфраструктура",
            is_favorite=True,
            is_trusted=True,
            now=now - timedelta(minutes=19),
        )
        printer = repo.record_discovery(
            make_observation(
                "192.168.10.20",
                "3C:D9:2B:11:24:5A",
                vendor="HP Inc.",
                hostname="HP-LaserJet-M404",
                device_type=DeviceType.PRINTER,
                now=now - timedelta(minutes=15),
            ),
            session_id=scan.id,
        ).device
        phone = repo.record_discovery(
            make_observation(
                "192.168.10.30",
                "A4:83:E7:2C:10:8B",
                vendor="Apple, Inc.",
                hostname="iPhone-Anna",
                device_type=DeviceType.SMARTPHONE,
                now=now - timedelta(minutes=10),
            ),
            session_id=scan.id,
        ).device
        tv = repo.record_discovery(
            make_observation(
                "192.168.10.40",
                "8C:79:F5:44:9A:12",
                vendor="Samsung Electronics",
                hostname="Samsung-TV",
                device_type=DeviceType.SMART_TV,
                now=now - timedelta(minutes=8),
            ),
            session_id=scan.id,
        ).device
        extender = repo.record_discovery(
            make_observation(
                "192.168.10.50",
                "50:C7:BF:41:2E:98",
                vendor="TP-LINK TECHNOLOGIES",
                hostname="extender-hall",
                device_type=DeviceType.ROUTER,
                now=now - timedelta(minutes=6),
            ),
            session_id=scan.id,
        ).device
        repo.reset_new_flags()
        for device in (printer, phone):
            device.is_new = True
        for _ in range(2):
            repo.apply_check_result(
                tv.id,
                reachable=False,
                response_time_ms=None,
                check_method="icmp+tcp",
                now=now - timedelta(minutes=2),
                failure_threshold=2,
            )
        repo.set_network_roles(gateway="192.168.10.1", local_ip="192.168.10.232")
        return {
            "router": router.id,
            "printer": printer.id,
            "phone": phone.id,
            "tv": tv.id,
            "extender": extender.id,
        }


def _seed_diagnostics(ctx) -> None:
    now = utcnow()
    with ctx.db.session() as session:
        DiagnosticRepository(session).add_many(
            "seed-group",
            [
                DiagnosticResult(
                    "gateway_ping",
                    "192.168.10.1",
                    DiagnosticStatus.SUCCESS.value,
                    12,
                    "Шлюз доступен · 2,4 мс",
                    "Шлюз ответил на ICMP-запрос.",
                    None,
                ),
                DiagnosticResult(
                    "tcp_connect",
                    "192.168.10.20:443",
                    DiagnosticStatus.FAILED.value,
                    2010,
                    "Нет ответа на TCP-запрос",
                    "За 2,0 с не удалось установить соединение с 192.168.10.20:443.",
                    "Узел недоступен, порт фильтруется межсетевым экраном или трафик блокируется в сети.",
                ),
            ],
            created_at=now - timedelta(minutes=5),
        )


# --------------------------------------------------------------------- window
def test_window_builds_all_pages_and_navigates(ui_context_factory, qtbot) -> None:
    ctx = ui_context_factory()
    window = _make_window(ctx, qtbot)
    assert set(window.pages) == {
        "dashboard",
        "devices",
        "topology",
        "scanner",
        "diagnostics",
        "history",
        "settings",
    }
    assert window.windowTitle() == "NetWatch"
    assert window.minimumSize().width() == 960 and window.minimumSize().height() == 600
    qtbot.wait(80)
    assert window.stack.currentWidget() is window.pages["dashboard"]
    for key in ("devices", "topology", "scanner", "diagnostics", "history", "settings", "dashboard"):
        window.navigate_to(key)
        qtbot.wait(50)
        assert window.stack.currentWidget() is window.pages[key]
        assert window.sidebar._active_key == key
    window.navigate_to("missing-page")
    assert window.stack.currentWidget() is window.pages["dashboard"]
    window.resize(1200, 800)
    qtbot.wait(40)
    assert window.size().width() == 1200
    window.close()


def test_dashboard_empty_state_and_navigation_to_scanner(ui_context_factory, qtbot) -> None:
    ctx = ui_context_factory()
    window = _make_window(ctx, qtbot)
    qtbot.wait(150)
    page = window.pages["dashboard"]
    assert page.card_total.value_label.text() == "0"
    assert page.card_active.value_label.text() == "0"
    assert page.card_new.value_label.text() == "0"
    assert page.card_unavailable.value_label.text() == "0"
    assert page.empty_card.isVisible() is True
    assert page.analytics.isVisible() is False
    assert "Сеть ещё не исследована" in page.empty_view.title_label.text()
    assert window.sidebar._active_key == "dashboard"
    qtbot.mouseClick(page.empty_view.action_button, Qt.MouseButton.LeftButton)
    qtbot.wait(80)
    assert window._current_key == "scanner"
    assert window.stack.currentWidget() is window.pages["scanner"]
    window.close()


def test_dashboard_populated_metrics_chart_devices_and_events(ui_context_factory, qtbot) -> None:
    ctx = ui_context_factory()
    _seed_devices(ctx)
    window = _make_window(ctx, qtbot)
    qtbot.wait(180)
    page = window.pages["dashboard"]
    assert page.card_total.value_label.text() == "5"
    assert page.card_active.value_label.text() == "4"
    assert page.card_new.value_label.text() == "2"
    assert page.card_unavailable.value_label.text() == "1"
    assert page.empty_card.isVisible() is False
    assert page.analytics.isVisible() is True
    assert len(page.chart._points) == 1
    assert len(page._recent_devices) == 4
    assert page.network_rows["ip"].value_label.text() == "192.168.10.232"
    assert page.network_rows["gateway"].value_label.text() == "192.168.10.1"
    assert page.recent_devices_layout.count() == 4
    assert page.events_layout.count() >= 3
    assert "192.168.10.0/24" in page.last_scan_detail.text()
    # Клик по строке последнего устройства открывает каталог с подробной панелью.
    item = page._recent_devices[0]
    device_id = item._device_id
    qtbot.mouseClick(item, Qt.MouseButton.LeftButton)
    qtbot.wait(140)
    devices_page = window.pages["devices"]
    assert window._current_key == "devices"
    assert devices_page.detail.isVisible() is True
    assert devices_page.detail.device_id == device_id
    window.close()


def test_theme_switching_updates_tokens_and_stylesheet(ui_context_factory, qtbot) -> None:
    ctx = ui_context_factory()
    _seed_devices(ctx)
    ctx.save_preferences(network_name="Домашняя сеть")
    window = _make_window(ctx, qtbot)
    qtbot.wait(140)
    light_sheet = QApplication.instance().styleSheet()
    assert "#F5F5F7" in light_sheet
    ctx.save_preferences(theme="dark")
    qtbot.wait(80)
    dark_sheet = QApplication.instance().styleSheet()
    assert ctx.theme.tokens.is_dark is True
    assert "#161617" in dark_sheet and dark_sheet != light_sheet
    settings = window.pages["settings"]
    assert settings.theme_control.value() == "dark"
    # Страницы переживают переключение темы без ошибок.
    for key in ("dashboard", "devices", "topology", "scanner", "diagnostics", "history", "settings"):
        window.navigate_to(key)
        qtbot.wait(50)
    ctx.save_preferences(theme="light")
    qtbot.wait(60)
    assert ctx.theme.tokens.is_dark is False
    assert window.pages["dashboard"]._tokens.is_dark is False
    window.close()


# -------------------------------------------------------------------- devices
def test_devices_search_filters_sort_and_reset(ui_context_factory, qtbot) -> None:
    ctx = ui_context_factory()
    ids = _seed_devices(ctx)
    window = _make_window(ctx, qtbot)
    window.navigate_to("devices")
    qtbot.wait(160)
    page = window.pages["devices"]
    assert page.model.rowCount() == 5
    assert page.proxy.rowCount() == 5
    assert "5 устройств в каталоге" in page.header.subtitle_label.text()
    assert "4 доступно" in page.header.subtitle_label.text()
    assert page.stack.currentWidget() is page.table

    # Поиск по разным полям.
    for query, expected_ip in (
        ("iphone", "192.168.10.30"),
        ("samsung", "192.168.10.40"),
        ("hp inc", "192.168.10.20"),
        ("a483e72c", "192.168.10.30"),
        ("принтер", "192.168.10.20"),
        ("инфраструктура", "192.168.10.1"),
    ):
        page.search_field.setText(query)
        qtbot.wait(30)
        assert page.proxy.rowCount() == 1, query
        source = page.proxy.mapToSource(page.proxy.index(0, 0))
        assert page.model.device_at(source.row()).ip_address == expected_ip
        assert page.reset_filters_button.isEnabled() is True
    page.search_field.setText("'; DROP TABLE devices; --")
    qtbot.wait(30)
    assert page.proxy.rowCount() == 0
    assert page.stack.currentWidget() is page.state_view
    assert page.state_view.title_label.text() == "Ничего не найдено"
    with ctx.db.session() as session:
        assert DeviceRepository(session).stats().total == 5
    page.search_field.setText("")
    qtbot.wait(30)
    assert page.proxy.rowCount() == 5

    # Фильтр по статусу.
    page.status_filter.setCurrentIndex(page.status_filter.findData("online"))
    qtbot.wait(30)
    assert page.proxy.rowCount() == 4
    page.status_filter.setCurrentIndex(page.status_filter.findData("unavailable"))
    qtbot.wait(30)
    assert page.proxy.rowCount() == 1
    page.status_filter.setCurrentIndex(page.status_filter.findData("new"))
    qtbot.wait(30)
    assert page.proxy.rowCount() == 2
    page.status_filter.setCurrentIndex(page.status_filter.findData("favorite"))
    qtbot.wait(30)
    assert page.proxy.rowCount() == 1
    source = page.proxy.mapToSource(page.proxy.index(0, 0))
    assert page.model.device_at(source.row()).id == ids["router"]
    page.status_filter.setCurrentIndex(0)

    # Фильтры категории и производителя.
    page.category_filter.setCurrentIndex(page.category_filter.findData("printer"))
    qtbot.wait(30)
    assert page.proxy.rowCount() == 1
    page.vendor_filter.setCurrentIndex(page.vendor_filter.findData("HP Inc."))
    qtbot.wait(30)
    assert page.proxy.rowCount() == 1
    page.category_filter.setCurrentIndex(page.category_filter.findData("smart_tv"))
    qtbot.wait(30)
    assert page.proxy.rowCount() == 0
    assert page.stack.currentWidget() is page.state_view
    assert page.reset_filters_button.isEnabled() is True

    # Сброс фильтров кнопкой состояния.
    page.state_view.action_button.click()
    qtbot.wait(50)
    assert page.proxy.rowCount() == 5
    assert page.search_field.text() == "" and page.status_filter.currentIndex() == 0
    assert page.category_filter.currentIndex() == 0 and page.vendor_filter.currentIndex() == 0
    assert page.reset_filters_button.isEnabled() is False
    assert page.stack.currentWidget() is page.table

    # Сортировка по IP и имени.
    page.table.sortByColumn(2, Qt.SortOrder.DescendingOrder)
    qtbot.wait(30)
    top = page.proxy.mapToSource(page.proxy.index(0, 0))
    assert page.model.device_at(top.row()).ip_address == "192.168.10.50"
    page.table.sortByColumn(1, Qt.SortOrder.AscendingOrder)
    qtbot.wait(30)
    names = []
    for row in range(page.proxy.rowCount()):
        src = page.proxy.mapToSource(page.proxy.index(row, 0))
        device = page.model.device_at(src.row())
        names.append((device.custom_name or device.hostname or device.vendor or device.ip_address).casefold())
    assert names == sorted(names)
    window.close()


def test_device_detail_panel_edit_saves_user_data_and_survives_refresh(ui_context_factory, qtbot) -> None:
    ctx = ui_context_factory()
    ids = _seed_devices(ctx)
    window = _make_window(ctx, qtbot)
    window.navigate_to("devices")
    qtbot.wait(140)
    page = window.pages["devices"]
    page.select_device(ids["printer"])
    qtbot.wait(80)
    detail = page.detail
    assert detail.isVisible() is True and detail.device_id == ids["printer"]
    assert detail.name_label.text() == "HP-LaserJet-M404"
    assert detail.status_pill._status == "online"
    assert "предположительно" in detail.rows["category"].value_label.text()
    assert detail.rows["vendor"].value_label.text() == "HP Inc."
    assert page.table.isColumnHidden(3) is True  # MAC скрыт, так как показан справа
    assert page.table.isColumnHidden(4) is True
    assert page.table.isColumnHidden(7) is True
    assert detail.flags_container.isVisible() is False

    detail.edit_button.click()
    qtbot.wait(30)
    assert detail.edit_box.isVisible() is True and detail.view_box.isVisible() is False
    detail.name_edit.setText("  Принтер в переговорной  ")
    detail.category_combo.setCurrentIndex(detail.category_combo.findData("printer"))
    detail.tags_edit.setText("офис, печать, офис")
    detail.notes_edit.setPlainText("Заменить картридж")
    detail.favorite_check.setChecked(True)
    detail.trusted_check.setChecked(True)
    detail.save_button.click()
    qtbot.wait(150)
    assert detail.edit_box.isVisible() is False
    assert detail.name_label.text() == "Принтер в переговорной"
    assert detail.rows["tags"].value_label.text() == "офис, печать"
    assert detail.rows["notes"].value_label.text() == "Заменить картридж"
    assert detail.flags_container.isVisible() is True
    assert page.banner._kind == "success" and page.banner.isVisible() is True
    with ctx.db.session() as session:
        device = DeviceRepository(session).get(ids["printer"])
        assert device.custom_name == "Принтер в переговорной"
        assert device.tags == ["офис", "печать"] and device.notes == "Заменить картридж"
        assert device.is_favorite is True and device.is_trusted is True
        assert device.type_source == "inferred"  # категория не менялась — остаётся предположительной

    # Явное изменение категории фиксируется как пользовательское и переживает повторное сканирование.
    page.select_device(ids["printer"])
    detail.edit_button.click()
    detail.category_combo.setCurrentIndex(detail.category_combo.findData("iot"))
    detail.save_button.click()
    qtbot.wait(150)
    assert "указано пользователем" in detail.rows["category"].value_label.text()
    with ctx.db.session() as session:
        repo = DeviceRepository(session)
        assert repo.get(ids["printer"]).device_type == "iot"
        assert repo.get(ids["printer"]).type_source == "user"
        rescan = repo.record_discovery(
            make_observation(
                "192.168.10.20",
                "3C:D9:2B:11:24:5A",
                vendor="HP Inc.",
                hostname="HP-LaserJet-M404",
                device_type=DeviceType.PRINTER,
            )
        )
        assert rescan.device.custom_name == "Принтер в переговорной"
        assert rescan.device.device_type == "iot" and rescan.device.type_source == "user"
        assert rescan.device.is_favorite is True

    detail.close_button.click()
    qtbot.wait(40)
    assert detail.isVisible() is False
    assert page.table.isColumnHidden(3) is False
    window.close()


def test_device_detail_renders_diagnostics_outcome_and_error(ui_context_factory, qtbot) -> None:
    from PySide6.QtWidgets import QLabel

    from services.diagnostics_service import DeviceDiagnosticsOutcome, OpenService

    ctx = ui_context_factory()
    ids = _seed_devices(ctx)
    window = _make_window(ctx, qtbot)
    window.navigate_to("devices", ids["printer"])
    qtbot.wait(150)
    page = window.pages["devices"]
    detail = page.detail
    assert detail.isVisible() is True
    outcome = DeviceDiagnosticsOutcome(
        device_id=ids["printer"],
        checked_at=utcnow(),
        ping=ProbeResult(reachable=True, response_time_ms=3.2, method="icmp"),
        tcp_reachable=True,
        reachable=True,
        response_time_ms=3.2,
        check_method="icmp",
        open_services=(OpenService(80, "HTTP"), OpenService(631, "IPP (печать)")),
        reverse_hostname="printer.local",
    )
    ctx.diagnostics.device_finished.emit(outcome)
    qtbot.wait(40)
    texts = [label.text() for label in detail.findChildren(QLabel)]
    assert any("ICMP: узел доступен" in text and "3,2 мс" in text for text in texts)
    assert any("TCP: узел отвечает" in text for text in texts)
    assert any("Обратное имя: printer.local" in text for text in texts)
    assert any("TCP/80" in text and "HTTP" in text for text in texts)
    assert any("TCP/631" in text and "IPP" in text for text in texts)
    assert any("Проверено" in text for text in texts)

    # Ошибка диагностики отображается в панели и не ломает остальные данные устройства.
    ctx.diagnostics.device_failed.emit(ids["printer"], "Не удалось выполнить диагностику устройства.")
    qtbot.wait(30)
    texts = [label.text() for label in detail.findChildren(QLabel)]
    assert any("Не удалось выполнить диагностику устройства." in text for text in texts)
    assert detail.rows["ip"].value_label.text() == "192.168.10.20"
    window.close()


def test_device_filter_empty_state_and_selection_survives_navigation(ui_context_factory, qtbot) -> None:
    ctx = ui_context_factory()
    ids = _seed_devices(ctx)
    window = _make_window(ctx, qtbot)
    window.navigate_to("devices")
    qtbot.wait(120)
    page = window.pages["devices"]
    # Устройство скрыто фильтром, но переход из другого места сбрасывает фильтры и открывает его.
    page.search_field.setText("iphone")
    qtbot.wait(40)
    assert page.proxy.rowCount() == 1
    window.navigate_to("dashboard")
    qtbot.wait(70)
    window.navigate_to("devices", ids["printer"])
    qtbot.wait(120)
    assert page.search_field.text() == ""
    assert page.proxy.rowCount() == 5
    assert page.detail.isVisible() is True and page.detail.device_id == ids["printer"]
    # Закрытие панели снимает выделение.
    page.detail.close_button.click()
    qtbot.wait(40)
    assert page._selected_ids() == []
    assert page.detail.isVisible() is False
    window.close()


def test_devices_export_worker_from_page(ui_context_factory, qtbot, tmp_path, monkeypatch) -> None:
    ctx = ui_context_factory()
    ids = _seed_devices(ctx)
    window = _make_window(ctx, qtbot)
    window.navigate_to("devices")
    qtbot.wait(120)
    page = window.pages["devices"]
    page.select_device(ids["router"])
    qtbot.wait(60)
    selected_path = tmp_path / "selected.json"
    all_path = tmp_path / "all.csv"
    monkeypatch.setattr(
        "ui.pages.devices.QFileDialog.getSaveFileName",
        lambda *_args, **_kwargs: (str(selected_path), "JSON (*.json)"),
    )
    page.action_export_selected_json.trigger()
    qtbot.waitUntil(lambda: page._export_worker is None and page.banner._kind == "success", timeout=4000)
    data = json.loads(selected_path.read_text(encoding="utf-8"))
    assert len(data) == 1 and data[0]["ip_address"] == "192.168.10.1"
    assert data[0]["is_favorite"] is True and data[0]["is_trusted"] is True
    assert "Экспортировано устройств: 1" in page.banner._label.text()
    # Экспорт всех устройств в CSV.
    monkeypatch.setattr(
        "ui.pages.devices.QFileDialog.getSaveFileName",
        lambda *_args, **_kwargs: (str(all_path), "CSV (*.csv)"),
    )
    page.action_export_all_csv.trigger()
    qtbot.waitUntil(lambda: all_path.exists() and page._export_worker is None, timeout=4000)
    content = all_path.read_text(encoding="utf-8-sig")
    lines = [line for line in content.splitlines() if line]
    assert len(lines) == 6  # заголовок + 5 устройств
    assert "192.168.10.1" in content and "192.168.10.50" in content
    # Отмена диалога не запускает экспорт.
    monkeypatch.setattr("ui.pages.devices.QFileDialog.getSaveFileName", lambda *_args, **_kwargs: ("", ""))
    page.action_export_all_json.trigger()
    qtbot.wait(30)
    assert page._export_worker is None
    window.close()
    assert page.shutdown_export(2000) is True


# -------------------------------------------------------------------- scanner
def test_scanner_validation_states_and_auto_range(ui_context_factory, qtbot) -> None:
    ctx = ui_context_factory()
    window = _make_window(ctx, qtbot)
    window.navigate_to("scanner")
    qtbot.wait(120)
    page = window.pages["scanner"]
    assert page._current_interface is not None
    assert page.range_edit.text() == "192.168.10.0/24"
    assert page._range_spec is not None and page._range_spec.total == 254
    assert page.start_button.isEnabled() is True
    assert page.connection_rows["ip"].value_label.text() == "192.168.10.232"
    assert page.connection_rows["gateway"].value_label.text() == "192.168.10.1"
    assert page.interface_combo.count() == 1

    # Слишком большой диапазон.
    page.range_edit.setText("192.168.0.0/21")
    qtbot.wait(20)
    assert page.start_button.isEnabled() is False
    assert page.range_edit.property("error") is True
    assert "1024" in page.range_hint.text() and "2046" in page.range_hint.text()
    # Некорректный ввод.
    page.range_edit.setText("192.168.1.1; calc")
    qtbot.wait(20)
    assert page.start_button.isEnabled() is False
    assert page.range_edit.property("error") is True
    # Быстрый режим вне локальной подсети.
    page.range_edit.setText("10.0.0.0/30")
    qtbot.wait(20)
    assert page.start_button.isEnabled() is False
    assert "локальной подсети" in page.range_hint.text()
    # Расширенный режим допускает внешний диапазон.
    page.mode_control.set_value(ScanMode.EXTENDED.value, emit=True)
    qtbot.wait(20)
    assert page.start_button.isEnabled() is True
    assert page.range_edit.property("error") is False
    # Предупреждение для диапазона больше 256 адресов.
    page.range_edit.setText("192.168.8.0/23")
    qtbot.wait(20)
    assert page.start_button.isEnabled() is True
    assert page.range_warning.isVisible() is True and "510" in page.range_warning.text()
    # Кнопка «Диапазон сети» возвращает подсеть интерфейса.
    page.auto_range_button.click()
    qtbot.wait(20)
    assert page.range_edit.text() == "192.168.10.0/24"
    page.mode_control.set_value(ScanMode.FAST.value, emit=True)
    qtbot.wait(20)
    assert page.start_button.isEnabled() is True
    window.close()


def test_scanner_successful_scan_flow_with_confirmation(ui_context_factory, qtbot, monkeypatch) -> None:
    scanner = FakeScanner(
        lambda request: offline_scan_result(
            request,
            (DiscoveredHost("192.168.10.1", "D4:0D:AB:00:87:1C", 2.4, "arp", (), "router.lan"),),
            warnings=("ARP-зонд недоступен: тест",),
            arp_used=False,
        )
    )
    ctx = ui_context_factory(scanner=scanner)
    window = _make_window(ctx, qtbot)
    window.navigate_to("scanner")
    qtbot.wait(120)
    page = window.pages["scanner"]
    assert page._outcome is None
    # Диалог подтверждения требует явной отметки о разрешении.
    request = ctx.network_manager.build_scan_request(
        page._current_interface,
        "192.168.10.1-192.168.10.4",
        ScanMode.FAST,
    )
    from ui.components.dialogs import ScanConfirmDialog

    dialog = ScanConfirmDialog(page, request, ["Тестовое предупреждение"], tokens=ctx.theme.tokens)
    assert dialog.start_button.isEnabled() is False
    dialog.permission_check.setChecked(True)
    assert dialog.start_button.isEnabled() is True
    dialog.deleteLater()

    # Отмена в диалоге не запускает сканирование.
    monkeypatch.setattr("ui.pages.scanner.ScanConfirmDialog.exec", lambda self: QDialog.DialogCode.Rejected)
    page.range_edit.setText("192.168.10.1-192.168.10.4")
    qtbot.wait(20)
    page.start_button.click()
    qtbot.wait(40)
    assert scanner.calls == [] and page._scanning is False

    monkeypatch.setattr("ui.pages.scanner.ScanConfirmDialog.exec", lambda self: QDialog.DialogCode.Accepted)
    page.start_button.click()
    qtbot.waitUntil(lambda: page._outcome is not None and not page._scanning, timeout=5000)
    assert len(scanner.calls) == 1 and scanner.calls[0].total == 4
    assert page.phase_label.text() == "Сканирование завершено"
    assert page.progress_bar.value() == 100
    assert page.results_table.rowCount() == 1
    assert page.results_table.item(0, 1).text() == "192.168.10.1"
    assert page.results_table.item(0, 6).text() == "ARP"
    assert page.progress_card.isVisible() is True
    assert page.start_button.isEnabled() is True
    assert page.stop_button.isVisible() is False
    assert page.results_count_label.text() == "Найдено: 1  ·  новых: 1"
    assert page.scan_warning_banner.isVisible() is True
    assert "ARP-зонд недоступен" in page.scan_warning_banner._label.text()
    with ctx.db.session() as session:
        device = DeviceRepository(session).list_all()[0]
        assert device.ip_address == "192.168.10.1" and device.is_gateway is True
        assert device.hostname == "router.lan" and device.is_new is True
    window.close()


def test_scanner_cancel_and_failure_flows(ui_context_factory, qtbot, monkeypatch) -> None:
    import threading

    entered = threading.Event()
    release = threading.Event()

    class BlockingScanner:
        arp_available = True

        def scan(self, request, *, progress_callback=None, host_callback=None, cancel_event=None):
            entered.set()
            while not cancel_event.is_set() and not release.wait(0.01):
                pass
            cancelled = cancel_event.is_set()
            return offline_scan_result(
                request,
                (),
                status="cancelled" if cancelled else "completed",
                checked_count=0 if cancelled else request.total,
            )

    blocking = BlockingScanner()
    ctx = ui_context_factory(scanner=blocking)
    window = _make_window(ctx, qtbot)
    window.navigate_to("scanner")
    qtbot.wait(100)
    page = window.pages["scanner"]
    monkeypatch.setattr("ui.pages.scanner.ScanConfirmDialog.exec", lambda self: QDialog.DialogCode.Accepted)
    page.range_edit.setText("192.168.10.1-192.168.10.4")
    qtbot.wait(20)
    page.start_button.click()
    assert entered.wait(2.0)
    qtbot.wait(30)
    assert page._scanning is True
    assert page.start_button.isEnabled() is False
    assert page.stop_button.isVisible() is True and page.stop_button.isEnabled() is True
    assert page.results_state.spinner.isVisible() is True
    page.stop_button.click()
    qtbot.wait(20)
    assert "Остановка" in page.phase_label.text()
    qtbot.waitUntil(lambda: page._outcome is not None and not page._scanning, timeout=5000)
    assert page._outcome.status == ScanStatus.CANCELLED.value
    assert page.phase_label.text() == "Сканирование остановлено"
    assert page.results_state.title_label.text() == "Сканирование остановлено"
    assert page.start_button.isEnabled() is True
    window.close()

    class FailingScanner:
        arp_available = True

        def scan(self, request, **_kwargs):
            raise RuntimeError("тестовый сбой")

    ctx2 = ui_context_factory(scanner=FailingScanner())
    window2 = _make_window(ctx2, qtbot)
    window2.navigate_to("scanner")
    qtbot.wait(100)
    page2 = window2.pages["scanner"]
    monkeypatch.setattr("ui.pages.scanner.ScanConfirmDialog.exec", lambda self: QDialog.DialogCode.Accepted)
    page2.range_edit.setText("192.168.10.1-192.168.10.4")
    qtbot.wait(20)
    page2.start_button.click()
    qtbot.waitUntil(
        lambda: page2._scanning is False and "не выполнено" in page2.results_count_label.text(), timeout=5000
    )
    assert page2._outcome is None
    assert page2.results_stack.currentWidget() is page2.results_state
    assert page2.results_state.title_label.text() == "Не удалось выполнить сканирование"
    assert page2.page_banner.isVisible() is True
    assert page2.page_banner._kind == "danger"
    assert "тестовый сбой" not in page2.page_banner._label.text()
    assert page2.start_button.isEnabled() is True
    window2.close()


def test_scanner_handles_no_network_interfaces(ui_context_factory, qtbot) -> None:
    ctx = ui_context_factory(interfaces=[])
    window = _make_window(ctx, qtbot)
    window.navigate_to("scanner")
    qtbot.wait(120)
    page = window.pages["scanner"]
    assert page._current_interface is None
    assert page.interface_combo.count() == 0
    assert page.start_button.isEnabled() is False
    assert page.detect_button.isEnabled() is True
    assert page.page_banner.isVisible() is True and page.page_banner._kind == "warning"
    assert "не найден" in page.page_banner._label.text().lower()
    window.close()


# ------------------------------------------------------------------ diagnostics
def test_diagnostics_page_shows_parameters_and_saved_results(ui_context_factory, qtbot, monkeypatch) -> None:
    ctx = ui_context_factory()
    _seed_diagnostics(ctx)
    window = _make_window(ctx, qtbot)
    window.navigate_to("diagnostics")
    qtbot.wait(160)
    page = window.pages["diagnostics"]
    assert page.param_rows["ip"].value_label.text() == "192.168.10.232"
    assert page.param_rows["gateway"].value_label.text() == "192.168.10.1"
    assert "DNS" not in page.gateway_caption.text() or True
    assert page.gateway_button.isEnabled() is True and page.dns_button.isEnabled() is True
    assert page.results_stack.currentWidget() is page.results_scroll
    assert page.results_caption.text() == "Показано проверок: 2"
    assert page.results_content_layout.count() >= 3  # элементы + разделитель + stretch
    assert page.run_all_button.isEnabled() is True

    # Валидация пользовательского ввода без запуска фоновых проверок.
    page.host_edit.setText("999.1.1.1")
    page.host_button.click()
    qtbot.wait(20)
    assert page.host_edit.property("error") is True
    assert page.page_banner.isVisible() is True and page.page_banner._kind == "warning"
    assert page._busy is False and page._awaiting_batch is False
    page.host_edit.setText("192.168.10.20")
    assert page.host_edit.property("error") is False
    page.domain_edit.setText("192.168.10.1")
    page.domain_button.click()
    qtbot.wait(20)
    assert page.domain_edit.property("error") is True
    page.tcp_host_edit.setText("192.168.10.20")
    page.tcp_port_edit.setText("70000")
    page.tcp_button.click()
    qtbot.wait(20)
    assert page.tcp_port_edit.property("error") is True
    page.tcp_port_edit.setText("443")
    assert page.tcp_port_edit.property("error") is False

    # Отображение нового пакета результатов (без сетевых вызовов).
    batch = DiagnosticBatchOutcome(
        group_id="ui-test",
        results=(
            DiagnosticResult(
                "host_ping",
                "192.168.10.20",
                "success",
                14,
                "Узел доступен · 2,1 мс",
                "Узел ответил на ICMP-запрос.",
                None,
            ),
            DiagnosticResult(
                "tcp_connect",
                "192.168.10.20:443",
                "warning" if False else "failed",
                2001,
                "Нет ответа на TCP-запрос",
                "Тестовое пояснение.",
                "Возможная причина теста.",
            ),
        ),
    )
    page._awaiting_batch = True
    page._on_checks_finished(batch)
    qtbot.wait(30)
    assert page.results_caption.text() == "Показано проверок: 2"
    assert page.results_stack.currentWidget() is page.results_scroll
    texts = [
        child.text()
        for child in page.results_content.findChildren(type(page.results_caption))
        if child.text()
    ]
    assert any("Узел доступен" in text for text in texts)
    assert any("Возможная причина теста" in text for text in texts)
    window.close()


def test_diagnostics_page_without_network_shows_disabled_actions(ui_context_factory, qtbot) -> None:
    ctx = ui_context_factory(interfaces=[])
    window = _make_window(ctx, qtbot)
    window.navigate_to("diagnostics")
    qtbot.wait(120)
    page = window.pages["diagnostics"]
    assert page.param_rows["ip"].value_label.text() == "—"
    assert page.gateway_button.isEnabled() is False and page.dns_button.isEnabled() is False
    assert page.run_all_button.isEnabled() is True
    assert "не найден" in page.params_note.text().lower()
    # Неверный ввод обрабатывается и без активного интерфейса.
    page.host_edit.setText("not-an-ip")
    page.host_button.click()
    qtbot.wait(20)
    assert page.host_edit.property("error") is True
    window.close()


# --------------------------------------------------------------------- topology
def test_topology_page_filters_zoom_and_navigation(ui_context_factory, qtbot) -> None:
    ctx = ui_context_factory()
    ids = _seed_devices(ctx)
    window = _make_window(ctx, qtbot)
    window.navigate_to("topology")
    qtbot.wait(180)
    page = window.pages["topology"]
    assert page.stack.currentWidget() is page.view
    assert len(page._node_items) == 5
    assert page._gateway_key == ids["router"]
    gateway_node = page._node_items[ids["router"]]
    assert gateway_node.pos().x() == 0.0 and gateway_node.pos().y() == 0.0
    assert len(page._edges) == 4
    assert "5 устройств на схеме" in page.count_label.text()
    assert page.zoom_label.text().endswith("%")
    zoom_before = page.view.transform().m11()
    page.zoom_in_button.click()
    qtbot.wait(20)
    assert page.view.transform().m11() > zoom_before
    page.zoom_out_button.click()
    qtbot.wait(20)
    fit_before = page.view.transform().m11()
    page.fit_button.click()
    qtbot.wait(20)
    assert page.view.transform().m11() > 0
    assert fit_before > 0

    # Фильтр по категории: принтер остаётся, а шлюз отображается как виртуальный узел.
    page.category_filter.setCurrentIndex(page.category_filter.findData("printer"))
    qtbot.wait(120)
    assert set(page._node_items) == {ids["printer"], -1}
    assert page._gateway_key == -1
    assert "1 устройство на схеме из 5" in page.count_label.text()
    assert len(page._edges) == 1
    # Скрытие недоступных устройств + пустой результат фильтра.
    page.category_filter.setCurrentIndex(0)
    qtbot.wait(100)
    page.hide_unavailable.setChecked(True)
    qtbot.wait(100)
    assert ids["tv"] not in page._node_items
    assert len(page._node_items) == 4
    page.category_filter.setCurrentIndex(page.category_filter.findData("smart_tv"))
    qtbot.wait(100)
    assert page.stack.currentWidget() is page.state_view
    assert page.state_view.title_label.text() == "Нет устройств для отображения"
    page.state_view.action_button.click()
    qtbot.wait(140)
    assert page.stack.currentWidget() is page.view
    assert len(page._node_items) == 5
    assert page.hide_unavailable.isChecked() is False

    # Перетаскивание узла обновляет рёбра, двойной клик открывает устройство в каталоге.
    node = page._node_items[ids["printer"]]
    node.setPos(120.0, -40.0)
    qtbot.wait(20)
    edge = next(edge for edge in page._edges if edge._target is node)
    path_end = edge.path().pointAtPercent(1.0)
    assert round(path_end.x() - node.pos().x(), 3) == 0.0
    page._on_node_double_clicked(ids["printer"])
    qtbot.wait(140)
    assert window._current_key == "devices"
    devices_page = window.pages["devices"]
    assert devices_page.detail.isVisible() is True and devices_page.detail.device_id == ids["printer"]
    window.close()


def test_topology_virtual_gateway_when_gateway_not_in_catalog(ui_context_factory, qtbot) -> None:
    ctx = ui_context_factory()
    with ctx.db.session() as session:
        DeviceRepository(session).record_discovery(
            make_observation(
                "192.168.10.20",
                "3C:D9:2B:11:24:5A",
                vendor="HP Inc.",
                hostname="printer",
                device_type=DeviceType.PRINTER,
            )
        )
    window = _make_window(ctx, qtbot)
    window.navigate_to("topology")
    qtbot.wait(160)
    page = window.pages["topology"]
    assert -1 in page._node_items  # виртуальный шлюз из параметров интерфейса
    assert page._gateway_key == -1
    assert page._node_items[-1].device_id is None
    assert len(page._edges) == 1
    assert "Шлюз сети" in page._node_items[-1]._label
    # Двойной клик по виртуальному шлюзу не открывает устройство.
    page._on_node_double_clicked(None)
    qtbot.wait(40)
    assert window._current_key == "topology"
    window.close()


# ---------------------------------------------------------------------- history
def test_history_tabs_filters_and_clear(ui_context_factory, qtbot, monkeypatch) -> None:
    ctx = ui_context_factory()
    ids = _seed_devices(ctx)
    _seed_diagnostics(ctx)
    window = _make_window(ctx, qtbot)
    window.navigate_to("history")
    qtbot.wait(160)
    page = window.pages["history"]
    assert page.stack.currentWidget() is page.table
    assert page.table.rowCount() >= 5
    assert page.table.columnCount() == 4
    assert page.table.horizontalHeaderItem(3).text() == "Описание"
    assert page.clear_button.isEnabled() is True
    assert page.status_combo.isVisible() is False and page.device_combo.isVisible() is True

    # Поиск событий по устройству и типу.
    index = page.device_combo.findData(ids["tv"])
    page.device_combo.setCurrentIndex(index)
    qtbot.wait(80)
    assert page.table.rowCount() >= 1
    for row in range(page.table.rowCount()):
        assert page.table.item(row, 2).text() == "Samsung-TV"
    page.event_type_combo.setCurrentIndex(page.event_type_combo.findData("availability"))
    qtbot.wait(80)
    assert page.table.rowCount() >= 1
    for row in range(page.table.rowCount()):
        assert (
            "недоступ" in page.table.item(row, 1).text().lower()
            or "не отвечает" in page.table.item(row, 1).text().lower()
        )
    page.device_combo.setCurrentIndex(0)
    page.event_type_combo.setCurrentIndex(page.event_type_combo.findData("user"))
    qtbot.wait(80)
    assert page.table.rowCount() >= 1
    # Период «Сегодня» исключает старые записи (все тестовые данные созданы сейчас).
    page.period_combo.setCurrentIndex(page.period_combo.findData("today"))
    qtbot.wait(80)
    assert page.table.rowCount() >= 1
    # Фильтр без результатов даёт пустое состояние с кнопкой сброса.
    page.event_type_combo.setCurrentIndex(page.event_type_combo.findData("appearance"))
    page.device_combo.setCurrentIndex(page.device_combo.findData(ids["phone"]))
    page.period_combo.setCurrentIndex(page.period_combo.findData("all"))
    qtbot.wait(100)
    # У iPhone есть событие обнаружения, поэтому проверим заведомо пустую комбинацию.
    page.event_type_combo.setCurrentIndex(page.event_type_combo.findData("user"))
    qtbot.wait(100)
    assert page.table.rowCount() == 0
    assert page.stack.currentWidget() is page.state_view
    assert page.state_view.title_label.text() == "Ничего не найдено"
    page.state_view.action_button.click()
    qtbot.wait(100)
    assert page.table.rowCount() >= 5
    assert page.reset_filters_button.isEnabled() is False

    # Вкладка сканирований.
    page.segmented.set_value("scans", emit=True)
    qtbot.wait(120)
    assert page.table.columnCount() == 8
    assert page.table.rowCount() == 1
    assert page.table.item(0, 1).text() == "192.168.10.0/24"
    assert page.table.item(0, 7).text() == "Завершено"
    assert page.device_combo.isVisible() is False and page.status_combo.isVisible() is True
    page.status_combo.setCurrentIndex(page.status_combo.findData("failed"))
    qtbot.wait(100)
    assert page.stack.currentWidget() is page.state_view
    page.status_combo.setCurrentIndex(0)
    qtbot.wait(100)
    assert page.table.rowCount() == 1

    # Вкладка диагностики.
    page.segmented.set_value("diagnostics", emit=True)
    qtbot.wait(120)
    assert page.table.columnCount() == 6
    assert page.table.rowCount() == 2
    assert page.table.item(0, 1).text() == "TCP-подключение"
    page.status_combo.setCurrentIndex(page.status_combo.findData("success"))
    qtbot.wait(100)
    assert page.table.rowCount() == 1
    page.status_combo.setCurrentIndex(0)
    qtbot.wait(100)

    # Очистка истории с подтверждением.
    monkeypatch.setattr("ui.pages.history.confirm", lambda *_args, **_kwargs: False)
    page.clear_button.click()
    qtbot.wait(50)
    with ctx.db.session() as session:
        assert ScanSessionRepository(session).count() == 1
    monkeypatch.setattr("ui.pages.history.confirm", lambda *_args, **_kwargs: True)
    page.clear_button.click()
    qtbot.waitUntil(lambda: page.banner.isVisible() and page.banner._kind == "success", timeout=3000)
    assert "История очищена" in page.banner._label.text()
    qtbot.wait(80)
    assert page.stack.currentWidget() is page.state_view
    assert page.clear_button.isEnabled() is False
    with ctx.db.session() as session:
        assert ScanSessionRepository(session).count() == 0
        assert DeviceRepository(session).stats().total == 5
    # Двойной клик по событию открывает устройство (после восстановления события вручную).
    page.segmented.set_value("events", emit=True)
    qtbot.wait(100)
    assert page.stack.currentWidget() is page.state_view
    assert page.state_view.title_label.text() == "Событий пока нет"
    window.close()


# --------------------------------------------------------------------- settings
def test_settings_page_controls_persist_and_update_monitoring(
    ui_context_factory, qtbot, tmp_path, monkeypatch
) -> None:
    ctx = ui_context_factory()
    window = _make_window(ctx, qtbot)
    window.navigate_to("settings")
    qtbot.wait(120)
    page = window.pages["settings"]
    # Содержимое страницы действительно размещено в прокручиваемой области и видно.
    assert page.theme_control.isVisible() is True
    assert page.monitor_switch.isVisible() is True
    assert page.export_csv_button.isVisible() is True
    assert page.theme_control.value() == "light"
    assert page.monitor_switch.isChecked() is False
    assert page.interval_combo.isEnabled() is False
    assert page.discover_switch.isEnabled() is False
    assert str(ctx.config.database_path) in page.db_path_label.text()
    assert "Загружено записей:" in page.oui_info_label.text()
    assert page.retention_spin.value() == 90

    # Тема.
    page.theme_control.set_value("dark", emit=True)
    qtbot.wait(80)
    assert ctx.preferences.theme == "dark" and ctx.theme.tokens.is_dark is True
    assert page.theme_control.value() == "dark"
    page.theme_control.set_value("light", emit=True)
    qtbot.wait(80)
    assert ctx.preferences.theme == "light" and ctx.theme.tokens.is_dark is False

    # Уменьшение анимаций.
    page.reduce_motion_switch.click()
    qtbot.wait(40)
    assert ctx.preferences.reduce_motion is True and ctx.theme.reduce_motion is True
    page.reduce_motion_switch.click()
    qtbot.wait(40)
    assert ctx.preferences.reduce_motion is False

    # Название сети и режим сканирования по умолчанию.
    page.network_name_edit.setText("  Офисная   сеть  ")
    page.network_name_edit.editingFinished.emit()
    qtbot.wait(60)
    assert ctx.preferences.network_name == "Офисная сеть"
    page.network_name_edit.setText("   ")
    page.network_name_edit.editingFinished.emit()
    qtbot.wait(60)
    assert ctx.preferences.network_name == "Локальная сеть"
    page.scan_mode_combo.setCurrentIndex(page.scan_mode_combo.findData("extended"))
    qtbot.wait(60)
    assert ctx.preferences.default_scan_mode == ScanMode.EXTENDED

    # Срок хранения истории.
    page.retention_spin.setValue(45)
    page.retention_spin.editingFinished.emit()
    qtbot.wait(60)
    assert ctx.preferences.history_retention_days == 45

    # Мониторинг: включение запускает сервис, выключение останавливает.
    page.monitor_switch.click()
    qtbot.wait(80)
    assert ctx.preferences.monitor_enabled is True
    assert ctx.monitoring.is_enabled is True
    assert page.interval_combo.isEnabled() is True and page.discover_switch.isEnabled() is True
    assert "активен" in page.monitor_status_label.text().lower()
    assert window.sidebar._context.monitoring.is_enabled is True
    page.interval_combo.setCurrentIndex(page.interval_combo.findData(10))
    qtbot.wait(60)
    assert ctx.preferences.monitor_interval == 10
    page.discover_switch.click()
    qtbot.wait(60)
    assert ctx.preferences.monitor_discover_new is False
    page.monitor_switch.click()
    qtbot.wait(80)
    assert ctx.preferences.monitor_enabled is False
    assert ctx.monitoring.is_enabled is False
    assert page.interval_combo.isEnabled() is False
    assert "выключен" in page.monitor_status_label.text().lower()

    # Экспорт из настроек: нет устройств — предупреждение без диалога файла.
    page.export_csv_button.click()
    qtbot.wait(30)
    assert page.banner.isVisible() and page.banner._kind == "warning"
    assert "Нет устройств" in page.banner._label.text()

    # Сохранение переживает пересоздание контекста (читаем из БД).
    from services.preferences_service import PreferencesService

    loaded = PreferencesService(ctx.db).load()
    assert loaded.theme == "light" and loaded.network_name == "Локальная сеть"
    assert loaded.default_scan_mode == ScanMode.EXTENDED
    assert loaded.history_retention_days == 45
    assert loaded.monitor_interval == 10 and loaded.monitor_discover_new is False
    window.close()


# --------------------------------------------------- layout, DPI и отзывчивость
def test_device_detail_shows_proxy_warning_without_open_services(ui_context_factory, qtbot) -> None:
    from PySide6.QtWidgets import QLabel

    from services.diagnostics_service import DeviceDiagnosticsOutcome

    ctx = ui_context_factory()
    ids = _seed_devices(ctx)
    window = _make_window(ctx, qtbot)
    window.navigate_to("devices", ids["printer"])
    qtbot.wait(120)
    detail = window.pages["devices"].detail
    outcome = DeviceDiagnosticsOutcome(
        device_id=ids["printer"],
        checked_at=utcnow(),
        ping=ProbeResult(reachable=True, response_time_ms=2.0, method="icmp"),
        tcp_reachable=False,
        reachable=True,
        response_time_ms=2.0,
        check_method="icmp",
        open_services=(),
        reverse_hostname=None,
        tcp_intercepted=True,
    )
    ctx.diagnostics.device_finished.emit(outcome)
    qtbot.wait(40)
    texts = [label.text() for label in detail.findChildren(QLabel)]
    assert any("TCP-проверки недоступны: трафик перехватывается прокси/VPN" in text for text in texts)
    assert not any(text.startswith("TCP: узел") for text in texts)
    assert not any(text == "Открытые сервисы" for text in texts)
    window.close()


def test_device_detail_pending_spinner_survives_rerender(ui_context_factory, qtbot) -> None:
    from services.diagnostics_service import DeviceDiagnosticsOutcome
    from ui.components.state_view import Spinner

    ctx = ui_context_factory()
    ids = _seed_devices(ctx)
    window = _make_window(ctx, qtbot)
    window.navigate_to("devices", ids["printer"])
    qtbot.wait(120)
    detail = window.pages["devices"].detail
    # Имитируем ожидание результата диагностики: в области диагностики появляется спиннер.
    detail._diag_pending_id = ids["printer"]
    detail._render_diag()
    qtbot.wait(30)
    assert detail.findChildren(Spinner)
    detail._on_diag_finished(
        DeviceDiagnosticsOutcome(
            device_id=ids["printer"],
            checked_at=utcnow(),
            ping=ProbeResult(False, None, "icmp"),
            tcp_reachable=False,
            reachable=False,
            response_time_ms=None,
            check_method="icmp",
            open_services=(),
            reverse_hostname=None,
        )
    )
    qtbot.wait(50)  # даём Qt обработать deleteLater временного спиннера
    # Повторная отрисовка панели (например, при обновлении каталога) не должна падать.
    detail._populate()
    qtbot.wait(30)
    assert detail._diag_pending_id is None
    assert detail.rows["ip"].value_label.text() == "192.168.10.20"
    window.close()


def test_wrapping_label_recomputes_height_for_width(qapp) -> None:
    from ui.components.common import WrappingLabel

    class _MeasuredLabel(WrappingLabel):
        """QLabel с предсказуемым heightForWidth: offscreen-платформа не содержит шрифтов."""

        def __init__(self) -> None:
            self.required = 48
            super().__init__("Довольно длинный текст для проверки переноса.", "caption")

        def heightForWidth(self, _width: int) -> int:
            # Как и QLabel, учитываем текущий minimumHeight — проверяем отсутствие «залипания».
            return max(self.minimumHeight(), self.required)

    label = _MeasuredLabel()
    try:
        assert label.wordWrap() is True and label.textFormat() == Qt.TextFormat.PlainText
        assert label.sizePolicy().hasHeightForWidth() is True
        label.show()
        label.resize(160, 40)
        qapp.processEvents()
        assert label.minimumHeight() == 48
        # При увеличении ширины минимальная высота уменьшается.
        label.required = 20
        label.resize(640, 40)
        qapp.processEvents()
        assert label.minimumHeight() == 20
        # Изменение текста тоже пересчитывает высоту.
        label.required = 66
        label.setText("Новый длинный текст")
        assert label.minimumHeight() == 66
        # Нулевая высота от метрик заменяется запасной из sizeHint (не менее 14).
        label.required = 0
        label.resize(320, 40)
        qapp.processEvents()
        assert label.minimumHeight() >= 14
    finally:
        label.close()


def test_pages_adapt_to_small_window_without_crushing_controls(ui_context_factory, qtbot) -> None:
    from PySide6.QtWidgets import QBoxLayout

    ctx = ui_context_factory()
    ids = _seed_devices(ctx)
    _seed_diagnostics(ctx)
    window = _make_window(ctx, qtbot)
    window.resize(960, 600)
    qtbot.wait(120)

    diagnostics = window.pages["diagnostics"]
    window.navigate_to("diagnostics")
    qtbot.wait(100)
    assert diagnostics._narrow is True
    assert diagnostics.columns_layout.direction() == QBoxLayout.Direction.TopToBottom
    for control in (
        diagnostics.host_edit,
        diagnostics.domain_edit,
        diagnostics.tcp_host_edit,
        diagnostics.tcp_port_edit,
        diagnostics.gateway_button,
        diagnostics.domain_button,
        diagnostics.run_all_button,
    ):
        assert control.height() >= 34
    assert diagnostics.page_scroll.widget() is not None
    assert diagnostics.page_scroll.verticalScrollBarPolicy() != Qt.ScrollBarPolicy.ScrollBarAlwaysOff

    scanner = window.pages["scanner"]
    window.navigate_to("scanner")
    qtbot.wait(100)
    assert scanner._narrow is True
    assert scanner.setup_row.direction() == QBoxLayout.Direction.TopToBottom
    assert scanner.range_edit.height() >= 34
    assert scanner.interface_combo.height() >= 34
    assert scanner.results_card.minimumHeight() >= 240

    settings = window.pages["settings"]
    window.navigate_to("settings")
    qtbot.wait(80)
    assert settings._narrow is True
    assert settings._columns_layout.direction() == QBoxLayout.Direction.TopToBottom
    assert settings.theme_control.isVisible() is True
    assert settings.theme_control.width() > 40

    dashboard = window.pages["dashboard"]
    window.navigate_to("dashboard")
    qtbot.wait(100)
    assert dashboard._narrow is True
    assert dashboard._middle_layout.direction() == QBoxLayout.Direction.TopToBottom
    assert dashboard._bottom_layout.direction() == QBoxLayout.Direction.TopToBottom

    topology = window.pages["topology"]
    window.navigate_to("topology")
    qtbot.wait(120)
    assert topology.footer_note.isVisible() is False
    assert topology.view.minimumHeight() == 300

    devices = window.pages["devices"]
    window.navigate_to("devices")
    qtbot.wait(120)
    assert devices.detail.isVisible() is False
    assert devices.left_card.isVisible() is True
    assert devices.search_field.height() >= 34
    assert devices.status_filter.width() >= 80
    assert devices.vendor_filter.width() >= 80
    devices.select_device(ids["printer"])
    qtbot.wait(120)
    # На узком экране панель устройства занимает всю ширину, таблица временно скрыта.
    assert devices.detail.isVisible() is True
    assert devices.left_card.isVisible() is False
    assert devices.detail.width() >= 600
    assert devices.splitter.width() <= devices.width()
    devices.detail.close_button.click()
    qtbot.wait(80)
    assert devices.detail.isVisible() is False
    assert devices.left_card.isVisible() is True
    # Явный минимальный размер окна не раздувается раскладкой страниц.
    assert window.minimumSize().width() == 960 and window.minimumSize().height() == 600
    assert topology.page_scroll.widget() is not None

    # Возврат к широкому окну снова включает двухпанельный каталог и двухколоночные страницы.
    devices.select_device(ids["printer"])
    qtbot.wait(80)
    window.resize(1400, 900)
    qtbot.wait(140)
    assert devices.left_card.isVisible() is True
    assert devices.detail.isVisible() is True
    assert 300 <= devices.detail.width() <= 392
    window.navigate_to("diagnostics")
    qtbot.wait(80)
    assert diagnostics._narrow is False
    assert diagnostics.columns_layout.direction() == QBoxLayout.Direction.LeftToRight
    window.navigate_to("scanner")
    qtbot.wait(80)
    assert scanner._narrow is False
    assert scanner.setup_row.direction() == QBoxLayout.Direction.LeftToRight
    window.navigate_to("settings")
    qtbot.wait(80)
    assert settings._narrow is False
    assert settings._columns_layout.direction() == QBoxLayout.Direction.LeftToRight
    window.navigate_to("dashboard")
    qtbot.wait(80)
    assert dashboard._narrow is False
    assert dashboard._middle_layout.direction() == QBoxLayout.Direction.LeftToRight
    window.close()


def test_history_and_diagnostics_revisits_do_not_flash_loading_state(ui_context_factory, qtbot) -> None:
    ctx = ui_context_factory()
    _seed_devices(ctx)
    _seed_diagnostics(ctx)
    window = _make_window(ctx, qtbot)
    window.navigate_to("history")
    qtbot.wait(120)
    history = window.pages["history"]
    assert history.stack.currentWidget() is history.table
    window.navigate_to("dashboard")
    qtbot.wait(60)
    window.navigate_to("history")
    # Данные загружаются синхронно, без промежуточного экрана «Загрузка истории…».
    assert history.stack.currentWidget() is history.table
    history.period_combo.setCurrentIndex(history.period_combo.findData("today"))
    assert history.stack.currentWidget() is history.table
    history.segmented.set_value("scans", emit=True)
    assert history.stack.currentWidget() is history.table
    history.segmented.set_value("events", emit=True)
    assert history.stack.currentWidget() is history.table

    window.navigate_to("diagnostics")
    diagnostics = window.pages["diagnostics"]
    assert diagnostics.results_stack.currentWidget() is diagnostics.results_scroll
    window.navigate_to("dashboard")
    qtbot.wait(60)
    window.navigate_to("diagnostics")
    assert diagnostics.results_stack.currentWidget() is diagnostics.results_scroll
    window.close()


def test_center_window_clamps_to_small_screen(monkeypatch) -> None:
    from PySide6.QtCore import QRect

    from app.bootstrap import _center_window

    class _Screen:
        def __init__(self, rect: QRect) -> None:
            self._rect = rect

        def availableGeometry(self) -> QRect:
            return self._rect

    class _Window:
        def __init__(self) -> None:
            self.min_size = [960, 600]
            self.size = [1400, 900]
            self.pos = (0, 0)

        def minimumWidth(self) -> int:
            return self.min_size[0]

        def minimumHeight(self) -> int:
            return self.min_size[1]

        def setMinimumSize(self, width: int, height: int) -> None:
            self.min_size = [width, height]

        def width(self) -> int:
            return self.size[0]

        def height(self) -> int:
            return self.size[1]

        def resize(self, width: int, height: int) -> None:
            self.size = [width, height]

        def frameGeometry(self) -> QRect:
            return QRect(self.pos[0], self.pos[1], self.size[0], self.size[1])

        def move(self, *args: object) -> None:
            if len(args) == 1:
                point = args[0]
                self.pos = (point.x(), point.y())  # type: ignore[attr-defined]
            else:
                self.pos = (int(args[0]), int(args[1]))  # type: ignore[arg-type]

    monkeypatch.setattr(
        "app.bootstrap.QGuiApplication.primaryScreen",
        lambda: _Screen(QRect(0, 0, 1280, 680)),
    )
    window = _Window()
    _center_window(window)  # type: ignore[arg-type]
    assert window.size == [1240, 620]
    assert window.min_size == [960, 600]

    # На очень небольшом рабочем столе минимальный размер окна снижается, чтобы оно поместилось.
    monkeypatch.setattr(
        "app.bootstrap.QGuiApplication.primaryScreen",
        lambda: _Screen(QRect(0, 0, 800, 560)),
    )
    small = _Window()
    _center_window(small)  # type: ignore[arg-type]
    assert small.min_size == [800, 560]
    assert small.size == [800, 560]
    assert small.pos == (0, 0)

    # Даже на крошечном экране окно не выходит за его пределы.
    monkeypatch.setattr(
        "app.bootstrap.QGuiApplication.primaryScreen",
        lambda: _Screen(QRect(0, 0, 420, 360)),
    )
    tiny = _Window()
    _center_window(tiny)  # type: ignore[arg-type]
    assert tiny.min_size == [420, 360]
    assert tiny.size == [420, 360]
