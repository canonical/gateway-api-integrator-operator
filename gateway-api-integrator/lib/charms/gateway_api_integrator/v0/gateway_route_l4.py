# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""gateway-route-tcp and gateway-route-udp interface library v0.

The `gateway-route` interface is HTTP only. This library implements its TCP and UDP
counterparts, `gateway-route-tcp` and `gateway-route-udp`, for workloads that need a dedicated
port on the Gateway, such as MQTT, a QUIC endpoint or a tunnel.

The requirer asks for a Gateway listener port. The provider creates the listener and a
`TCPRoute` or `UDPRoute` that forwards the traffic to the Kubernetes Service of the requirer
application, and reports back whether the request was accepted. The requirer creates no
Kubernetes resources, but it must open the backend port on its Service, for example with
`CharmBase.set_ports`, because the Service of a Juju application only exposes opened ports.

A TCP request that sets `hostname` gets a TLS listener that terminates TLS at the Gateway with
the certificate of that hostname. Without it, the TCP traffic is forwarded as is. TCP and UDP
requests are independent, so the same port number can be requested once for each protocol.

The provider rejects a request when the port is reserved for HTTP(S), when another route
already uses the same protocol and port, or when the request is otherwise invalid. A rejected
request is reported with `accepted=False` and a `message`.

## Getting Started

Fetch the library:

```shell
charmcraft fetch-lib charms.gateway_api_integrator.v0.gateway_route_l4
```

### Requirer usage

In the `charmcraft.yaml` of the charm, add the following:

```yaml
requires:
    gateway-route-tcp:
        interface: gateway-route-tcp
    gateway-route-udp:
        interface: gateway-route-udp
```

```python
from charms.gateway_api_integrator.v0.gateway_route_l4 import (
    GATEWAY_ROUTE_TCP_RELATION_NAME,
    GATEWAY_ROUTE_UDP_RELATION_NAME,
    GatewayRouteL4Requirer,
    L4Protocol,
)

class TunnelCharm(CharmBase):
    def __init__(self, *args):
        super().__init__(*args)
        self.tcp = GatewayRouteL4Requirer(self, GATEWAY_ROUTE_TCP_RELATION_NAME, L4Protocol.TCP)
        self.udp = GatewayRouteL4Requirer(self, GATEWAY_ROUTE_UDP_RELATION_NAME, L4Protocol.UDP)
        for endpoint in (GATEWAY_ROUTE_TCP_RELATION_NAME, GATEWAY_ROUTE_UDP_RELATION_NAME):
            self.framework.observe(self.on[endpoint].relation_created, self._reconcile)
            self.framework.observe(self.on[endpoint].relation_changed, self._reconcile)

    def _reconcile(self, _):
        self.unit.set_ports(4433, ops.Port("udp", 4433))
        self.tcp.publish_requirer_data(port=4433)
        self.udp.publish_requirer_data(port=4433)
        answer = self.tcp.get_provider_data()  # None until the provider has answered
```

### Provider usage

In the `charmcraft.yaml` of the charm, add the following:

```yaml
provides:
    gateway-route-tcp:
        interface: gateway-route-tcp
    gateway-route-udp:
        interface: gateway-route-udp
```

```python
from charms.gateway_api_integrator.v0.gateway_route_l4 import (
    GATEWAY_ROUTE_TCP_RELATION_NAME,
    GatewayRouteL4Provider,
    L4Protocol,
)

class GatewayCharm(CharmBase):
    def __init__(self, *args):
        super().__init__(*args)
        self.tcp = GatewayRouteL4Provider(self, GATEWAY_ROUTE_TCP_RELATION_NAME, L4Protocol.TCP)

    def _reconcile(self):
        for request in self.tcp.get_requests():
            ...  # create the listener and the TCPRoute for request.service, request.port, ...
        self.tcp.publish_provider_data(
            gateway_name=..., gateway_model=self.model.name, gateway_address=...,
            rejected={relation_id: "port already in use"},
        )
```
"""

import logging
from dataclasses import dataclass as std_dataclass
from enum import StrEnum
from typing import Annotated

from ops import CharmBase
from ops.framework import Object
from ops.model import Relation, RelationDataTypeError
from pydantic import BeforeValidator, Field, ValidationError
from pydantic.dataclasses import dataclass
from validators import domain

# The unique Charmhub library identifier, never change it
LIBID = "b034f5b8860e45b5bb01d49c12acbe83"

# Increment this major API version when introducing breaking changes
LIBAPI = 0

# Increment this PATCH version before using `charmcraft publish-lib` or reset
# to 0 if you are raising the major API version
LIBPATCH = 1

logger = logging.getLogger(__name__)
GATEWAY_ROUTE_TCP_RELATION_NAME = "gateway-route-tcp"
GATEWAY_ROUTE_UDP_RELATION_NAME = "gateway-route-udp"


class GatewayRouteL4InvalidRelationDataError(Exception):
    """Raised when relation data validation for gateway-route-tcp/udp fails."""


class L4Protocol(StrEnum):
    """L4 protocol served by a relation endpoint.

    Attrs:
        TCP: Served with a TCPRoute, the endpoint is gateway-route-tcp.
        UDP: Served with a UDPRoute, the endpoint is gateway-route-udp.
    """

    TCP = "tcp"
    UDP = "udp"


def valid_fqdn(value: str) -> str:
    """Validate if value is a valid FQDN (TLDs alone are not allowed).

    Args:
        value: The value to validate.

    Raises:
        ValueError: When value is not a valid domain.
    """
    if not bool(domain(value)):
        raise ValueError(f"Invalid domain: {value}")
    return value


# --- Data models ---


@dataclass
class GatewayRouteL4RequirerAppData:
    """Requirer application databag schema.

    Attributes:
        port: The port requested on the Gateway.
        backend_port: The port of the requirer's Service the traffic is forwarded to.
            Defaults to ``port``.
        hostname: For a TCP request, terminate TLS at the Gateway with the certificate of this
            hostname. Must not be set for UDP.
    """

    port: int = Field(ge=1, le=65535, description="The port requested on the Gateway.")
    backend_port: int | None = Field(
        default=None,
        ge=1,
        le=65535,
        description="The port of the requirer's Service. Defaults to port.",
    )
    hostname: Annotated[str, BeforeValidator(valid_fqdn)] | None = Field(
        default=None,
        description="Hostname whose certificate terminates TLS at the Gateway, TCP only.",
    )


@dataclass
class GatewayRouteL4ProviderAppData:
    """Provider application databag schema.

    Attributes:
        gateway_name: The name of the Gateway resource.
        gateway_model: The Juju model (K8s namespace) of the Gateway resource.
        gateway_address: The Gateway address clients connect to, when known.
        accepted: Whether the listener and the route were created for this relation.
        message: Why the request was rejected, set only when ``accepted`` is false.
    """

    gateway_name: str = Field(description="The name of the Gateway resource.")
    gateway_model: str = Field(description="The Juju model of the Gateway resource.")
    gateway_address: str | None = Field(
        default=None, description="The Gateway address clients connect to."
    )
    accepted: bool = Field(description="Whether the request was accepted.")
    message: str | None = Field(default=None, description="Why the request was rejected.")


@std_dataclass(frozen=True)
class GatewayRouteL4Request:
    """A validated request read by the provider.

    Attributes:
        relation_id: ID of the relation carrying the request.
        service: Name of the Service the traffic is forwarded to, the requirer application name.
        port: The port requested on the Gateway.
        backend_port: The port of the Service.
        hostname: Hostname whose certificate terminates TLS at the Gateway, TCP only.
    """

    relation_id: int
    service: str
    port: int
    backend_port: int
    hostname: str | None = None


# --- Provider ---


class GatewayRouteL4Provider(Object):
    """Provider side of the gateway-route-tcp and gateway-route-udp interfaces."""

    def __init__(self, charm: CharmBase, relation_name: str, protocol: L4Protocol) -> None:
        """Initialize the provider.

        Args:
            charm: The charm instance using this library.
            relation_name: The name of the relation endpoint.
            protocol: The protocol served by the endpoint.
        """
        super().__init__(charm, relation_name)
        self.charm = charm
        self.relation_name = relation_name
        self.protocol = protocol
        self._valid_relations: list[Relation] = []

    @property
    def relations(self) -> list[Relation]:
        """All active relations of this endpoint."""
        return [
            relation
            for relation in self.charm.model.relations.get(self.relation_name, [])
            if relation.active
        ]

    def get_requests(self) -> list[GatewayRouteL4Request]:
        """Read the requests of all relations, ordered by relation ID.

        Relations with missing or invalid data are skipped and logged. The valid relations are
        remembered for ``publish_provider_data``.

        Returns:
            The validated requests.
        """
        requests: list[GatewayRouteL4Request] = []
        self._valid_relations = []
        for relation in sorted(self.relations, key=lambda item: item.id):
            if relation.app is None:
                continue
            try:
                data = relation.load(GatewayRouteL4RequirerAppData, relation.app)
            except (ValidationError, RelationDataTypeError) as exc:
                logger.error("Skipping relation %s: invalid data (%s)", relation.id, exc)
                continue
            if self.protocol == L4Protocol.UDP and data.hostname:
                logger.error("Skipping relation %s: hostname is not valid for UDP", relation.id)
                continue
            requests.append(
                GatewayRouteL4Request(
                    relation_id=relation.id,
                    service=relation.app.name,
                    port=data.port,
                    backend_port=data.backend_port or data.port,
                    hostname=data.hostname,
                )
            )
            self._valid_relations.append(relation)
        return requests

    def publish_provider_data(
        self,
        gateway_name: str,
        gateway_model: str,
        gateway_address: str | None = None,
        rejected: dict[int, str] | None = None,
    ) -> None:
        """Publish the outcome of the requests to the relations with valid data.

        Args:
            gateway_name: The name of the Gateway resource.
            gateway_model: The Juju model (K8s namespace) of the Gateway resource.
            gateway_address: The Gateway address clients connect to.
            rejected: Reason of the rejection keyed by relation ID, for rejected requests.

        Raises:
            GatewayRouteL4InvalidRelationDataError: When publishing fails for any relation.
        """
        if not self.charm.unit.is_leader():
            return

        rejected = rejected or {}
        failed_relations: list[int] = []
        for relation in self._valid_relations:
            try:
                reason = rejected.get(relation.id)
                relation.save(
                    GatewayRouteL4ProviderAppData(
                        gateway_name=gateway_name,
                        gateway_model=gateway_model,
                        gateway_address=gateway_address,
                        accepted=reason is None,
                        message=reason,
                    ),
                    self.charm.app,
                )
            except (ValidationError, RelationDataTypeError):
                logger.error("Failed to publish provider data to relation %s", relation.id)
                failed_relations.append(relation.id)

        if failed_relations:
            raise GatewayRouteL4InvalidRelationDataError(
                f"Failed to publish provider data to relations: {failed_relations}"
            )


# --- Requirer ---


class GatewayRouteL4Requirer(Object):
    """Requirer side of the gateway-route-tcp and gateway-route-udp interfaces."""

    def __init__(self, charm: CharmBase, relation_name: str, protocol: L4Protocol) -> None:
        """Initialize the requirer.

        Args:
            charm: The charm instance using this library.
            relation_name: The name of the relation endpoint.
            protocol: The protocol served by the endpoint.
        """
        super().__init__(charm, relation_name)
        self.charm = charm
        self.relation_name = relation_name
        self.protocol = protocol

    @property
    def relation(self) -> Relation | None:
        """The relation instance of this endpoint."""
        return self.charm.model.get_relation(self.relation_name)

    def publish_requirer_data(
        self,
        port: int,
        backend_port: int | None = None,
        hostname: str | None = None,
    ) -> None:
        """Publish the request to the provider. Does nothing when the endpoint is not related.

        Args:
            port: The port requested on the Gateway.
            backend_port: The port of the charm's Service. Defaults to ``port``.
            hostname: For TCP, terminate TLS at the Gateway with the certificate of this hostname.

        Raises:
            GatewayRouteL4InvalidRelationDataError: When data validation fails.
        """
        relation = self.relation
        if not relation or not self.charm.unit.is_leader():
            return
        if self.protocol == L4Protocol.UDP and hostname:
            raise GatewayRouteL4InvalidRelationDataError("hostname is not valid for UDP")
        try:
            relation.save(
                GatewayRouteL4RequirerAppData(
                    port=port, backend_port=backend_port, hostname=hostname
                ),
                self.charm.app,
            )
        except (ValidationError, RelationDataTypeError) as exc:
            raise GatewayRouteL4InvalidRelationDataError(f"Invalid requirer data: {exc}") from exc

    def get_provider_data(self) -> GatewayRouteL4ProviderAppData | None:
        """Read the outcome published by the provider.

        Returns:
            The provider data, None when the provider has not answered or the data is invalid.
        """
        relation = self.relation
        if not relation or not relation.app:
            return None
        try:
            return relation.load(GatewayRouteL4ProviderAppData, relation.app)
        except (ValidationError, RelationDataTypeError):
            return None
