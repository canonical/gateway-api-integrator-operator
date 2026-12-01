# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""gateway-route interface library v1.

This library implements the gateway-route interface.

The requirer publishes hostname information. The provider publishes
gateway resource details (gateway name, model/namespace, HTTPS mode)
so the requirer can reference the correct Gateway resource.

With the v1 interface, the requirer is expected to create and manage
its own HTTP/TCP/UDP route resources referencing the provider's Gateway.

A requirer that needs a TCP, TLS (terminated at the gateway) or UDP service lists the
listeners it needs in `l4_listeners`. The provider creates a listener named
`{protocol}-{port}` for each accepted entry and reports the accepted names back in its
own `l4_listeners`. The requirer then creates a TCPRoute or UDPRoute using the listener
name as `sectionName`. An entry missing from the provider data was rejected, e.g. because
the port is already in use.

## Getting Started

Fetch the library:

```shell
charmcraft fetch-lib charms.gateway_api_integrator.v1.gateway_route
```

### Requirer usage

In the `charmcraft.yaml` of the charm, add the following:

```yaml
requires:
    gateway-route:
        interface: gateway-route
```

```python
from charms.gateway_api_integrator.v1.gateway_route import (
    GATEWAY_ROUTE_RELATION_NAME,
    GatewayRouteRequirer,
    GatewayRouteProviderAppData,
)

class IngressConfiguratorCharm(CharmBase):
    def __init__(self, *args):
        super().__init__(*args)
        self.gateway_route = GatewayRouteRequirer(self)
        self.framework.observe(
            self.on[GATEWAY_ROUTE_RELATION_NAME].relation_changed, self._on_gateway_route_changed
        )
        self.framework.observe(
            self.on[GATEWAY_ROUTE_RELATION_NAME].relation_broken, self._on_gateway_route_changed
        )

    def _on_gateway_route_changed(self, event):
        provider_data = self.gateway_route.get_provider_data()
        if provider_data:
            # Use provider_data.gateway_name, provider_data.gateway_model, provider_data.https_mode
            ...
```

### Provider usage

In the `charmcraft.yaml` of the charm, add the following:

```yaml
provides:
    gateway-route:
        interface: gateway-route
```

```python
from charms.gateway_api_integrator.v1.gateway_route import (
    GATEWAY_ROUTE_RELATION_NAME,
    GatewayRouteProvider,
    HttpsMode,
    GatewayRouteRequirerAppData,
)

class GatewayAPIIntegratorCharm(CharmBase):
    def __init__(self, *args):
        super().__init__(*args)
        self.gateway_route = GatewayRouteProvider(self)
        self.framework.observe(
            self.on[GATEWAY_ROUTE_RELATION_NAME].relation_changed, self._on_gateway_route_changed
        )
        self.framework.observe(
            self.on[GATEWAY_ROUTE_RELATION_NAME].relation_broken, self._on_gateway_route_changed
        )

    def _on_gateway_route_changed(self, event):
        requirer_data = self.gateway_route.get_requirer_data()
        # requirer_data is a dict[int, GatewayRouteRequirerAppData]
        # Use data.hostname, data.additional_hostnames
        # Publish provider data to all valid relations
        self.gateway_route.publish_provider_data(
            gateway_name=self.app.name,
            gateway_model=self.model.name,
            https_mode=HttpsMode.ENFORCED,
        )
```
"""

import logging
from enum import StrEnum
from typing import Annotated

from ops import CharmBase
from ops.framework import Object
from ops.model import (
    Relation,
    RelationDataTypeError,
)
from pydantic import BeforeValidator, Field, ValidationError
from pydantic.dataclasses import dataclass
from validators import domain

# The unique Charmhub library identifier, never change it
LIBID = "53fdf90019a7406695064ed1e3d2708f"

# Increment this major API version when introducing breaking changes
LIBAPI = 1

# Increment this PATCH version before using `charmcraft publish-lib` or reset
# to 0 if you are raising the major API version
LIBPATCH = 4

logger = logging.getLogger(__name__)
GATEWAY_ROUTE_RELATION_NAME = "gateway-route"


class GatewayRouteInvalidRelationDataError(Exception):
    """Raised when relation data validation for gateway-route fails."""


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


class HttpsMode(StrEnum):
    """HTTPS mode for the gateway.

    Attrs:
        DISABLED: TLS is not configured; only HTTP listener exists.
        ENABLED: TLS is configured; both HTTP and HTTPS listeners exist.
        ENFORCED: TLS is configured and enforce-https is true; HTTP redirects to HTTPS.
    """

    DISABLED = "disabled"
    ENABLED = "enabled"
    ENFORCED = "enforced"


class L4Protocol(StrEnum):
    """Protocol of a dedicated L4 Gateway listener.

    Attrs:
        TCP: Plain TCP listener, served with a TCPRoute.
        TLS_TERMINATE: TLS listener terminating TLS at the gateway, served with a TCPRoute.
        UDP: UDP listener, served with a UDPRoute.
    """

    TCP = "tcp"
    TLS_TERMINATE = "tls-terminate"
    UDP = "udp"


@dataclass
class GatewayRouteL4Listener:
    """A dedicated Gateway listener requested by a requirer for a TCP/TLS/UDP service.

    The provider creates a listener named ``{protocol}-{port}`` on the Gateway and
    reports it back in the provider data. The requirer then attaches its own TCPRoute
    or UDPRoute to that listener, using the name as ``sectionName``.

    Attributes:
        protocol: Listener protocol.
        port: Gateway listener port.
        hostname: Hostname of the certificate served by a ``tls-terminate`` listener.
            Required for ``tls-terminate``, ignored for the other protocols.
    """

    protocol: L4Protocol
    port: int = Field(ge=1, le=65535)
    hostname: Annotated[str, BeforeValidator(valid_fqdn)] | None = None

    def __post_init__(self) -> None:
        """Validate cross-field constraints.

        Raises:
            ValueError: When a tls-terminate listener has no hostname.
        """
        if self.protocol == L4Protocol.TLS_TERMINATE and not self.hostname:
            raise ValueError("hostname is required for tls-terminate listeners")

    @property
    def name(self) -> str:
        """Name of the Gateway listener, also used as the route ``sectionName``."""
        return f"{self.protocol.value}-{self.port}"


@dataclass
class GatewayRouteRequirerAppData:
    """Requirer application databag schema.

    The requirer provides hostname information so the provider can
    configure TLS certificates and DNS records, and optionally the dedicated
    L4 listeners it needs on the Gateway.

    Attributes:
        hostname: The hostname for the service.
        additional_hostnames: Additional hostnames for the service.
        l4_listeners: Dedicated TCP/TLS/UDP listeners requested on the Gateway.
    """

    hostname: Annotated[str, BeforeValidator(valid_fqdn)] | None = Field(
        description="The hostname for the service.", default=None
    )
    additional_hostnames: list[Annotated[str, BeforeValidator(valid_fqdn)]] = Field(
        description="Additional hostnames for the service.", default_factory=list
    )
    l4_listeners: list[GatewayRouteL4Listener] = Field(
        description="Dedicated TCP/TLS/UDP listeners requested on the Gateway.",
        default_factory=list,
    )


@dataclass
class GatewayRouteProviderAppData:
    """Provider application databag schema.

    The provider publishes gateway resource details so the requirer
    can construct HTTPRoute resources referencing the correct Gateway.

    Attributes:
        gateway_name: The name of the Gateway resource managed by the provider.
        gateway_model: The Juju model (K8s namespace) where the Gateway resource lives.
        https_mode: The HTTPS mode indicating how the provider handles TLS.
        gateway_address: The gateway LB address. Provided so requirers without a
            configured hostname can reference the gateway by IP.
        hsts_max_age: The max-age value for the Strict-Transport-Security header.
            Set only when HTTPS is enforced; None otherwise.
        l4_listeners: Names of the requested L4 listeners that exist on the Gateway.
            A requested listener missing here was rejected, e.g. because the port is
            already used by another route.
    """

    gateway_name: str = Field(description="The name of the Gateway resource.")
    gateway_model: str = Field(
        description="The Juju model (K8s namespace) where the Gateway resource lives."
    )
    https_mode: HttpsMode = Field(description="The HTTPS mode: disabled, enabled, or enforced.")
    gateway_address: str | None = Field(
        description="The gateway LB address, used when no hostname is configured.",
        default=None,
    )
    hsts_max_age: int | None = Field(
        description="The max-age for the Strict-Transport-Security header, set only when enforced.",
        default=None,
        ge=0,
    )
    l4_listeners: list[str] = Field(
        description="Names of the requested L4 listeners that exist on the Gateway.",
        default_factory=list,
    )


# --- Provider ---


class GatewayRouteProvider(Object):
    """Gateway-route interface provider implementation.

    The provider reads hostname data from requirers and publishes
    gateway resource information back.
    """

    def __init__(
        self,
        charm: CharmBase,
        relation_name: str = GATEWAY_ROUTE_RELATION_NAME,
    ) -> None:
        """Initialize the GatewayRouteProvider.

        Args:
            charm: The charm instance using this library.
            relation_name: The name of the relation endpoint.
        """
        super().__init__(charm, relation_name)
        self.charm = charm
        self.relation_name = relation_name
        self._valid_relations: list[Relation] = []

    @property
    def relations(self) -> list[Relation]:
        """All relations for this endpoint."""
        return self.charm.model.relations.get(self.relation_name, [])

    def get_requirer_data(self) -> dict[int, GatewayRouteRequirerAppData]:
        """Fetch requirer data from all relations.

        Also stores the valid relations for use by publish_provider_data.

        Returns:
            Dictionary mapping relation ID to validated requirer data.
        """
        results: dict[int, GatewayRouteRequirerAppData] = {}
        self._valid_relations = []
        for relation in self.relations:
            try:
                data = relation.load(GatewayRouteRequirerAppData, relation.app)
            except ValidationError as exc:
                logger.error("Skipping relation %s: invalid data (%s)", relation.id, exc)
                continue
            results[relation.id] = data
            self._valid_relations.append(relation)
        return results

    def publish_provider_data(
        self,
        gateway_name: str,
        gateway_model: str,
        https_mode: HttpsMode,
        gateway_address: str | None = None,
        hsts_max_age: int | None = None,
        l4_listeners: dict[int, list[str]] | None = None,
    ) -> None:
        """Publish gateway information to requirers with valid data.

        Only publishes to relations previously validated by get_requirer_data.

        Args:
            gateway_name: The name of the Gateway resource.
            gateway_model: The Juju model (K8s namespace) of the Gateway resource.
            https_mode: The HTTPS mode for the gateway.
            gateway_address: The gateway LB address, used when no hostname is configured.
            hsts_max_age: The max-age for the Strict-Transport-Security header. Should
                only be set when HTTPS is enforced; None otherwise.
            l4_listeners: Names of the accepted L4 listeners, keyed by relation ID.

        Raises:
            GatewayRouteInvalidRelationDataError: When publishing fails for any relation.
        """
        if not self.charm.unit.is_leader():
            return

        failed_relations: list[int] = []
        for relation in self._valid_relations:
            try:
                app_data = GatewayRouteProviderAppData(
                    gateway_name=gateway_name,
                    gateway_model=gateway_model,
                    https_mode=https_mode,
                    gateway_address=gateway_address,
                    hsts_max_age=hsts_max_age,
                    l4_listeners=(l4_listeners or {}).get(relation.id, []),
                )
                relation.save(app_data, self.charm.app)
            except (ValidationError, RelationDataTypeError):
                logger.error("Failed to publish provider data to relation %s", relation.id)
                failed_relations.append(relation.id)

        if failed_relations:
            raise GatewayRouteInvalidRelationDataError(
                f"Failed to publish provider data to relations: {failed_relations}"
            )


# --- Requirer ---


class GatewayRouteRequirer(Object):
    """Gateway-route interface requirer implementation.

    The requirer provides hostname information and reads back
    gateway resource details from the provider.
    """

    def __init__(
        self,
        charm: CharmBase,
        relation_name: str = GATEWAY_ROUTE_RELATION_NAME,
    ) -> None:
        """Initialize the GatewayRouteRequirer.

        Args:
            charm: The charm instance using this library.
            relation_name: The name of the relation endpoint.
        """
        super().__init__(charm, relation_name)
        self.charm = charm
        self.relation_name = relation_name

    @property
    def relation(self) -> Relation | None:
        """The relation instance for this endpoint."""
        return self.charm.model.get_relation(self.relation_name)

    def publish_requirer_data(
        self,
        hostname: str | None,
        additional_hostnames: list[str] | None = None,
        l4_listeners: list[GatewayRouteL4Listener] | None = None,
    ) -> None:
        """Publish hostname data to the provider.

        Args:
            hostname: The hostname for the service, None for a requirer that only needs
                L4 listeners.
            additional_hostnames: Additional hostnames for the service.
            l4_listeners: Dedicated TCP/TLS/UDP listeners to request on the Gateway.

        Raises:
            GatewayRouteInvalidRelationDataError: When data validation fails.
        """
        if not (relation := self.relation) or (not self.charm.unit.is_leader()):
            return

        try:
            app_data = GatewayRouteRequirerAppData(
                hostname=hostname,
                additional_hostnames=additional_hostnames or [],
                l4_listeners=l4_listeners or [],
            )
            relation.save(app_data, self.charm.app)
        except (ValidationError, RelationDataTypeError) as exc:
            raise GatewayRouteInvalidRelationDataError(
                "Failed to publish requirer relation data."
            ) from exc

    def get_provider_data(self) -> GatewayRouteProviderAppData | None:
        """Fetch provider application data from the relation.

        Returns:
            Validated provider data or None if not yet available.

        Raises:
            GatewayRouteInvalidRelationDataError: When data validation fails.
        """
        if not (relation := self.relation) or not relation.app:
            return None

        try:
            return relation.load(GatewayRouteProviderAppData, relation.app)
        except ValidationError as exc:
            raise GatewayRouteInvalidRelationDataError(
                "gateway-route provider data validation failed."
            ) from exc
