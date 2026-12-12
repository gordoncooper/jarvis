# hello-web

A static page served by an unprivileged nginx (`nginxinc/nginx-unprivileged`, pinned by digest) that also calls other things, so a live deploy exercises the network grants.

**Demonstrates:**

- **A need.** `network.needs: [files]`: the env says where hello-web's files come from, and `deploy/` reads the address as `${need_files}`. With the env's `provide files notes:http`, `/notes/` reaches [notes](../notes/)'s named port `http`. `/blocked/` calls `lan-demo`, which no env line provides, so the default-deny egress blocks it and nginx answers 502.
- **Internet egress.** `network.egress.internet: true`: `/internet/` fetches a public page. Never the LAN or the cluster.
- **ConfigMap-driven config and an init container.** The nginx site is a ConfigMap template; the `render-config` init container writes it, with the cluster DNS address filled in, into a memory-backed emptyDir.
- **Restricted pods.** Non-root, all capabilities dropped, `RuntimeDefault` seccomp, read-only root filesystem (emptyDir for `/tmp`), `priorityClassName: hosted-app`, startup, readiness and liveness probes on `/healthz`, memory request equal to limit (web 64Mi, init 16Mi).
- **A web entry.** `network.web: [{service: hello-web, port: 80}]`: core makes the HTTPRoute on the apps door to that Service and port. The app ships no route.

- `app.yaml`: one web entry, `needs: [files]`, `egress.internet: true`, `volumes: []`.
- Address: `https://hello-web.apps.<dns suffix>`.

**Env grants:** `internet` for `/internet/`, and `provide files notes:http` (with `notes` listed) for `/notes/`. Without them each stays closed, and `jarvis validate` warns. List `lan-demo` too if you want the refused call to fail at the network policy rather than on a missing service; both answer 502.
