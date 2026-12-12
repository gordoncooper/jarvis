# lan-demo

An echo server (`traefik/whoami`, pinned by digest) reachable on the LAN at the number the env gives it, with no web address. It ships no `deploy/`: the image runs from a generic upstream chart, [bjw-s app-template](https://bjw-s-labs.github.io/helm-charts/docs/app-template/), named in `app.yaml` with its values.

**Proves:** the env places an app's port on the LAN. `app.yaml` names one port, `network.ports: [{name: http, service: lan-demo, port: 8080, protocol: TCP}]`, and the chart's values make that Service ClusterIP.

- Without a grant, nothing is on the LAN.
- With one, core makes a LoadBalancer, `lan-http`, at the env's number, copying the Service's selector and target port. The grant goes under the app's entry in the env's `values/apps.yaml`:

  ```yaml
  apps:
    lan-demo:
      version: v0.3.0
      grants:
        - lan-port http 8080
  ```

Each env picks its own number: another env can grant `lan-port http 18080`, with no new tag. A grants file placed in this folder grants nothing, and the cluster refuses a LoadBalancer from the app itself.

- `app.yaml`: no `network.web` (so no web address), `volumes: []`, the one named port.
- `chart`: app-template 5.3.0, whose values make a Deployment (non-root, all capabilities dropped, `RuntimeDefault` seccomp, read-only root filesystem, startup, readiness and liveness probes on `/health`, memory request equal to limit at 32Mi) and the ClusterIP Service, and turn off the chart's own ServiceAccount, which a hosted app does not ship.

It stays LAN-port only: no web address, no egress, and no caller (hello-web's call to it is refused). Reachable from the LAN only.

**Env grant needed:** `lan-port http <number>`.
