# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Unit tests for gateway-route v1 interface library."""

import json
from typing import ClassVar

import pytest
from charms.gateway_api_integrator.v1.gateway_route import (
    GATEWAY_ROUTE_RELATION_NAME,
    GatewayRouteInvalidRelationDataError,
    GatewayRouteL4Listener,
    GatewayRouteProvider,
    GatewayRouteRequirer,
    HttpsMode,
    L4Protocol,
    valid_fqdn,
)
from ops import testing
from ops.charm import CharmBase

# --- Minimal test charms ---


class ProviderCharm(CharmBase):
    """Minimal charm for testing the provider side."""

    META: ClassVar[dict] = {
        "name": "provider-charm",
        "provides": {GATEWAY_ROUTE_RELATION_NAME: {"interface": "gateway-route"}},
    }

    def __init__(self, *args):
        super().__init__(*args)
        self.gateway_route = GatewayRouteProvider(self)


class RequirerCharm(CharmBase):
    """Minimal charm for testing the requirer side."""

    META: ClassVar[dict] = {
        "name": "requirer-charm",
        "requires": {GATEWAY_ROUTE_RELATION_NAME: {"interface": "gateway-route"}},
    }

    def __init__(self, *args):
        super().__init__(*args)
        self.gateway_route = GatewayRouteRequirer(self)


# --- valid_fqdn tests ---


class TestValidFqdn:
    """Tests for the valid_fqdn validator."""

    def test_valid_domain(self):
        """Test valid FQDN passes validation."""
        assert valid_fqdn("example.com") == "example.com"

    def test_valid_subdomain(self):
        """Test valid subdomain passes validation."""
        assert valid_fqdn("sub.example.com") == "sub.example.com"

    def test_invalid_domain_raises(self):
        """Test invalid domain raises ValueError."""
        with pytest.raises(ValueError, match="Invalid domain"):
            valid_fqdn("not a domain!")

    def test_tld_only_raises(self):
        """Test TLD-only value raises ValueError."""
        with pytest.raises(ValueError, match="Invalid domain"):
            valid_fqdn("com")


# --- Provider tests ---


class TestGatewayRouteProvider:
    """Tests for GatewayRouteProvider."""

    @pytest.fixture()
    def ctx(self):
        """Testing context for the provider charm."""
        return testing.Context(ProviderCharm, meta=ProviderCharm.META)

    def test_get_requirer_data_valid(self, ctx):
        """Test get_requirer_data returns validated data from a relation."""
        relation = testing.Relation(
            endpoint=GATEWAY_ROUTE_RELATION_NAME,
            interface="gateway-route",
            remote_app_data={
                "hostname": json.dumps("app.example.com"),
                "additional_hostnames": json.dumps(["alt.example.com"]),
            },
        )
        state = testing.State(leader=True, relations=[relation])

        with ctx(ctx.on.relation_changed(relation), state) as mgr:
            results = mgr.charm.gateway_route.get_requirer_data()
            assert len(results) == 1
            data = next(iter(results.values()))
            assert data.hostname == "app.example.com"
            assert data.additional_hostnames == ["alt.example.com"]

    def test_get_requirer_data_empty_is_valid_no_hostname(self, ctx):
        """Test get_requirer_data accepts a relation with no hostname as valid."""
        relation = testing.Relation(
            endpoint=GATEWAY_ROUTE_RELATION_NAME,
            interface="gateway-route",
            remote_app_data={},
        )
        state = testing.State(leader=True, relations=[relation])

        with ctx(ctx.on.relation_changed(relation), state) as mgr:
            results = mgr.charm.gateway_route.get_requirer_data()
            assert len(results) == 1
            data = next(iter(results.values()))
            assert data.hostname is None
            assert data.additional_hostnames == []
            assert len(mgr.charm.gateway_route._valid_relations) == 1

    def test_get_requirer_data_multiple_relations(self, ctx):
        """Test get_requirer_data returns data from all valid relations."""
        rel_1 = testing.Relation(
            endpoint=GATEWAY_ROUTE_RELATION_NAME,
            interface="gateway-route",
            remote_app_data={
                "hostname": json.dumps("one.example.com"),
                "additional_hostnames": json.dumps([]),
            },
        )
        rel_2 = testing.Relation(
            endpoint=GATEWAY_ROUTE_RELATION_NAME,
            interface="gateway-route",
            remote_app_data={
                "hostname": json.dumps("two.example.com"),
                "additional_hostnames": json.dumps([]),
            },
        )
        state = testing.State(leader=True, relations=[rel_1, rel_2])

        with ctx(ctx.on.relation_changed(rel_1), state) as mgr:
            results = mgr.charm.gateway_route.get_requirer_data()
            assert isinstance(results, dict)
            assert len(results) == 2
            for rel_id, data in results.items():
                assert isinstance(rel_id, int)
                assert data.hostname in {"one.example.com", "two.example.com"}
                assert data.additional_hostnames == []

    def test_get_requirer_data_skips_invalid(self, ctx):
        """Test get_requirer_data skips relations with invalid data."""
        valid_rel = testing.Relation(
            endpoint=GATEWAY_ROUTE_RELATION_NAME,
            interface="gateway-route",
            remote_app_data={
                "hostname": json.dumps("valid.example.com"),
                "additional_hostnames": json.dumps([]),
            },
        )
        invalid_rel = testing.Relation(
            endpoint=GATEWAY_ROUTE_RELATION_NAME,
            interface="gateway-route",
            remote_app_data={
                "hostname": json.dumps("not valid!"),
                "additional_hostnames": json.dumps([]),
            },
        )
        state = testing.State(leader=True, relations=[valid_rel, invalid_rel])

        with ctx(ctx.on.relation_changed(valid_rel), state) as mgr:
            results = mgr.charm.gateway_route.get_requirer_data()
            assert len(results) == 1
            assert next(iter(results.values())).hostname == "valid.example.com"

    def test_get_requirer_data_stores_valid_relations(self, ctx):
        """Test get_requirer_data populates _valid_relations."""
        rel = testing.Relation(
            endpoint=GATEWAY_ROUTE_RELATION_NAME,
            interface="gateway-route",
            remote_app_data={
                "hostname": json.dumps("app.example.com"),
                "additional_hostnames": json.dumps([]),
            },
        )
        state = testing.State(leader=True, relations=[rel])

        with ctx(ctx.on.relation_changed(rel), state) as mgr:
            mgr.charm.gateway_route.get_requirer_data()
            assert len(mgr.charm.gateway_route._valid_relations) == 1

    def test_publish_provider_data(self, ctx):
        """Test publish_provider_data writes to valid relations."""
        relation = testing.Relation(
            endpoint=GATEWAY_ROUTE_RELATION_NAME,
            interface="gateway-route",
            remote_app_data={
                "hostname": json.dumps("app.example.com"),
                "additional_hostnames": json.dumps([]),
            },
        )
        state = testing.State(leader=True, relations=[relation])

        with ctx(ctx.on.relation_changed(relation), state) as mgr:
            mgr.charm.gateway_route.get_requirer_data()
            mgr.charm.gateway_route.publish_provider_data(
                gateway_name="my-gateway",
                gateway_model="my-model",
                https_mode=HttpsMode.ENFORCED,
                gateway_address="10.0.0.1",
            )
            rel = mgr.charm.model.get_relation(GATEWAY_ROUTE_RELATION_NAME)
            app_data = rel.data[mgr.charm.app]
            assert json.loads(app_data["gateway_name"]) == "my-gateway"
            assert json.loads(app_data["gateway_model"]) == "my-model"
            assert json.loads(app_data["https_mode"]) == "enforced"
            assert json.loads(app_data["gateway_address"]) == "10.0.0.1"

    def test_publish_provider_data_includes_hsts_when_enforced(self, ctx):
        """Test publish_provider_data writes hsts_max_age when provided (enforced mode)."""
        relation = testing.Relation(
            endpoint=GATEWAY_ROUTE_RELATION_NAME,
            interface="gateway-route",
            remote_app_data={
                "hostname": json.dumps("app.example.com"),
                "additional_hostnames": json.dumps([]),
            },
        )
        state = testing.State(leader=True, relations=[relation])

        with ctx(ctx.on.relation_changed(relation), state) as mgr:
            mgr.charm.gateway_route.get_requirer_data()
            mgr.charm.gateway_route.publish_provider_data(
                gateway_name="my-gateway",
                gateway_model="my-model",
                https_mode=HttpsMode.ENFORCED,
                hsts_max_age=31536000,
            )
            rel = mgr.charm.model.get_relation(GATEWAY_ROUTE_RELATION_NAME)
            app_data = rel.data[mgr.charm.app]
            assert json.loads(app_data["hsts_max_age"]) == 31536000

    def test_publish_provider_data_omits_hsts_when_not_enforced(self, ctx):
        """Test publish_provider_data leaves hsts_max_age null when None (not enforced)."""
        relation = testing.Relation(
            endpoint=GATEWAY_ROUTE_RELATION_NAME,
            interface="gateway-route",
            remote_app_data={
                "hostname": json.dumps("app.example.com"),
                "additional_hostnames": json.dumps([]),
            },
        )
        state = testing.State(leader=True, relations=[relation])

        with ctx(ctx.on.relation_changed(relation), state) as mgr:
            mgr.charm.gateway_route.get_requirer_data()
            mgr.charm.gateway_route.publish_provider_data(
                gateway_name="my-gateway",
                gateway_model="my-model",
                https_mode=HttpsMode.ENABLED,
            )
            rel = mgr.charm.model.get_relation(GATEWAY_ROUTE_RELATION_NAME)
            app_data = rel.data[mgr.charm.app]
            assert json.loads(app_data["hsts_max_age"]) is None

    def test_publish_provider_data_skips_non_leader(self, ctx):
        """Test publish_provider_data does nothing when not leader."""
        relation = testing.Relation(
            endpoint=GATEWAY_ROUTE_RELATION_NAME,
            interface="gateway-route",
            remote_app_data={
                "hostname": json.dumps("app.example.com"),
                "additional_hostnames": json.dumps([]),
            },
        )
        state = testing.State(leader=False, relations=[relation])

        with ctx(ctx.on.relation_changed(relation), state) as mgr:
            mgr.charm.gateway_route.publish_provider_data(
                gateway_name="my-gateway",
                gateway_model="my-model",
                https_mode=HttpsMode.ENFORCED,
            )
            rel = mgr.charm.model.get_relation(GATEWAY_ROUTE_RELATION_NAME)
            assert "gateway_name" not in rel.data[mgr.charm.app]


# --- Requirer tests ---


class TestGatewayRouteRequirer:
    """Tests for GatewayRouteRequirer."""

    @pytest.fixture()
    def ctx(self):
        """Testing context for the requirer charm."""
        return testing.Context(RequirerCharm, meta=RequirerCharm.META)

    def test_publish_requirer_data(self, ctx):
        """Test publish_requirer_data writes hostname to relation."""
        relation = testing.Relation(
            endpoint=GATEWAY_ROUTE_RELATION_NAME,
            interface="gateway-route",
        )
        state = testing.State(leader=True, relations=[relation])

        with ctx(ctx.on.relation_changed(relation), state) as mgr:
            mgr.charm.gateway_route.publish_requirer_data(
                hostname="myapp.example.com",
                additional_hostnames=["alt.example.com"],
            )
            rel = mgr.charm.model.get_relation(GATEWAY_ROUTE_RELATION_NAME)
            app_data = rel.data[mgr.charm.app]
            assert json.loads(app_data["hostname"]) == "myapp.example.com"
            assert json.loads(app_data["additional_hostnames"]) == ["alt.example.com"]

    def test_publish_requirer_data_no_additional_hostnames(self, ctx):
        """Test publish_requirer_data with no additional hostnames."""
        relation = testing.Relation(
            endpoint=GATEWAY_ROUTE_RELATION_NAME,
            interface="gateway-route",
        )
        state = testing.State(leader=True, relations=[relation])

        with ctx(ctx.on.relation_changed(relation), state) as mgr:
            mgr.charm.gateway_route.publish_requirer_data(
                hostname="myapp.example.com",
            )
            rel = mgr.charm.model.get_relation(GATEWAY_ROUTE_RELATION_NAME)
            app_data = rel.data[mgr.charm.app]
            assert json.loads(app_data["hostname"]) == "myapp.example.com"
            assert json.loads(app_data["additional_hostnames"]) == []

    def test_publish_requirer_data_invalid_hostname_raises(self, ctx):
        """Test publish_requirer_data raises on invalid hostname."""
        relation = testing.Relation(
            endpoint=GATEWAY_ROUTE_RELATION_NAME,
            interface="gateway-route",
        )
        state = testing.State(leader=True, relations=[relation])

        with (
            ctx(ctx.on.relation_changed(relation), state) as mgr,
            pytest.raises(GatewayRouteInvalidRelationDataError),
        ):
            mgr.charm.gateway_route.publish_requirer_data(
                hostname="not valid!",
            )

    def test_publish_requirer_data_skips_non_leader(self, ctx):
        """Test publish_requirer_data does nothing when not leader."""
        relation = testing.Relation(
            endpoint=GATEWAY_ROUTE_RELATION_NAME,
            interface="gateway-route",
        )
        state = testing.State(leader=False, relations=[relation])

        with ctx(ctx.on.relation_changed(relation), state) as mgr:
            mgr.charm.gateway_route.publish_requirer_data(
                hostname="myapp.example.com",
            )
            rel = mgr.charm.model.get_relation(GATEWAY_ROUTE_RELATION_NAME)
            assert "hostname" not in rel.data[mgr.charm.app]

    def test_get_provider_data_valid(self, ctx):
        """Test get_provider_data returns validated data."""
        relation = testing.Relation(
            endpoint=GATEWAY_ROUTE_RELATION_NAME,
            interface="gateway-route",
            remote_app_data={
                "gateway_name": json.dumps("my-gateway"),
                "gateway_model": json.dumps("my-model"),
                "https_mode": json.dumps("enforced"),
            },
        )
        state = testing.State(leader=True, relations=[relation])

        with ctx(ctx.on.relation_changed(relation), state) as mgr:
            data = mgr.charm.gateway_route.get_provider_data()
            assert data is not None
            assert data.gateway_name == "my-gateway"
            assert data.gateway_model == "my-model"
            assert data.https_mode == HttpsMode.ENFORCED

    def test_get_provider_data_no_relation(self, ctx):
        """Test get_provider_data returns None without a relation."""
        state = testing.State(leader=True, relations=[])

        with ctx(ctx.on.start(), state) as mgr:
            data = mgr.charm.gateway_route.get_provider_data()
            assert data is None

    def test_get_provider_data_invalid_https_mode_raises(self, ctx):
        """Test get_provider_data raises on invalid https_mode."""
        relation = testing.Relation(
            endpoint=GATEWAY_ROUTE_RELATION_NAME,
            interface="gateway-route",
            remote_app_data={
                "gateway_name": json.dumps("my-gateway"),
                "gateway_model": json.dumps("my-model"),
                "https_mode": json.dumps("invalid-mode"),
            },
        )
        state = testing.State(leader=True, relations=[relation])

        with (
            ctx(ctx.on.relation_changed(relation), state) as mgr,
            pytest.raises(GatewayRouteInvalidRelationDataError),
        ):
            mgr.charm.gateway_route.get_provider_data()


# --- L4 listener tests ---


class TestGatewayRouteL4Listener:
    """Tests for the L4 listener request model and its transport over the relation."""

    def test_name(self):
        """Test the listener name is derived from protocol and port."""
        assert GatewayRouteL4Listener(protocol=L4Protocol.UDP, port=4433).name == "udp-4433"
        listener = GatewayRouteL4Listener(
            protocol=L4Protocol.TLS_TERMINATE, port=8883, hostname="mqtt.example.com"
        )
        assert listener.name == "tls-terminate-8883"

    def test_tls_terminate_requires_hostname(self):
        """Test a tls-terminate listener without a hostname is rejected."""
        with pytest.raises(ValueError, match="hostname is required"):
            GatewayRouteL4Listener(protocol=L4Protocol.TLS_TERMINATE, port=8883)

    @pytest.mark.parametrize("port", [0, 65536])
    def test_port_out_of_range(self, port):
        """Test ports outside 1-65535 are rejected."""
        with pytest.raises(ValueError):
            GatewayRouteL4Listener(protocol=L4Protocol.TCP, port=port)

    def test_requirer_publishes_and_provider_reads_l4_listeners(self):
        """Test requested listeners are written by the requirer and parsed by the provider."""
        requirer_ctx = testing.Context(RequirerCharm, meta=RequirerCharm.META)
        relation = testing.Relation(
            endpoint=GATEWAY_ROUTE_RELATION_NAME, interface="gateway-route"
        )
        listeners = [
            GatewayRouteL4Listener(protocol=L4Protocol.UDP, port=14567),
            GatewayRouteL4Listener(
                protocol=L4Protocol.TLS_TERMINATE, port=8883, hostname="mqtt.example.com"
            ),
        ]
        state = testing.State(leader=True, relations=[relation])
        with requirer_ctx(requirer_ctx.on.relation_changed(relation), state) as mgr:
            mgr.charm.gateway_route.publish_requirer_data(
                hostname="app.example.com", l4_listeners=listeners
            )
            out = mgr.run()
        written = out.get_relation(relation.id).local_app_data

        provider_ctx = testing.Context(ProviderCharm, meta=ProviderCharm.META)
        provider_relation = testing.Relation(
            endpoint=GATEWAY_ROUTE_RELATION_NAME,
            interface="gateway-route",
            remote_app_data=written,
        )
        with provider_ctx(
            provider_ctx.on.relation_changed(provider_relation),
            testing.State(leader=True, relations=[provider_relation]),
        ) as mgr:
            data = next(iter(mgr.charm.gateway_route.get_requirer_data().values()))
            assert [listener.name for listener in data.l4_listeners] == [
                "udp-14567",
                "tls-terminate-8883",
            ]
            assert data.l4_listeners[1].hostname == "mqtt.example.com"

    def test_requirer_can_publish_l4_listeners_without_hostname(self):
        """Test a requirer needing only L4 listeners publishes no hostname."""
        ctx = testing.Context(RequirerCharm, meta=RequirerCharm.META)
        relation = testing.Relation(
            endpoint=GATEWAY_ROUTE_RELATION_NAME, interface="gateway-route"
        )
        with ctx(
            ctx.on.relation_changed(relation), testing.State(leader=True, relations=[relation])
        ) as mgr:
            mgr.charm.gateway_route.publish_requirer_data(
                hostname=None,
                l4_listeners=[GatewayRouteL4Listener(protocol=L4Protocol.UDP, port=4433)],
            )
            data = mgr.charm.model.get_relation(GATEWAY_ROUTE_RELATION_NAME).data[mgr.charm.app]
            assert json.loads(data["hostname"]) is None
            assert json.loads(data["l4_listeners"])[0]["port"] == 4433

    def test_requirer_data_without_l4_listeners_is_still_valid(self):
        """Test data published by an older requirer parses with no L4 listeners."""
        ctx = testing.Context(ProviderCharm, meta=ProviderCharm.META)
        relation = testing.Relation(
            endpoint=GATEWAY_ROUTE_RELATION_NAME,
            interface="gateway-route",
            remote_app_data={"hostname": json.dumps("app.example.com")},
        )
        with ctx(
            ctx.on.relation_changed(relation), testing.State(leader=True, relations=[relation])
        ) as mgr:
            data = next(iter(mgr.charm.gateway_route.get_requirer_data().values()))
            assert data.l4_listeners == []

    def test_invalid_l4_listener_marks_relation_invalid(self):
        """Test a malformed listener request invalidates the relation data."""
        ctx = testing.Context(ProviderCharm, meta=ProviderCharm.META)
        relation = testing.Relation(
            endpoint=GATEWAY_ROUTE_RELATION_NAME,
            interface="gateway-route",
            remote_app_data={
                "hostname": json.dumps("app.example.com"),
                "l4_listeners": json.dumps([{"protocol": "sctp", "port": 1}]),
            },
        )
        with ctx(
            ctx.on.relation_changed(relation), testing.State(leader=True, relations=[relation])
        ) as mgr:
            assert mgr.charm.gateway_route.get_requirer_data() == {}

    def test_provider_publishes_accepted_listeners_per_relation(self):
        """Test the accepted listener names are published to the matching relation only."""
        ctx = testing.Context(ProviderCharm, meta=ProviderCharm.META)
        rel_1 = testing.Relation(
            endpoint=GATEWAY_ROUTE_RELATION_NAME,
            interface="gateway-route",
            remote_app_data={"hostname": json.dumps("a.example.com")},
        )
        rel_2 = testing.Relation(
            endpoint=GATEWAY_ROUTE_RELATION_NAME,
            interface="gateway-route",
            remote_app_data={"hostname": json.dumps("b.example.com")},
        )
        state = testing.State(leader=True, relations=[rel_1, rel_2])
        with ctx(ctx.on.relation_changed(rel_1), state) as mgr:
            mgr.charm.gateway_route.get_requirer_data()
            mgr.charm.gateway_route.publish_provider_data(
                gateway_name="gw",
                gateway_model="m",
                https_mode=HttpsMode.ENABLED,
                l4_listeners={rel_1.id: ["udp-14567"]},
            )
            relations = {r.id: r for r in mgr.charm.model.relations[GATEWAY_ROUTE_RELATION_NAME]}
            assert json.loads(relations[rel_1.id].data[mgr.charm.app]["l4_listeners"]) == [
                "udp-14567"
            ]
            assert json.loads(relations[rel_2.id].data[mgr.charm.app]["l4_listeners"]) == []
