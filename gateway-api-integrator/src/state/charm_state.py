# Copyright 2025 Canonical Ltd.
# See LICENSE file for licensing details.

"""gateway-api-integrator charm state."""

import itertools
import logging
import typing
from enum import StrEnum

import ops
from charms.gateway_api_integrator.v0.gateway_route_l4 import (
    GatewayRouteL4Provider,
    GatewayRouteL4Request,
    L4Protocol,
)
from charms.gateway_api_integrator.v1.gateway_route import (
    GatewayRouteProvider,
    valid_fqdn,
)
from charms.traefik_k8s.v2.ingress import IngressPerAppProvider
from pydantic import BeforeValidator, Field, ValidationError, ValidationInfo, field_validator
from pydantic.dataclasses import dataclass

from resource_manager.permission import map_k8s_auth_exception

from .exception import CharmStateValidationBaseError
from .extra_routes import ExtraRoute, parse_external_ips, parse_extra_routes
from .l4_relations import select_relation_routes

TLS_CERTIFICATES_INTEGRATION = "certificates"

logger = logging.getLogger()

CSR_SUBJECT_ATTRIBUTE_ALIASES = {
    "C": "country_name",
    "CN": "common_name",
    "emailAddress": "email_address",
    "L": "locality_name",
    "O": "organization",
    "OU": "organizational_unit",
    "ST": "state_or_province_name",
}


class InvalidCharmConfigError(CharmStateValidationBaseError):
    """Exception raised when a charm configuration is found to be invalid."""


class GatewayClassUnavailableError(CharmStateValidationBaseError):
    """Exception raised when a charm configuration is found to be invalid."""


class IngressGatewayRouteConflictError(CharmStateValidationBaseError):
    """Exception raised when both ingress and gateway-route integrations are established."""


class HostnameMissingError(CharmStateValidationBaseError):
    """Exception raised when a related mode requires hostname but none is configured."""


class ProxyMode(StrEnum):
    """StrEnum of possible modes of the gateway-api-integrator charm.

    Attrs:
        GATEWAY_ROUTE: When gateway-route is related.
        INGRESS: when ingress is related.
        INACTIVE: when gateway-api-integrator is not loadbalancing traffic.
    """

    GATEWAY_ROUTE = "gateway-route"
    INGRESS = "ingress"
    INACTIVE = "inactive"


INGRESS_RELATION = "gateway"
GATEWAY_ROUTE_RELATION = "gateway-route"


@dataclass(frozen=True)
class CharmState:
    """Base charm state shared by all proxy modes.

    Attributes:
        gateway_class_name: The configured gateway class.
        enforce_https: Whether to enforce HTTPS by redirecting HTTP to HTTPS.
        hsts_max_age: The max-age value for the Strict-Transport-Security header,
            injected on HTTPS routes only when HTTPS is enforced.
        proxy_mode: Current proxy mode selected from active relations.
        requires_ip_certificate: Whether an IP SAN certificate is required. This
            is true only when certificates are integrated, proxy mode is
            gateway-route, and at least one relation provides no hostname.
        extra_routes: Routes statically configured with the extra-routes option.
        external_ips: Addresses requested for the Gateway with the external-ips option.
        l4_rejections: Reason of the rejection of gateway-route-tcp and gateway-route-udp requests,
            keyed by relation ID.
        hostnames: Set of hostnames managed in the active mode, including the hostnames
            of extra routes and L4 relation requests. In ingress mode, at most one hostname is
            allowed besides those of extra routes.
        csr_subject_attributes: Parsed optional CSR subject attributes from config.
    """

    gateway_class_name: str = Field(min_length=1)
    enforce_https: bool = Field()
    proxy_mode: ProxyMode = Field()
    requires_ip_certificate: bool = Field()
    hsts_max_age: int = Field(ge=0)
    extra_routes: tuple[ExtraRoute, ...] = Field(default_factory=tuple)
    external_ips: tuple[str, ...] = Field(default_factory=tuple)
    l4_rejections: dict[int, str] = Field(default_factory=dict)
    hostnames: set[
        typing.Annotated[
            str,
            BeforeValidator(valid_fqdn),
        ]
    ] = Field(default_factory=set)
    csr_subject_attributes: dict[str, str] = Field(default_factory=dict)

    @field_validator("hostnames", mode="after")
    @classmethod
    def validate_ingress_hostnames_count(
        cls, hostnames: set[str], info: ValidationInfo
    ) -> set[str]:
        """Ingress mode supports at most one hostname besides those of extra routes."""
        extra_hostnames = {
            hostname for route in info.data.get("extra_routes", ()) for hostname in route.hostnames
        }
        if (
            info.data.get("proxy_mode") == ProxyMode.INGRESS
            and len(hostnames - extra_hostnames) > 1
        ):
            raise ValueError("The charm supports at most one hostname when related via ingress.")
        return hostnames

    @classmethod
    @map_k8s_auth_exception
    def from_charm_and_providers(
        cls,
        charm: ops.CharmBase,
        available_gateway_classes: list[str],
        ingress_provider: IngressPerAppProvider,
        gateway_route_provider: GatewayRouteProvider,
        l4_providers: typing.Sequence[GatewayRouteL4Provider] = (),
    ) -> "CharmState":
        """Create a CharmState class from a charm instance.

        Args:
            charm: The gateway-api-integrator charm.
            available_gateway_classes: List of available gateway classes in the cluster.
            ingress_provider: The ingress per app provider instance.
            gateway_route_provider: The gateway route provider instance.
            l4_providers: The gateway-route-tcp and gateway-route-udp provider instances.

        Raises:
            InvalidCharmConfigError: When the charm's config is invalid.
            GatewayClassUnavailableError: When the cluster has no available gateway classes.
            IngressGatewayRouteConflictError: When both ingress and gateway-route is present.

        Returns:
            CharmState: Instance of the charm state component.
        """
        gateway_class_name = typing.cast(str, charm.config.get("gateway-class"))
        if gateway_class_name not in available_gateway_classes:
            available_gateway_classes_str = ",".join(available_gateway_classes)
            logger.error(
                ("Configured gateway class %s not present on the cluster. Available ones are: %r"),
                gateway_class_name,
                available_gateway_classes_str,
            )
            raise InvalidCharmConfigError(
                f"Gateway class must be one of: [{available_gateway_classes_str}]"
            )

        proxy_mode = cls._validate_state(
            ingress_provider.relations, gateway_route_provider.relations
        )

        config_external_hostname = cls.get_ingress_hostname(charm)

        # external-hostname is an ingress-mode-only config option. In gateway-route
        # mode hostnames come from the relation data, so setting it is a misconfiguration.
        if proxy_mode == ProxyMode.GATEWAY_ROUTE and config_external_hostname:
            raise InvalidCharmConfigError(
                "external-hostname must only be set when related via ingress, "
                "not when integrating via gateway-route."
            )

        enforce_https = typing.cast(bool, charm.config.get("enforce-https", True))
        has_tls_relation = charm.model.get_relation(TLS_CERTIFICATES_INTEGRATION) is not None
        has_tls = has_tls_relation or bool(str(charm.config.get("tls-secret-name") or "").strip())
        if enforce_https and not has_tls:
            raise InvalidCharmConfigError(
                "Certificates relation is required when enforce-https is enabled."
            )

        if proxy_mode == ProxyMode.INGRESS and has_tls and not config_external_hostname:
            raise HostnameMissingError(
                "external-hostname must be set when related to ingress and certificates"
            )

        csr_subject_attributes = parse_csr_subject_attributes(
            typing.cast(str | None, charm.config.get("csr-subject-attributes", None))
        )
        if csr_subject_attributes is None:
            raise InvalidCharmConfigError('invalid "csr-subject-attributes" value; see logs.')

        requires_ip_certificate = cls._requires_ip_certificate(
            proxy_mode == ProxyMode.GATEWAY_ROUTE, has_tls_relation, gateway_route_provider
        )

        if proxy_mode == ProxyMode.INGRESS:
            hostnames = {config_external_hostname} if config_external_hostname else set()
        elif proxy_mode == ProxyMode.GATEWAY_ROUTE:
            hostnames = cls.get_gateway_route_hostnames(gateway_route_provider)
        else:
            hostnames = set()

        extra_routes = parse_extra_routes(
            typing.cast(str | None, charm.config.get("extra-routes"))
        )
        external_ips = parse_external_ips(
            typing.cast(str | None, charm.config.get("external-ips"))
        )
        l4_requests: dict[L4Protocol, list[GatewayRouteL4Request]] = {
            provider.protocol: provider.get_requests() for provider in l4_providers
        }
        relation_routes = select_relation_routes(l4_requests, extra_routes)
        extra_routes = extra_routes + relation_routes.routes
        hostnames |= {hostname for route in extra_routes for hostname in route.hostnames}

        try:
            return CharmState(
                gateway_class_name=gateway_class_name,
                enforce_https=enforce_https,
                hsts_max_age=typing.cast(int, charm.config.get("hsts-max-age")),
                proxy_mode=proxy_mode,
                requires_ip_certificate=requires_ip_certificate,
                extra_routes=extra_routes,
                external_ips=external_ips,
                l4_rejections=relation_routes.rejections,
                hostnames=hostnames,
                csr_subject_attributes=csr_subject_attributes,
            )
        except ValidationError as exc:
            error_field_str = ",".join(f"{field}" for field in get_invalid_config_fields(exc))
            raise InvalidCharmConfigError(f"invalid configuration: {error_field_str}") from exc

    @staticmethod
    def get_ingress_hostname(charm: ops.CharmBase) -> str | None:
        """Return the ingress hostname from config if present."""
        config_hostname = typing.cast(str | None, charm.config.get("external-hostname"))
        if config_hostname:
            return typing.cast(str, valid_fqdn(config_hostname))

        return None

    @staticmethod
    def get_gateway_route_hostnames(gateway_route_provider: GatewayRouteProvider) -> set[str]:
        """Return hostname set used for gateway-route mode certificate requests."""
        hostnames: set[str] = set()
        requirer_data = gateway_route_provider.get_requirer_data()
        for data in requirer_data.values():
            if data.hostname:
                hostnames.add(data.hostname)
            hostnames.update(data.additional_hostnames)
        return hostnames

    @staticmethod
    def _requires_ip_certificate(
        gateway_route_active: bool,
        has_tls: bool,
        gateway_route_provider: GatewayRouteProvider,
    ) -> bool:
        """Whether any gateway-route relation provides no hostname / additional hostnames."""
        if not has_tls or not gateway_route_active:
            return False
        requirer_data = gateway_route_provider.get_requirer_data()
        return any(
            not data.hostname and not data.additional_hostnames for data in requirer_data.values()
        )

    @staticmethod
    def _validate_state(
        ingress_relations: list[ops.Relation],
        gateway_route_relations: list[ops.Relation],
    ) -> ProxyMode:
        """Validate the charm config state.

        Raises:
            InvalidCharmConfigError: When the charm config is invalid.
        """
        is_ingress_related = bool(ingress_relations)
        is_gateway_route_related = bool(gateway_route_relations)
        if is_ingress_related and is_gateway_route_related:
            raise IngressGatewayRouteConflictError(
                "Both Ingress and Gateway Route integrations are established. Only one is allowed."
            )
        if is_ingress_related:
            return ProxyMode.INGRESS
        if is_gateway_route_related:
            return ProxyMode.GATEWAY_ROUTE
        return ProxyMode.INACTIVE


def get_invalid_config_fields(exc: ValidationError) -> typing.Set[int | str]:
    """Return a list on invalid config from pydantic validation error.

    Args:
        exc: The validation error exception.

    Returns:
        str: list of fields that failed validation.
    """
    error_fields = set(itertools.chain.from_iterable(error["loc"] for error in exc.errors()))
    return error_fields


def parse_csr_subject_attributes(attributes: str | None) -> dict[str, str] | None:
    """Parse csr-subject-attributes config.

    The config accepts comma-separated X.500-style key-value pairs.

    Returns:
        dict[str, str] | None: Parsed CSR subject attributes if valid, otherwise None.
    """
    if not attributes:
        return {}

    normalized_attributes = attributes.strip().rstrip(",")
    if not normalized_attributes:
        return {}

    parsed_attributes: dict[str, str] = {}
    supported_keys = ", ".join(sorted(CSR_SUBJECT_ATTRIBUTE_ALIASES))
    error = False

    for pair in normalized_attributes.split(","):
        if not pair.strip():
            logger.error("Invalid format for 'csr-subject-attributes'. Empty attribute found.")
            error = True
            continue

        key_value = pair.split("=", maxsplit=1)
        if len(key_value) != 2:
            logger.error(
                "Invalid format for 'csr-subject-attributes'. "
                "Expected format: key1=value1,key2=value2."
            )
            error = True
            continue

        key = key_value[0].strip()
        value = key_value[1].strip()
        if not key or not value:
            logger.error(
                "Invalid format for 'csr-subject-attributes'. "
                "Each attribute must have a non-empty key and value."
            )
            error = True
            continue

        mapped_key = CSR_SUBJECT_ATTRIBUTE_ALIASES.get(key)
        if not mapped_key:
            logger.error(
                "Unsupported CSR subject attribute key '%s'. Supported keys are: %s.",
                key,
                supported_keys,
            )
            error = True
            continue

        if mapped_key in parsed_attributes:
            logger.error(
                "Duplicate CSR subject attribute '%s' is not allowed in 'csr-subject-attributes'.",
                key,
            )
            error = True
            continue

        parsed_attributes[mapped_key] = value

    return None if error else parsed_attributes
