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

## Request listeners over `gateway-route-tcp` and `gateway-route-udp`

A related charm can ask for a dedicated TCP or UDP port on the `Gateway`, instead of having it
configured by hand. The `gateway-route` interface stays HTTP only. Use the
`gateway-route-tcp` endpoint for TCP and the `gateway-route-udp` endpoint for UDP; a charm can
use both, for example to serve a TCP and a QUIC endpoint on the same port number.

The requirer publishes `port` (the port on the `Gateway`) and optionally `backend_port` (the
port of its Service, defaults to `port`) in its application databag. On a TCP request,
`hostname` makes the `Gateway` terminate TLS with the certificate of that hostname. The
requirer must open the backend port on its Service, for example with `set_ports`. See the
`gateway_route_l4` library for the requirer and provider helpers.

For each accepted request the charm adds a listener named `{protocol}-{port}` to the `Gateway`
and a `TCPRoute` or `UDPRoute` forwarding to the Service named after the requirer application.
The charm publishes the `Gateway` address and whether the request was accepted, with the reason
when it was not. The relations work in every proxy mode and do not need a `gateway-route` or
`gateway` integration.

A request is rejected when its port is reserved for HTTP(S), or when a route of the
`extra-routes` option or a requirer with a lower relation ID already uses the same protocol
family and port.

## Use an existing TLS secret

To serve the certificates from a source other than the `certificates` relation, for example
Let's Encrypt certificates issued by certbot, create a `kubernetes.io/tls` secret in the model
and reference it with the `tls-secret-name` option:

```bash
kubectl -n <model> create secret tls wildcard-tls --cert=fullchain.pem --key=privkey.pem
juju config gateway-api-integrator tls-secret-name=wildcard-tls
```

The secret must cover all hostnames and is not modified by the charm. Refresh it from the
certbot deploy hook after each renewal. When the option is set, the `certificates` relation is
not required and its certificates are ignored.

## Requirements

- The Gateway API `TCPRoute` and `UDPRoute` custom resource definitions, served as `v1` or `v1alpha2`, when `tcp`,
  `tls-terminate` or `udp` routes are configured. The unit is blocked if they are missing.
- Services in the same namespace as the charm.
