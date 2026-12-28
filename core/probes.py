"""Реальные сетевые зонды: ARP (Scapy), ICMP (системный ping), TCP, ARP-таблица, rDNS."""

from __future__ import annotations

import ctypes
import errno
import locale
import math
import os
import re
import shutil
import socket
import subprocess  # nosec B404
import sys
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path

from app.constants import MAX_TCP_PORTS
from core.validators import normalize_mac, sanitize_single_line, validate_ipv4
from models.scan_result import ArpAnswer, ProbeResult, TcpOutcome

_IS_WINDOWS = sys.platform == "win32"
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_TIME_RE = re.compile(
    r"(?:time|время|temps|zeit|tiempo|tempo|czas|tijd)\s*[=<]\s*(\d+(?:[.,]\d+)?)\s*(?:ms|мс)",
    re.IGNORECASE,
)
_TIME_FALLBACK_RE = re.compile(r"[=<]\s*(\d+(?:[.,]\d+)?)\s*(?:ms|мс)", re.IGNORECASE)
_WIN_ARP_RE = re.compile(r"(\d{1,3}(?:\.\d{1,3}){3})\s+([0-9a-fA-F]{2}(?:[-:][0-9a-fA-F]{2}){5})")
_POSIX_ARP_RE = re.compile(r"\((\d{1,3}(?:\.\d{1,3}){3})\)\s+at\s+([0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){5})")
_REFUSED_CODES = {errno.ECONNREFUSED, getattr(errno, "ECONNRESET", -1), 10061, 10054}
_TIMEOUT_ERROR_CODES = {errno.ETIMEDOUT, errno.EHOSTUNREACH, errno.ENETUNREACH, 10060, 10065, 10051}


class ArpUnavailableError(RuntimeError):
    """ARP-зонд недоступен: нет Npcap/raw-сокетов или недостаточно прав."""


def decode_console_output(data: bytes) -> str:
    if not data:
        return ""
    if _IS_WINDOWS:
        try:
            codepage = int(ctypes.windll.kernel32.GetOEMCP())
            return data.decode(f"cp{codepage}", errors="replace")
        except (AttributeError, OSError, LookupError, ValueError):
            pass
    return data.decode(locale.getpreferredencoding(False), errors="replace")


def parse_ping_rtt_ms(output: str) -> float | None:
    for pattern in (_TIME_RE, _TIME_FALLBACK_RE):
        match = pattern.search(output)
        if match:
            try:
                return float(match.group(1).replace(",", "."))
            except ValueError:
                return None
    return None


def parse_arp_table_output(output: str) -> dict[str, str]:
    table: dict[str, str] = {}
    for pattern in (_WIN_ARP_RE, _POSIX_ARP_RE):
        for ip_text, mac_text in pattern.findall(output):
            try:
                ip = validate_ipv4(ip_text)
                mac = normalize_mac(mac_text)
            except ValueError:
                continue
            if mac is None:
                continue
            first_octet = int(mac[:2], 16)
            if first_octet & 0x01:
                continue
            table[ip] = mac
    return table


class ScapyArpProbe:
    """ARP-опрос через Scapy. На Windows требует установленный Npcap."""

    def is_available(self) -> bool:
        if _IS_WINDOWS:
            system_root = Path(os.environ.get("SYSTEMROOT", r"C:\Windows"))
            candidates = (
                system_root / "System32" / "Npcap" / "wpcap.dll",
                system_root / "System32" / "wpcap.dll",
                system_root / "System32" / "Packet.dll",
            )
            return any(path.exists() for path in candidates)
        if os.name == "posix":
            return hasattr(os, "geteuid") and os.geteuid() == 0
        return False

    def probe(
        self,
        interface_name: str,
        targets: Sequence[str],
        timeout: float,
        cancel_event: threading.Event | None = None,
    ) -> list[ArpAnswer]:
        if not targets or (cancel_event is not None and cancel_event.is_set()):
            return []
        if not self.is_available():
            raise ArpUnavailableError("Для ARP-сканирования необходим Npcap")
        try:
            from scapy.all import ARP, Ether, conf, srp
            from scapy.error import Scapy_Exception
        except ImportError as exc:
            raise ArpUnavailableError("Библиотека Scapy недоступна") from exc

        target_set = set(targets)
        previous_verbosity = conf.verb
        conf.verb = 0
        try:
            packet = Ether(dst="ff:ff:ff:ff:ff:ff") / ARP(pdst=list(target_set))
            answered, _ = srp(
                packet,
                iface=interface_name,
                timeout=timeout,
                retry=0,
                verbose=False,
            )
        except (RuntimeError, OSError, PermissionError, Scapy_Exception, ValueError) as exc:
            raise ArpUnavailableError(f"ARP-зонд недоступен: {exc}") from exc
        finally:
            conf.verb = previous_verbosity

        results: dict[str, ArpAnswer] = {}
        for sent, received in answered:
            try:
                ip = validate_ipv4(str(received[ARP].psrc))
                mac = normalize_mac(str(received[ARP].hwsrc))
            except (KeyError, IndexError, AttributeError, ValueError):
                continue
            if mac is None or ip not in target_set:
                continue
            first_octet = int(mac[:2], 16)
            if first_octet & 0x01:
                continue
            rtt: float | None = None
            try:
                delta = float(received.time) - float(sent.time)
                if 0 <= delta <= max(timeout * 2, 1.0):
                    rtt = round(delta * 1000, 1)
            except (AttributeError, TypeError, ValueError):
                rtt = None
            results[ip] = ArpAnswer(ip_address=ip, mac_address=mac, response_time_ms=rtt)
        return list(results.values())


class SystemPingProbe:
    """ICMP-проверка через системную утилиту ping (без shell и без прав администратора)."""

    def __init__(
        self,
        timeout: float = 0.8,
        ping_executable: str | None = None,
        platform: str | None = None,
        runner: Callable[..., subprocess.CompletedProcess[bytes]] | None = None,
    ) -> None:
        self._timeout = timeout
        self._executable = ping_executable
        self._platform = platform or sys.platform
        self._runner = runner or subprocess.run

    def _build_command(self, ip: str, timeout_s: float) -> list[str]:
        executable = self._executable or shutil.which("ping") or "ping"
        if self._platform == "win32":
            wait_ms = max(100, int(timeout_s * 1000))
            return [executable, "-n", "1", "-w", str(wait_ms), "-4", ip]
        wait_s = max(1, math.ceil(timeout_s))
        return [executable, "-c", "1", "-W", str(wait_s), ip]

    def probe(
        self,
        ip_address: str,
        timeout: float | None = None,
        cancel_event: threading.Event | None = None,
    ) -> ProbeResult:
        ip = validate_ipv4(ip_address)
        if cancel_event is not None and cancel_event.is_set():
            return ProbeResult(reachable=False, response_time_ms=None, method="icmp", error="cancelled")
        timeout_s = timeout if timeout is not None else self._timeout
        command = self._build_command(ip, timeout_s)
        started = time.perf_counter()
        try:
            # Адрес проверен валидатором, аргументы передаются списком без shell.
            completed = self._runner(
                command,
                shell=False,
                capture_output=True,
                timeout=timeout_s + 1.5,
                check=False,
                creationflags=_CREATE_NO_WINDOW if _IS_WINDOWS else 0,
            )
        except subprocess.TimeoutExpired:
            return ProbeResult(reachable=False, response_time_ms=None, method="icmp", error="timeout")
        except OSError as exc:
            return ProbeResult(reachable=False, response_time_ms=None, method="icmp", error=str(exc))
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        if completed.returncode != 0:
            return ProbeResult(reachable=False, response_time_ms=None, method="icmp")
        text = decode_console_output(completed.stdout)
        rtt = parse_ping_rtt_ms(text)
        if rtt is None:
            rtt = elapsed_ms
        return ProbeResult(reachable=True, response_time_ms=round(max(rtt, 0.1), 1), method="icmp")


class SystemArpTableReader:
    """Чтение ARP-таблицы ОС: даёт MAC для устройств, найденных через ICMP/TCP."""

    def __init__(self, arp_executable: str | None = None) -> None:
        self._executable = arp_executable

    def read(self) -> dict[str, str]:
        executable = self._executable or shutil.which("arp") or "arp"
        command = [executable, "-a"]
        try:
            # Аргументы фиксированы; shell отключён, тайм-аут ограничен.
            completed = subprocess.run(  # noqa: S603  # nosec B603
                command,
                shell=False,
                capture_output=True,
                timeout=4.0,
                check=False,
                creationflags=_CREATE_NO_WINDOW if _IS_WINDOWS else 0,
            )
        except (OSError, subprocess.TimeoutExpired):
            return {}
        if completed.returncode != 0:
            return {}
        return parse_arp_table_output(decode_console_output(completed.stdout))


class TcpConnectProbe:
    """Ограниченная проверка TCP-портов через connect()."""

    def __init__(self, timeout: float = 0.25, port_validator: Callable[[int], bool] | None = None) -> None:
        self._timeout = timeout
        self._port_validator = port_validator

    @staticmethod
    def _sanitize_ports(ports: Iterable[int]) -> list[int]:
        cleaned: list[int] = []
        seen: set[int] = set()
        for port in ports:
            if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
                raise ValueError("Некорректный номер порта")
            if port not in seen:
                seen.add(port)
                cleaned.append(port)
        if len(cleaned) > MAX_TCP_PORTS:
            raise ValueError("Превышен предел количества проверяемых портов")
        return cleaned

    def probe_ports(
        self,
        ip_address: str,
        ports: Sequence[int],
        timeout: float | None = None,
        cancel_event: threading.Event | None = None,
    ) -> TcpOutcome:
        ip = validate_ipv4(ip_address)
        checked_ports = self._sanitize_ports(ports)
        if self._port_validator is not None:
            checked_ports = [port for port in checked_ports if self._port_validator(port)]
        timeout_s = timeout if timeout is not None else self._timeout
        reachable = False
        open_ports: list[int] = []
        best_ms: float | None = None
        for port in checked_ports:
            if cancel_event is not None and cancel_event.is_set():
                break
            started = time.perf_counter()
            code = -1
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                    sock.settimeout(timeout_s)
                    code = sock.connect_ex((ip, port))
            except OSError as exc:
                code = exc.errno if isinstance(exc.errno, int) else -1
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            if code == 0:
                reachable = True
                open_ports.append(port)
                best_ms = elapsed_ms if best_ms is None else min(best_ms, elapsed_ms)
            elif code in _REFUSED_CODES:
                reachable = True
                best_ms = elapsed_ms if best_ms is None else min(best_ms, elapsed_ms)
        return TcpOutcome(
            reachable=reachable,
            open_ports=tuple(open_ports),
            response_time_ms=round(best_ms, 1) if best_ms is not None else None,
        )


class ReverseDnsResolver:
    """Обратное разрешение имени с жёстким тайм-аутом (daemon-поток не блокирует выход)."""

    def lookup(self, ip_address: str, timeout: float = 0.8) -> str | None:
        ip = validate_ipv4(ip_address)
        result: list[str | None] = [None]

        def worker() -> None:
            try:
                hostname, _, _ = socket.gethostbyaddr(ip)
            except (OSError, UnicodeError):
                return
            cleaned = sanitize_single_line(hostname, 255).rstrip(".")
            if cleaned and cleaned != ip:
                result[0] = cleaned

        thread = threading.Thread(target=worker, name="netwatch-rdns", daemon=True)
        thread.start()
        thread.join(timeout)
        if thread.is_alive():
            return None
        return result[0]


def tcp_connect_once(ip_address: str, port: int, timeout: float) -> int:
    """Одиночная TCP-проверка (используется диагностикой DNS-серверов)."""
    ip = validate_ipv4(ip_address)
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError("Некорректный номер порта")
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            return int(sock.connect_ex((ip, port)))
    except OSError as exc:
        return int(exc.errno) if isinstance(exc.errno, int) else -1


__all__ = [
    "ArpUnavailableError",
    "ReverseDnsResolver",
    "ScapyArpProbe",
    "SystemArpTableReader",
    "SystemPingProbe",
    "TcpConnectProbe",
    "decode_console_output",
    "parse_arp_table_output",
    "parse_ping_rtt_ms",
    "tcp_connect_once",
]
