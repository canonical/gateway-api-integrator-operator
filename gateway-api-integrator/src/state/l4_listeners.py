# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Dedicated L4 listeners requested by ``gateway-route`` requirers."""

import logging
from dataclasses import dataclass
from typing import Mapping

from charms.gateway_api_integrator.v1.gateway_route import (
    GatewayRouteRequirerAppData,
    L4Protocol,
)

from .extra_routes import RESERVED_TCP_PORTS, ExtraRoute

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RelationL4Listener:
    """A dedicated L4 Gateway listener requested over a gateway-route relation.

    Attributes:
        relation_id: ID of the relation that requested the listener.
        protocol: Listener protocol.
        port: Gateway listener port.
        hostname: Hostname of the certificate of a tls-terminate listener.
    """

    relation_id: int
    protocol: L4Protocol
    port: int
    hostname: str | None = None

    @property
    def name(self) -> str:
        """Name of the Gateway listener."""
        return f"{self.protocol.value}-{self.port}"


def select_relation_l4_listeners(
    requirer_data: Mapping[int, GatewayRouteRequirerAppData],
    extra_routes: tuple[ExtraRoute, ...],
) -> tuple[RelationL4Listener, ...]:
    """Select the requested L4 listeners that can be created on the Gateway.

    A Gateway cannot serve two listeners on the same protocol family and port, so listeners of
    the ``extra-routes`` option win over relation requests, and between relations the lowest
    relation ID wins. Requests for the HTTP(S) ports are rejected.

    Args:
        requirer_data: Validated requirer data keyed by relation ID.
        extra_routes: Routes configured with the extra-routes option.

    Returns:
        The accepted listeners, ordered by relation ID and request order.
    """
    taken = {(route.protocol.value == "udp", route.port) for route in extra_routes if route.is_l4}
    accepted: list[RelationL4Listener] = []
    for relation_id in sorted(requirer_data):
        for requested in requirer_data[relation_id].l4_listeners:
            is_udp = requested.protocol == L4Protocol.UDP
            if not is_udp and requested.port in RESERVED_TCP_PORTS:
                logger.warning(
                    "Rejected %s: port %s is reserved for HTTP(S)", requested.name, requested.port
                )
                continue
            if (is_udp, requested.port) in taken:
                logger.warning(
                    "Rejected %s requested by relation %s: port already in use",
                    requested.name,
                    relation_id,
                )
                continue
            taken.add((is_udp, requested.port))
            accepted.append(
                RelationL4Listener(
                    relation_id=relation_id,
                    protocol=requested.protocol,
                    port=requested.port,
                    hostname=requested.hostname,
                )
            )
    return tuple(accepted)
