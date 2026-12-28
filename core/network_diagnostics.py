"""Диагностические проверки сети с понятными объяснениями и без категоричных выводов."""

from __future__ import annotations

import errno
import socket
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from core.probes import SystemPingProbe, tcp_connect_once, tcp_connections_are_intercepted
from core.validators import normalize_domain, validate_ipv4, validate_port, validate_tcp_target
from models.device import DiagnosticCheckType, DiagnosticStatus
from models.scan_result import ProbeResult

_REFUSED = {errno.ECONNREFUSED, getattr(errno, "ECONNRESET", -1), 10061, 10054}
_TIMEOUT = {errno.ETIMEDOUT, errno.EHOSTUNREACH, errno.ENETUNREACH, 10060, 10065, 10051}


@dataclass(frozen=True, slots=True)
class DiagnosticResult:
    check_type: str
    target: str
    status: str
    duration_ms: int
    summary: str
    explanation: str
    possible_cause: str | None = None


def _elapsed_ms(started: float) -> int:
    return max(1, round((time.perf_counter() - started) * 1000.0))


class NetworkDiagnostics:
    def __init__(
        self,
        *,
        ping_probe: SystemPingProbe | None = None,
        connector: Callable[[str, int, float], int] = tcp_connect_once,
        resolver: Callable[..., Any] = socket.getaddrinfo,
        ping_timeout: float = 0.8,
        tcp_timeout: float = 2.0,
        dns_timeout: float = 3.0,
        proxy_detector: Callable[[], bool] | None = None,
    ) -> None:
        self._ping = ping_probe if ping_probe is not None else SystemPingProbe(ping_timeout)
        self._connector = connector
        self._resolver = resolver
        self._ping_timeout = ping_timeout
        self._tcp_timeout = tcp_timeout
        self._dns_timeout = dns_timeout
        self._proxy_detector = proxy_detector or tcp_connections_are_intercepted

    def _proxy_warning(self, *, check_type: str, target: str) -> DiagnosticResult | None:
        if not self._proxy_detector():
            return None
        return DiagnosticResult(
            check_type=check_type,
            target=target,
            status=DiagnosticStatus.WARNING.value,
            duration_ms=0,
            summary="TCP-проверка недоступна: трафик перехватывается прокси/VPN",
            explanation=(
                "Контрольное TCP-подключение к зарезервированному адресу 192.0.2.1 неожиданно "
                "установилось. В такой среде TCP-соединения перехватываются прозрачным прокси "
                "или VPN, поэтому результат не отражает доступность выбранного узла или порта."
            ),
            possible_cause=(
                "Активен прозрачный прокси, VPN или туннель, перехватывающий TCP-трафик. "
                "Отключите его для достоверной TCP-диагностики."
            ),
        )

    def probe_host(self, ip_address: str) -> ProbeResult:
        """Выполняет ICMP-проверку и возвращает сырой результат зонда."""
        return self._ping.probe(validate_ipv4(ip_address), self._ping_timeout)

    def host_result_from_probe(
        self, ip_address: str, result: ProbeResult, duration_ms: int | None = None
    ) -> DiagnosticResult:
        ip = validate_ipv4(ip_address)
        return self._ping_check(
            check_type=DiagnosticCheckType.PING,
            target=ip,
            success_summary="Узел доступен",
            success_explanation="Узел ответил на ICMP-запрос.",
            failure_summary="Узел не ответил на ICMP-запрос",
            failure_explanation=(
                f"За {int(self._ping_timeout * 1000)} мс ответ от {ip} не получен. "
                "Устройство может быть выключено, недоступно по сети или блокировать ICMP."
            ),
            failure_cause=("Устройство выключено, находится в другой сети или блокирует ICMP-запросы."),
            probe_result=result,
            probe_duration_ms=duration_ms,
        )

    def _ping_check(
        self,
        *,
        check_type: DiagnosticCheckType,
        target: str,
        success_summary: str,
        success_explanation: str,
        failure_summary: str,
        failure_explanation: str,
        failure_cause: str,
        probe_result: ProbeResult | None = None,
        probe_duration_ms: int | None = None,
    ) -> DiagnosticResult:
        if probe_result is None:
            started = time.perf_counter()
            result = self._ping.probe(target, self._ping_timeout)
            duration = _elapsed_ms(started)
        else:
            result = probe_result
            duration = probe_duration_ms if probe_duration_ms is not None else 1
        if result.reachable:
            rtt = (
                f" · {result.response_time_ms:.1f} мс".replace(".", ",")
                if result.response_time_ms is not None
                else ""
            )
            return DiagnosticResult(
                check_type=check_type.value,
                target=target,
                status=DiagnosticStatus.SUCCESS.value,
                duration_ms=duration,
                summary=f"{success_summary}{rtt}",
                explanation=success_explanation,
                possible_cause=None,
            )
        if result.error == "timeout":
            summary = failure_summary
            explanation = f"{failure_explanation} Системная утилита ping не завершилась за отведённое время."
        else:
            summary = failure_summary
            explanation = failure_explanation
        return DiagnosticResult(
            check_type=check_type.value,
            target=target,
            status=DiagnosticStatus.FAILED.value,
            duration_ms=duration,
            summary=summary,
            explanation=explanation,
            possible_cause=failure_cause,
        )

    def check_gateway(self, gateway: str | None) -> DiagnosticResult:
        if not gateway:
            return DiagnosticResult(
                check_type=DiagnosticCheckType.GATEWAY.value,
                target="—",
                status=DiagnosticStatus.WARNING.value,
                duration_ms=0,
                summary="Шлюз не определён",
                explanation="В параметрах активного интерфейса нет IPv4-шлюза по умолчанию.",
                possible_cause=(
                    "Интерфейс не подключён к сети, не получил адрес по DHCP "
                    "или маршрут по умолчанию не настроен."
                ),
            )
        ip = validate_ipv4(gateway)
        return self._ping_check(
            check_type=DiagnosticCheckType.GATEWAY,
            target=ip,
            success_summary="Шлюз доступен",
            success_explanation="Шлюз ответил на ICMP-запрос.",
            failure_summary="Шлюз не ответил на ICMP-запрос",
            failure_explanation=(
                f"За {int(self._ping_timeout * 1000)} мс ответ от {ip} не получен. "
                "Отсутствие ICMP-ответа не обязательно означает неисправность: "
                "шлюз может блокировать ICMP-запросы."
            ),
            failure_cause=(
                "Шлюз выключен или недоступен, либо блокирует ICMP-запросы. "
                "Проверьте подключение к сети и параметры интерфейса."
            ),
        )

    def check_host(self, ip_address: str) -> DiagnosticResult:
        ip = validate_ipv4(ip_address)
        started = time.perf_counter()
        result = self._ping.probe(ip, self._ping_timeout)
        return self.host_result_from_probe(ip, result, _elapsed_ms(started))

    def check_dns_servers(self, servers: Sequence[str]) -> DiagnosticResult:
        valid_servers: list[str] = []
        for server in servers:
            try:
                cleaned = validate_ipv4(server)
            except ValueError:
                continue
            if cleaned not in valid_servers:
                valid_servers.append(cleaned)
        target = ", ".join(valid_servers[:4]) if valid_servers else "—"
        if not valid_servers:
            return DiagnosticResult(
                check_type=DiagnosticCheckType.DNS_SERVERS.value,
                target=target,
                status=DiagnosticStatus.WARNING.value,
                duration_ms=0,
                summary="DNS-серверы не настроены",
                explanation="Для активного интерфейса не указаны IPv4-адреса DNS-серверов.",
                possible_cause="Параметры DNS не получены по DHCP или заданы вручную не полностью.",
            )
        proxy_warning = self._proxy_warning(check_type=DiagnosticCheckType.DNS_SERVERS.value, target=target)
        if proxy_warning is not None:
            return proxy_warning
        started = time.perf_counter()
        available: list[str] = []
        unavailable: list[str] = []
        for server in valid_servers:
            code = self._connector(server, 53, self._tcp_timeout)
            (available if code == 0 else unavailable).append(server)
        duration = _elapsed_ms(started)
        if not available:
            return DiagnosticResult(
                check_type=DiagnosticCheckType.DNS_SERVERS.value,
                target=target,
                status=DiagnosticStatus.FAILED.value,
                duration_ms=duration,
                summary="DNS-серверы не ответили по TCP/53",
                explanation=(
                    f"Проверено серверов: {len(valid_servers)}. Ни один не принял TCP-соединение "
                    "на порту 53. Это указывает на недоступность TCP/53, но не доказывает, "
                    "что DNS-серверы полностью не работают."
                ),
                possible_cause=(
                    "DNS-серверы недоступны, блокируют TCP/53 или указаны неверно. "
                    "Попробуйте проверить разрешение доменного имени."
                ),
            )
        if unavailable:
            status = DiagnosticStatus.WARNING.value
            summary = f"Доступны не все DNS-серверы ({len(available)} из {len(valid_servers)})"
        else:
            status = DiagnosticStatus.SUCCESS.value
            summary = f"DNS-серверы доступны ({len(available)} из {len(valid_servers)})"
        return DiagnosticResult(
            check_type=DiagnosticCheckType.DNS_SERVERS.value,
            target=target,
            status=status,
            duration_ms=duration,
            summary=summary,
            explanation=(
                f"Приняли TCP-соединение на порту 53: {', '.join(available)}."
                + (f" Не ответили: {', '.join(unavailable)}." if unavailable else "")
            ),
            possible_cause=("Часть DNS-серверов недоступна или блокирует TCP/53." if unavailable else None),
        )

    def _resolve(self, domain: str, timeout: float) -> tuple[list[str] | None, str | None, bool]:
        """Возвращает (адреса, текст ошибки, истёк ли тайм-аут)."""
        outcome: dict[str, Any] = {}

        def worker() -> None:
            try:
                infos = self._resolver(domain, 443, socket.AF_INET, socket.SOCK_STREAM)
                addresses: list[str] = []
                for info in infos:
                    try:
                        address = str(info[4][0])
                        if address not in addresses:
                            addresses.append(address)
                    except (IndexError, TypeError):
                        continue
                outcome["addresses"] = addresses
            except OSError as exc:
                outcome["error"] = str(exc) or exc.__class__.__name__

        thread = threading.Thread(target=worker, name="netwatch-dns", daemon=True)
        thread.start()
        thread.join(timeout)
        if thread.is_alive():
            return None, None, True
        if "error" in outcome:
            return None, str(outcome["error"]), False
        return list(outcome.get("addresses", [])), None, False

    def resolve_domain(self, domain: str, timeout: float | None = None) -> DiagnosticResult:
        normalized = normalize_domain(domain)
        started = time.perf_counter()
        addresses, error, timed_out = self._resolve(
            normalized, timeout if timeout is not None else self._dns_timeout
        )
        duration = _elapsed_ms(started)
        check_type = DiagnosticCheckType.DNS_RESOLVE.value
        if timed_out:
            return DiagnosticResult(
                check_type=check_type,
                target=normalized,
                status=DiagnosticStatus.FAILED.value,
                duration_ms=duration,
                summary="Превышено время ожидания DNS",
                explanation=(
                    f"Не удалось получить IPv4-адрес для {normalized} за "
                    f"{self._dns_timeout:.1f} с. Системный резолвер не вернул результат вовремя."
                ),
                possible_cause=("DNS-сервер не отвечает, сеть перегружена или домен не существует."),
            )
        if error is not None or not addresses:
            return DiagnosticResult(
                check_type=check_type,
                target=normalized,
                status=DiagnosticStatus.FAILED.value,
                duration_ms=duration,
                summary="Не удалось разрешить домен",
                explanation=(
                    f"Запрос DNS для {normalized} завершился ошибкой" + (f": {error}." if error else ".")
                ),
                possible_cause=(
                    "Домен указан неверно или не существует, DNS-сервер недоступен, "
                    "либо отсутствует подключение к сети."
                ),
            )
        shown = ", ".join(addresses[:4]) + (" …" if len(addresses) > 4 else "")
        return DiagnosticResult(
            check_type=check_type,
            target=normalized,
            status=DiagnosticStatus.SUCCESS.value,
            duration_ms=duration,
            summary=f"Домен разрешён · {addresses[0]}",
            explanation=f"Получены IPv4-адреса: {shown}.",
            possible_cause=None,
        )

    def check_tcp(self, host: str, port: int | str) -> DiagnosticResult:
        kind, cleaned = validate_tcp_target(host)
        cleaned_port = validate_port(port)
        display_target = f"{host.strip()}:{cleaned_port}"
        check_type = DiagnosticCheckType.TCP_CONNECT.value
        proxy_warning = self._proxy_warning(check_type=check_type, target=display_target)
        if proxy_warning is not None:
            return proxy_warning
        ip = cleaned
        resolve_time = 0.0
        if kind == "domain":
            started_resolve = time.perf_counter()
            addresses, error, timed_out = self._resolve(cleaned, self._dns_timeout)
            resolve_time = (time.perf_counter() - started_resolve) * 1000.0
            if timed_out or error or not addresses:
                return DiagnosticResult(
                    check_type=check_type,
                    target=display_target,
                    status=DiagnosticStatus.FAILED.value,
                    duration_ms=max(1, round(resolve_time)),
                    summary="Не удалось разрешить имя хоста",
                    explanation=(f"Перед TCP-подключением не удалось определить IPv4-адрес для {cleaned}."),
                    possible_cause="Проверьте доменное имя и доступность DNS-сервера.",
                )
            ip = addresses[0]
        started = time.perf_counter()
        code = self._connector(ip, cleaned_port, self._tcp_timeout)
        duration = _elapsed_ms(started)
        if code == 0:
            return DiagnosticResult(
                check_type=check_type,
                target=display_target,
                status=DiagnosticStatus.SUCCESS.value,
                duration_ms=duration,
                summary="TCP-соединение установлено",
                explanation=f"Узел {ip} принял TCP-соединение на порту {cleaned_port}.",
                possible_cause=None,
            )
        if code in _REFUSED:
            return DiagnosticResult(
                check_type=check_type,
                target=display_target,
                status=DiagnosticStatus.FAILED.value,
                duration_ms=duration,
                summary="Соединение отклонено",
                explanation=(
                    f"Узел {ip} ответил отказом (RST) на порт {cleaned_port}: "
                    "порт закрыт или служба не запущена."
                ),
                possible_cause="Служба не запущена, порт закрыт или отклоняется межсетевым экраном.",
            )
        if code in _TIMEOUT:
            return DiagnosticResult(
                check_type=check_type,
                target=display_target,
                status=DiagnosticStatus.FAILED.value,
                duration_ms=duration,
                summary="Нет ответа на TCP-запрос",
                explanation=(
                    f"За {self._tcp_timeout:.1f} с не удалось установить соединение с {ip}:{cleaned_port}."
                ),
                possible_cause=(
                    "Узел недоступен, порт фильтруется межсетевым экраном или трафик блокируется в сети."
                ),
            )
        return DiagnosticResult(
            check_type=check_type,
            target=display_target,
            status=DiagnosticStatus.FAILED.value,
            duration_ms=duration,
            summary=f"Не удалось подключиться (код {code})",
            explanation=f"Система вернула код ошибки {code} при подключении к {ip}:{cleaned_port}.",
            possible_cause="Проверьте адрес, порт, доступность узла и сетевые настройки.",
        )
