# Copyright 2025 Canonical Ltd.
# See LICENSE file for licensing details.
"""Gateway resource manager."""

import dataclasses
import ipaddress
import logging
import time
import typing

from charms.gateway_api_integrator.v1.gateway_route import L4Protocol
from lightkube import Client
from lightkube.core.client import LabelSelector
from lightkube.generic_resource import GenericNamespacedResource, create_namespaced_resource
from lightkube.models.meta_v1 import ObjectMeta
from lightkube.types import PatchType

from state.base import ResourceDefinition
from state.charm_state import CharmState
from state.exception import InvalidGatewayAddressError
from state.extra_routes import ExtraRoute
from state.gateway import GatewayResourceInformation
from state.l4_listeners import RelationL4Listener
from state.tls import TLSInformation

from .permission import map_k8s_auth_exception
from .resource_manager import ResourceManager

logger = logging.getLogger(__name__)

CUSTOM_RESOURCE_GROUP_NAME = "gateway.networking.k8s.io"
GATEWAY_RESOURCE_NAME = "Gateway"
GATEWAY_PLURAL = "gateways"


def https_listener_name(gateway_name: str, hostname: str) -> str:
    """Build the per-hostname HTTPS listener name / sectionName.

    The name follows the convention ``{gateway_name}-https-{sanitized_hostname}``
    where dots in the hostname are replaced with hyphens.

    Args:
        gateway_name: The name of the Gateway K8s resource.
        hostname: The hostname for this listener.

    Returns:
        The listener name.
    """
    return f"{gateway_name}-https-{hostname.replace('.', '-')}"


def http_listener_name(gateway_name: str, hostname: str) -> str:
    """Build the per-hostname HTTP listener name / sectionName.

    The name follows the convention ``{gateway_name}-http-{sanitized_hostname}``
    where dots in the hostname are replaced with hyphens.

    Args:
        gateway_name: The name of the Gateway K8s resource.
        hostname: The hostname for this listener.

    Returns:
        The listener name.
    """
    return f"{gateway_name}-http-{hostname.replace('.', '-')}"


@dataclasses.dataclass
class GatewayResourceDefinition(ResourceDefinition):
    """A part of charm state with information required to manage gateway resource.

    It consists of 3 components:
        - GatewayResourceInformation
        - CharmState
        - TLSInformation

    Attributes:
        gateway_name: The gateway resource's name.
        gateway_class_name: The configured gateway class.
        hostnames: Set of hostnames managed in the active mode.
        tls_hostname_secrets: List of (hostname, secret_name) pairs for HTTPS listeners.
        extra_routes: Routes configured with the extra-routes option.
        external_ips: Addresses requested for the Gateway.
        relation_l4_listeners: Dedicated L4 listeners requested over gateway-route relations.
    """

    gateway_name: str
    gateway_class_name: str
    hostnames: set[str]
    tls_hostname_secrets: list[tuple[str, str]]
    extra_routes: tuple[ExtraRoute, ...]
    external_ips: tuple[str, ...]
    relation_l4_listeners: tuple[RelationL4Listener, ...]

    def __init__(
        self,
        gateway_resource_information: GatewayResourceInformation,
        charm_state: CharmState,
        tls_information: TLSInformation | None,
    ):
        """Create the state object with state components.

        Args:
            gateway_resource_information: GatewayResourceInformation state component.
            charm_state: CharmState state component.
            tls_information: TLSInformation state component.
        """
        super().__init__(gateway_resource_information, charm_state)
        tls_hostname_secrets = (
            [
                (hostname, tls_information.secret_name(hostname))
                for hostname in tls_information.hostnames
            ]
            if tls_information
            else []
        )
        self.tls_hostname_secrets = tls_hostname_secrets

    @property
    def gateway_resource_http_listener_specs(self) -> list[dict[str, typing.Any]]:
        """Return the HTTP listener configurations for the gateway resource.

        One HTTP listener is created per managed hostname so that each HTTP listener is
        symmetric with its HTTPS counterpart. Cilium fails to translate the insecure route
        configuration when a hostname-less HTTP listener coexists with hostname-bearing HTTPS
        listeners, which drops plain HTTP traffic. When no hostnames are managed (for example,
        IP-certificate mode) a single hostname-less HTTP listener is returned.

        IP-based listeners omit the ``hostname`` field because Gateway API does not allow IP
        addresses in the listener ``hostname`` field.
        """
        if not self.hostnames:
            return [
                {
                    "protocol": "HTTP",
                    "port": 80,
                    "name": f"{self.gateway_name}-http",
                    "allowedRoutes": {"namespaces": {"from": "All"}},
                }
            ]
        listeners = []
        for hostname in sorted(self.hostnames):
            listener: dict = {
                "protocol": "HTTP",
                "port": 80,
                "name": http_listener_name(self.gateway_name, hostname),
                "allowedRoutes": {"namespaces": {"from": "All"}},
            }
            try:
                ipaddress.ip_address(hostname)
            except ValueError:
                # hostname is a DNS name
                listener["hostname"] = hostname
            listeners.append(listener)
        return listeners

    @property
    def gateway_resource_l4_listener_specs(self) -> list[dict[str, typing.Any]]:
        """Return the dedicated listeners of the L4 extra routes and relation requests.

        A tls-terminate listener is skipped until a certificate secret is available for its
        hostname.
        """
        secrets = dict(self.tls_hostname_secrets)
        requests: list[tuple[str, L4Protocol, int, str | None]] = [
            (
                route.listener_name,
                L4Protocol(route.protocol.value),
                typing.cast(int, route.port),
                route.hostnames[0] if route.hostnames else None,
            )
            for route in self.extra_routes
            if route.is_l4
        ]
        requests.extend(
            (listener.name, listener.protocol, listener.port, listener.hostname)
            for listener in self.relation_l4_listeners
        )

        listeners: list[dict[str, typing.Any]] = []
        for name, protocol, port, hostname in requests:
            listener: dict[str, typing.Any] = {
                "name": name,
                "port": port,
                "allowedRoutes": {"namespaces": {"from": "All"}},
            }
            if protocol == L4Protocol.TCP:
                listener["protocol"] = "TCP"
            elif protocol == L4Protocol.UDP:
                listener["protocol"] = "UDP"
            else:
                secret_name = secrets.get(hostname) if hostname else None
                if secret_name is None:
                    continue
                listener["protocol"] = "TLS"
                listener["tls"] = {
                    "mode": "Terminate",
                    "certificateRefs": [{"kind": "Secret", "name": secret_name}],
                }
            listeners.append(listener)
        return listeners

    @property
    def gateway_resource_spec(self) -> dict:
        """Return the gateway resource spec with HTTP and per-hostname HTTPS listeners.

        IP-based listeners (used when ``requires_ip_certificate=True``) omit the field because Gateway
        API does not allow IP addresses in the listener ``hostname`` field.
        """
        listeners = self.gateway_resource_http_listener_specs
        for hostname, secret_name in self.tls_hostname_secrets:
            listener: dict = {
                "protocol": "HTTPS",
                "port": 443,
                "name": https_listener_name(self.gateway_name, hostname),
                "allowedRoutes": {"namespaces": {"from": "All"}},
                "tls": {"certificateRefs": [{"kind": "Secret", "name": secret_name}]},
            }
            try:
                ipaddress.ip_address(hostname)
            except ValueError:
                # hostname is a DNS name
                listener["hostname"] = hostname
            listeners.append(listener)
        listeners.extend(self.gateway_resource_l4_listener_specs)
        spec: dict[str, typing.Any] = {
            "gatewayClassName": self.gateway_class_name,
            "listeners": listeners,
        }
        if self.external_ips:
            spec["addresses"] = [{"type": "IPAddress", "value": ip} for ip in self.external_ips]
        return spec


class GatewayResourceManager(ResourceManager[GenericNamespacedResource]):
    """Kubernetes Ingress resource controller."""

    def __init__(self, labels: LabelSelector, client: Client) -> None:
        """Initialize the GatewayResourceManager.

        Args:
            labels: Label to be added to created resources.
            client: Initialized lightkube client.
        """
        self._client = client
        self._labels = labels
        self._gateway_generic_resource = create_namespaced_resource(
            CUSTOM_RESOURCE_GROUP_NAME, "v1", GATEWAY_RESOURCE_NAME, GATEWAY_PLURAL
        )

    @property
    def _label_selector(self) -> str:
        """Return the label selector for resources managed by this controller.

        Return:
            The label selector.
        """
        return ",".join(f"{k}={v}" for k, v in self._labels.items())

    @map_k8s_auth_exception
    def _gen_resource(self, resource_definition: ResourceDefinition) -> GenericNamespacedResource:
        """Generate a Gateway resource from a gateway resource definition.

        Args:
            resource_definition: The data necessary to create the gateway resource.

        Returns:
            A dictionary representing the gateway custom resource.
        """
        gateway_resource_definition = typing.cast(GatewayResourceDefinition, resource_definition)
        gateway = self._gateway_generic_resource(
            apiVersion="gateway.networking.k8s.io/v1",
            kind="Gateway",
            metadata=ObjectMeta(
                name=gateway_resource_definition.gateway_name, labels=self._labels
            ),
            spec=gateway_resource_definition.gateway_resource_spec,
        )
        return gateway

    @map_k8s_auth_exception
    def _create_resource(self, resource: GenericNamespacedResource) -> None:
        """Create a new gateway resource in the current namespace.

        Args:
            resource: The gateway resource object to create.
        """
        self._client.create(resource)

    @map_k8s_auth_exception
    def _patch_resource(self, name: str, resource: GenericNamespacedResource) -> None:
        """Replace an existing gateway resource in the current namespace.

        Args:
            name: The name of the resource to patch.
            resource: The modified gateway resource object.
        """
        # Patch the resource with merge to correctly handle tls-certificates relation removal.
        # force=True is required here so that the charm keeps control of the resource
        self._client.patch(  # type: ignore[type-var]
            # mypy can't detect that this is ok for patching custom resources
            self._gateway_generic_resource,
            name,
            resource,
            patch_type=PatchType.MERGE,
            force=True,
        )

    @map_k8s_auth_exception
    def _list_resource(self) -> typing.List[GenericNamespacedResource]:
        """List gateway resources in the current namespace based on a label selector.

        Returns:
            A list of matched gateway resources.
        """
        return list(self._client.list(res=self._gateway_generic_resource, labels=self._labels))

    @map_k8s_auth_exception
    def _delete_resource(self, name: str) -> None:
        """Delete a gateway resource from the current namespace.

        Args:
            name: The name of the V1Ingress resource to delete.
        """
        self._client.delete(
            res=self._gateway_generic_resource,
            name=name,
        )

    def gateway_address(self, name: str) -> typing.Optional[str]:
        """Return the LB address of the gateway resource.

        Poll the address for 60 seconds.

        Args:
            name: name of the gateway resource.

        Returns:
            Optional[str]: The first address assigned to the gateway object, or none.
        """
        deadline = time.time() + 60
        delay = 5
        gateway_address = None
        while time.time() < deadline:
            try:
                gateway = self._client.get(
                    self._gateway_generic_resource,
                    name=name,
                )
                gateway_addresses = [
                    addr["value"]  # type: ignore
                    for addr in gateway.status["addresses"]  # type: ignore
                ]

                ipv4_addresses = []
                for address in gateway_addresses:
                    try:
                        parsed_address = ipaddress.ip_address(address)
                    except ValueError as exc:
                        raise InvalidGatewayAddressError(
                            f"Unsupported gateway address: {address!r}. "
                            "Only IPv4 addresses are supported for now."
                        ) from exc

                    if parsed_address.version != 4:
                        raise InvalidGatewayAddressError(
                            f"Unsupported gateway address: {address!r}. "
                            "Only IPv4 addresses are supported for now."
                        )

                    ipv4_addresses.append(address)

                if len(ipv4_addresses) > 1:
                    raise InvalidGatewayAddressError(
                        f"Multiple IPv4 addresses found for gateway {name}: {ipv4_addresses}"
                    )

                if ipv4_addresses:
                    gateway_address = ipv4_addresses[0]
            except (AttributeError, TypeError, KeyError):
                logger.exception("Error retrieving the gateway address.")
            if gateway_address:
                break
            logger.info("Gateway address not ready, waiting for %s seconds before retrying", delay)
            time.sleep(delay)
        return gateway_address

    def current_gateway_resource(self) -> typing.Optional[GenericNamespacedResource]:
        """Return the current gateway resource.

        Returns:
            typing.Optional[GenericNamespacedResource]: The gateway resource
            or None if the resource does not exists or number of gateway resources != 1.
        """
        gateway_resources = self._list_resource()
        logger.info("%r", gateway_resources)
        if not gateway_resources or len(gateway_resources) != 1:
            return None
        return gateway_resources[0]
