# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Unit tests for the gateway-route-tcp and gateway-route-udp interfaces."""

import json
from typing import ClassVar

import pytest
from charms.gateway_api_integrator.v0.gateway_route_l4 import (
    GATEWAY_ROUTE_TCP_RELATION_NAME,
    GATEWAY_ROUTE_UDP_RELATION_NAME,
    GatewayRouteL4InvalidRelationDataError,
    GatewayRouteL4Provider,
    GatewayRouteL4Request,
    GatewayRouteL4Requirer,
    L4Protocol,
)
from ops import testing
from ops.charm import CharmBase

from state.extra_routes import ExtraRouteProtocol, parse_extra_routes
from state.l4_relations import select_relation_routes


class ProviderCharm(CharmBase):
    """Minimal charm for testing the provider side."""

    META: ClassVar[dict] = {
        "name": "provider-charm",
        "provides": {GATEWAY_ROUTE_UDP_RELATION_NAME: {"interface": "gateway-route-udp"}},
    }

    def __init__(self, *args):
        super().__init__(*args)
        self.udp = GatewayRouteL4Provider(self, GATEWAY_ROUTE_UDP_RELATION_NAME, L4Protocol.UDP)


class RequirerCharm(CharmBase):
    """Minimal charm for testing the requirer side."""

    META: ClassVar[dict] = {
        "name": "requirer-charm",
        "requires": {
            GATEWAY_ROUTE_TCP_RELATION_NAME: {"interface": "gateway-route-tcp"},
            GATEWAY_ROUTE_UDP_RELATION_NAME: {"interface": "gateway-route-udp"},
        },
    }

    def __init__(self, *args):
        super().__init__(*args)
        self.tcp = GatewayRouteL4Requirer(self, GATEWAY_ROUTE_TCP_RELATION_NAME, L4Protocol.TCP)
        self.udp = GatewayRouteL4Requirer(self, GATEWAY_ROUTE_UDP_RELATION_NAME, L4Protocol.UDP)


def test_requirer_publishes_data():
    """
    arrange: a leader requirer related over gateway-route-tcp.
    act: publish a request with a backend port and a hostname.
    assert: the application databag carries the request.
    """
    relation = testing.Relation(
        endpoint=GATEWAY_ROUTE_TCP_RELATION_NAME, interface="gateway-route-tcp"
    )
    ctx = testing.Context(RequirerCharm, meta=RequirerCharm.META)
    with ctx(ctx.on.update_status(), testing.State(leader=True, relations=[relation])) as mgr:
        mgr.charm.tcp.publish_requirer_data(
            port=8883, backend_port=1883, hostname="mqtt.example.com"
        )
        state = mgr.run()

    data = next(iter(state.relations)).local_app_data
    assert json.loads(data["port"]) == 8883
    assert json.loads(data["backend_port"]) == 1883
    assert json.loads(data["hostname"]) == "mqtt.example.com"


def test_requirer_rejects_hostname_for_udp():
    """
    arrange: a requirer related over gateway-route-udp.
    act: publish a request with a hostname.
    assert: the request is rejected.
    """
    relation = testing.Relation(
        endpoint=GATEWAY_ROUTE_UDP_RELATION_NAME, interface="gateway-route-udp"
    )
    ctx = testing.Context(RequirerCharm, meta=RequirerCharm.META)
    state_in = testing.State(leader=True, relations=[relation])
    with (
        ctx(ctx.on.update_status(), state_in) as mgr,
        pytest.raises(GatewayRouteL4InvalidRelationDataError),
    ):
        mgr.charm.udp.publish_requirer_data(port=4433, hostname="a.example.com")


def test_requirer_reads_provider_answer():
    """
    arrange: a relation where the provider rejected the request.
    act: read the provider data.
    assert: the rejection reason is returned.
    """
    relation = testing.Relation(
        endpoint=GATEWAY_ROUTE_UDP_RELATION_NAME,
        interface="gateway-route-udp",
        remote_app_data={
            "gateway_name": json.dumps("gw"),
            "gateway_model": json.dumps("model"),
            "accepted": json.dumps(False),
            "message": json.dumps("UDP port 4433 is already in use"),
        },
    )
    ctx = testing.Context(RequirerCharm, meta=RequirerCharm.META)
    with ctx(ctx.on.update_status(), testing.State(relations=[relation])) as mgr:
        answer = mgr.charm.udp.get_provider_data()

    assert answer is not None
    assert not answer.accepted
    assert answer.message == "UDP port 4433 is already in use"


def test_provider_reads_requests_and_publishes_outcome():
    """
    arrange: a valid, an invalid and a rejected request on gateway-route-udp.
    act: read the requests and publish the outcome.
    assert: invalid data is skipped, the others get an answer.
    """
    valid = testing.Relation(
        endpoint=GATEWAY_ROUTE_UDP_RELATION_NAME,
        interface="gateway-route-udp",
        remote_app_name="tunnel",
        remote_app_data={"port": json.dumps(4433)},
    )
    rejected = testing.Relation(
        endpoint=GATEWAY_ROUTE_UDP_RELATION_NAME,
        interface="gateway-route-udp",
        remote_app_name="other",
        remote_app_data={"port": json.dumps(4433), "backend_port": json.dumps(9000)},
    )
    invalid = testing.Relation(
        endpoint=GATEWAY_ROUTE_UDP_RELATION_NAME,
        interface="gateway-route-udp",
        remote_app_name="broken",
        remote_app_data={"port": json.dumps(70000)},
    )
    ctx = testing.Context(ProviderCharm, meta=ProviderCharm.META)
    state_in = testing.State(leader=True, relations=[valid, rejected, invalid])
    with ctx(ctx.on.update_status(), state_in) as mgr:
        requests = mgr.charm.udp.get_requests()
        mgr.charm.udp.publish_provider_data(
            "gw", "model", "10.0.0.1", rejected={rejected.id: "port already in use"}
        )
        state = mgr.run()

    assert requests == [
        GatewayRouteL4Request(valid.id, "tunnel", 4433, 4433),
        GatewayRouteL4Request(rejected.id, "other", 4433, 9000),
    ]
    out = {rel.id: rel.local_app_data for rel in state.relations}
    assert json.loads(out[valid.id]["accepted"]) is True
    assert json.loads(out[rejected.id]["message"]) == "port already in use"
    assert out[invalid.id] == {}


def _request(relation_id: int, service: str, port: int) -> GatewayRouteL4Request:
    return GatewayRouteL4Request(relation_id, service, port, port)


def test_select_relation_routes_conflicts():
    """
    arrange: requests with overlapping ports and a configured UDP route on 14567.
    act: select the routes.
    assert: configured routes win, the lowest relation ID wins, reserved ports are rejected and
        TCP and UDP share a port number.
    """
    configured = parse_extra_routes(
        json.dumps(
            [
                {
                    "name": "quic",
                    "protocol": "udp",
                    "port": 14567,
                    "service": "emqx",
                    "service_port": 14567,
                }
            ]
        )
    )
    requests = {
        L4Protocol.TCP: [
            _request(7, "late", 4433),
            _request(2, "tunnel", 4433),
            _request(9, "web", 443),
        ],
        L4Protocol.UDP: [_request(3, "tunnel", 4433), _request(8, "quic-app", 14567)],
    }

    result = select_relation_routes(requests, configured)

    assert [(route.name, route.protocol, route.port) for route in result.routes] == [
        ("rel-tunnel-tcp-4433", ExtraRouteProtocol.TCP, 4433),
        ("rel-tunnel-udp-4433", ExtraRouteProtocol.UDP, 4433),
    ]
    assert result.rejections == {
        7: "TCP port 4433 is already in use",
        9: "TCP port 443 is reserved for HTTP(S)",
        8: "UDP port 14567 is already in use",
    }


def test_select_relation_routes_tls_terminate():
    """
    arrange: a TCP request with a hostname.
    act: select the routes.
    assert: the route terminates TLS with the hostname and forwards to the backend port.
    """
    request = GatewayRouteL4Request(1, "emqx", 8883, 1883, "mqtt.example.com")

    result = select_relation_routes({L4Protocol.TCP: [request]}, ())

    (route,) = result.routes
    assert route.protocol == ExtraRouteProtocol.TLS_TERMINATE
    assert route.hostnames == ("mqtt.example.com",)
    assert (route.service, route.service_port, route.port) == ("emqx", 1883, 8883)
