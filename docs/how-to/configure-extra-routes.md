---
myst:
  html_meta:
    "description lang=en": "Learn how to expose services with static HTTP, TCP, TLS and UDP routes using the gateway-api-integrator charm"
---

(how_to_configure_extra_routes)=

# How to expose services with static routes

The `extra-routes` configuration option exposes Services in the charm's model through the
`Gateway` without a relation. Use it for workloads that don't provide an `ingress` or
`gateway-route` integration, or that need non-HTTP protocols such as MQTT over TLS or QUIC.

The `external-ips` option sets the addresses requested for the `Gateway`
(`Gateway.spec.addresses`), for gateway classes such as `envoy` that don't assign one on their
own.

## Configure routes

`extra-routes` is a JSON list. Each entry has these fields:

| Field | Applies to | Description |
| --- | --- | --- |
| `name` | all | Unique DNS label identifying the route. |
| `protocol` | all | `http` (default), `tcp`, `tls-terminate` or `udp`. |
| `service` | all | Name of a Service in the charm's model. |
| `service_port` | all | Port of the Service. |
| `hostnames` | `http`, `tls-terminate` | Hostnames served by the route. Certificates are requested for them. For `tls-terminate`, the first hostname selects the certificate. |
| `path_prefix` | `http` | Path prefix to match. Defaults to `/`. |
| `strip_prefix` | `http` | Rewrite the matched prefix to `/` before forwarding. |
| `port` | `tcp`, `tls-terminate`, `udp` | Port of the dedicated Gateway listener. Ports 80 and 443 are reserved for TCP. |

For example:

```bash
juju config gateway-api-integrator \
  gateway-class=envoy \
  external-ips=10.0.0.5 \
  extra-routes='[
    {"name": "ui", "service": "web", "service_port": 8080,
     "hostnames": ["app.example.com"]},
    {"name": "mqtts", "protocol": "tls-terminate", "port": 8883,
     "service": "emqx", "service_port": 1883, "hostnames": ["app.example.com"]},
    {"name": "mqtt-quic", "protocol": "udp", "port": 14567,
     "service": "emqx", "service_port": 14567}
  ]'
```

HTTP hostnames are served on the shared HTTP and HTTPS listeners. They follow the
`enforce-https` and `hsts-max-age` options like the hostnames of related applications, and are
published to the `dns-record` relation.

## Request listeners over `gateway-route`

A related application can also ask for dedicated TCP, TLS or UDP listeners, instead of having
them configured by hand. The `gateway-route` requirer publishes `l4_listeners` in its
application databag, for example `ingress-configurator` with its `l4-routes` option. For each
accepted entry the charm adds a listener named `{protocol}-{port}` to the `Gateway`, requests a
certificate for the `hostname` of `tls-terminate` entries, and publishes the accepted listener
names back in its own `l4_listeners`. The requirer then creates the `TCPRoute` or `UDPRoute`
attached to that listener.

An entry is rejected, and left out of the published list, when its port is a reserved HTTP(S)
port, or when a route of the `extra-routes` option or a requirer with a lower relation ID
already uses the same protocol family and port. Rejected entries are logged.

The listeners are created only in `gateway-route` mode. Relations that request only L4 listeners
do not need a hostname and don't trigger an IP address certificate request.

## Use an existing TLS secret

To serve the certificates from a source other than the `certificates` relation, for example
Let's Encrypt certificates issued by certbot, create a `kubernetes.io/tls` secret in the model
and reference it with the `tls-secret-name` option:

```bash
kubectl -n <model> create secret tls telemetry-le --cert=fullchain.pem --key=privkey.pem
juju config gateway-api-integrator tls-secret-name=telemetry-le
```

The secret must cover all hostnames and is not modified by the charm. Refresh it from the
certbot deploy hook after each renewal. When the option is set, the `certificates` relation is
not required and its certificates are ignored.

## Requirements

- The Gateway API `TCPRoute` and `UDPRoute` custom resource definitions, served as `v1` or `v1alpha2`, when `tcp`,
  `tls-terminate` or `udp` routes are configured. The unit is blocked if they are missing.
- Services in the same namespace as the charm.
