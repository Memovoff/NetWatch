"""Детерминированное размещение узлов логической карты сети.

Узлы располагаются на эллиптических кольцах вокруг шлюза: это лучше использует
широкий экран, чем круговая раскладка, и сохраняет читаемость при 30–50 устройствах.
"""

from __future__ import annotations

import ipaddress
import math
from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class TopologyNodeSpec:
    device_id: int
    ip_address: str
    label: str
    device_type: str
    status: str
    is_gateway: bool = False


@dataclass(frozen=True, slots=True)
class TopologyLayout:
    gateway_device_id: int | None
    gateway_position: tuple[float, float]
    positions: dict[int, tuple[float, float]]
    width: float
    height: float


def _ring_capacity(radius: float, spacing: float, x_scale: float, y_scale: float) -> int:
    radius_x = radius * x_scale
    radius_y = radius * y_scale
    circumference = 2.0 * math.pi * math.sqrt((radius_x * radius_x + radius_y * radius_y) / 2.0)
    return max(1, int(circumference / spacing))


def _plan_rings(
    count: int,
    base_radius: float,
    step: float,
    spacing: float,
    x_scale: float,
    y_scale: float,
) -> list[tuple[float, int]]:
    rings: list[tuple[float, int]] = []
    remaining = count
    radius = base_radius
    while remaining > 0:
        capacity = _ring_capacity(radius, spacing, x_scale, y_scale)
        take = min(capacity, remaining)
        if remaining - take == 1 and take > 2:
            take -= 1
        rings.append((radius, take))
        remaining -= take
        radius += step
    return rings


def compute_topology_layout(
    nodes: Sequence[TopologyNodeSpec],
    *,
    base_radius: float = 180.0,
    ring_step: float = 130.0,
    arc_spacing: float = 180.0,
    margin: float = 110.0,
    x_scale: float = 1.35,
    y_scale: float = 0.82,
) -> TopologyLayout:
    gateway: TopologyNodeSpec | None = None
    for node in nodes:
        if node.is_gateway:
            gateway = node
            break
    others = [node for node in nodes if gateway is None or node.device_id != gateway.device_id]
    # Сначала доступные, затем по категории и IP — положение предсказуемо между сканированиями.
    others.sort(
        key=lambda node: (
            0 if node.status == "online" else 1,
            node.device_type,
            int(ipaddress.IPv4Address(node.ip_address)),
        )
    )
    positions: dict[int, tuple[float, float]] = {}
    gateway_id = gateway.device_id if gateway is not None else None
    if gateway is not None:
        positions[gateway.device_id] = (0.0, 0.0)

    cursor = 0
    for ring_index, (radius, take) in enumerate(
        _plan_rings(len(others), base_radius, ring_step, arc_spacing, x_scale, y_scale)
    ):
        offset = -math.pi / 2 + (math.pi / max(take, 1) if ring_index % 2 else 0.0)
        for index in range(take):
            node = others[cursor + index]
            angle = offset + 2.0 * math.pi * index / max(take, 1)
            positions[node.device_id] = (
                radius * x_scale * math.cos(angle),
                radius * y_scale * math.sin(angle),
            )
        cursor += take

    if positions:
        xs = [point[0] for point in positions.values()]
        ys = [point[1] for point in positions.values()]
    else:
        xs, ys = [0.0], [0.0]
    return TopologyLayout(
        gateway_device_id=gateway_id,
        gateway_position=(0.0, 0.0),
        positions=positions,
        width=(max(xs) - min(xs)) + 2.0 * margin,
        height=(max(ys) - min(ys)) + 2.0 * margin,
    )
