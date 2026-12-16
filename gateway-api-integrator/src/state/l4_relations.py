# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""State of the routes requested over gateway-route-tcp and gateway-route-udp."""

import re
from dataclasses import dataclass, field

from charms.gateway_api_integrator.v0.gateway_route_l4 import GatewayRouteL4Request, L4Protocol

from .extra_routes import RESERVED_TCP_PORTS, ExtraRoute, ExtraRouteProtocol

_NAME_INVALID_CHARS_RE = re.compile(r"[^a-z0-9]+")
_MAX_APP_NAME_LENGTH = 24


@dataclass(frozen=True)
class RelationRoutes:
    """Routes derived from the L4 relations.

    Attributes:
        routes: The routes to serve, in the same form as the extra-routes option.
        rejections: Reason of the rejection keyed by the relation ID.
    """

    routes: tuple[ExtraRoute, ...] = ()
    rejections: dict[int, str] = field(default_factory=dict)


def _route_name(protocol: L4Protocol, request: GatewayRouteL4Request) -> str:
    """Build the DNS label naming the route of a request."""
    app = _NAME_INVALID_CHARS_RE.sub("-", request.service.lower()).strip("-")
    return f"rel-{app[:_MAX_APP_NAME_LENGTH].strip('-')}-{protocol.value}-{request.port}"


def select_relation_routes(
    requests: dict[L4Protocol, list[GatewayRouteL4Request]],
    configured_routes: tuple[ExtraRoute, ...],
) -> RelationRoutes:
    """Select the relation requests that can be served and turn them into routes.

    A listener is identified by its protocol family (TCP, including TLS, or UDP) and its port.
    The routes of the extra-routes option take precedence, then the lowest relation ID wins.
    TCP and UDP can use the same port number.

    Args:
        requests: The requests of the gateway-route-tcp and gateway-route-udp relations.
        configured_routes: The routes of the extra-routes option.

    Returns:
        The routes to serve and the reasons for rejecting the others.
    """
    taken = {
        (route.protocol == ExtraRouteProtocol.UDP, route.port)
        for route in configured_routes
        if route.is_l4
    }
    ordered = sorted(
        ((protocol, request) for protocol, items in requests.items() for request in items),
        key=lambda item: (item[1].relation_id, item[0].value),
    )

    routes: list[ExtraRoute] = []
    rejections: dict[int, str] = {}
    for protocol, request in ordered:
        is_udp = protocol == L4Protocol.UDP
        if not is_udp and request.port in RESERVED_TCP_PORTS:
            rejections[request.relation_id] = f"TCP port {request.port} is reserved for HTTP(S)"
            continue
        if (is_udp, request.port) in taken:
            rejections[request.relation_id] = (
                f"{protocol.value.upper()} port {request.port} is already in use"
            )
            continue
        taken.add((is_udp, request.port))

        if is_udp:
            route_protocol = ExtraRouteProtocol.UDP
        elif request.hostname:
            route_protocol = ExtraRouteProtocol.TLS_TERMINATE
        else:
            route_protocol = ExtraRouteProtocol.TCP
        routes.append(
            ExtraRoute(
                name=_route_name(protocol, request),
                protocol=route_protocol,
                service=request.service,
                service_port=request.backend_port,
                port=request.port,
                hostnames=(request.hostname,) if request.hostname else (),
            )
        )
    return RelationRoutes(routes=tuple(routes), rejections=rejections)
