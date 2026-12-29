# Write a hosted app

A hosted app is one folder at the root of your apps repository, released by tag. The cluster reads that repository over `https` with no credential, so on GitHub it is public. The app is untrusted: the env grants what it may reach, and admission holds it there. This guide packages a made-up `myapp`; an env turns it on as [Add a hosted app to an env](add-a-hosted-app.md) says, and the full rules are [app hosting's contract](../core/feature/app-hosting/CONTRACT.md).

## What fits

| If your app needs | Here's how |
| --- | --- |
| Its own manifests | `deploy/`: Deployments, StatefulSets, Jobs, CronJobs, ClusterIP Services, ConfigMaps, Secrets (as public as the repository), PVCs, PodDisruptionBudgets, HorizontalPodAutoscalers |
| An upstream Helm chart at an `oci://` address | `chart` in `app.yaml`, with the chart's ServiceAccount, Ingress, route and CRDs off (its tests never run) |
| Only an image | A generic chart, such as [bjw-s app-template](https://bjw-s-labs.github.io/helm-charts/docs/app-template/) |
| Settings the env passes in | A chart app: the env's entry sets its `values` |
| Web pages over HTTPS | A web entry: `https://myapp.apps.<dns suffix>`, under the env's DNS suffix, or `myapp-<entry>.apps.<dns suffix>` for one named `<entry>` |
| Routing one Service and port can't express | `ownRoute: true` on the entry, and the app's own HTTPRoute |
| Data that's kept | A volume, backed up or declared `backup: false`: a PVC named exactly as declared (a chart's `fullnameOverride`, app-template's `forceRename`), annotated `backup: none` when it isn't backed up. k3s's local-path makes its root mode `0777` and ignores `fsGroup`, so a private home goes in a subdirectory (`subPath`). Set `fsGroup` all the same: an env's own storage class may need it |
| A database | Its own dump, written into its volume by a sidecar or CronJob, keeping a few: unless the env's storage takes snapshots, a backup copies files while the app writes, and a live database can restore corrupt |
| A password or token | A Secret the env seals for it ([its credentials](add-a-hosted-app.md#its-credentials)), named in its pods with `optional:` as they need |
| A TCP or UDP port on the LAN | A named port, and the env's `lan-port` grant |
| Another app, or a LAN device (a NAS's API, a printer) | A need, and the env's `provide` grant |
| The internet, or the whole LAN | `egress`, and the env's `internet` or `lan-all` grant |
| Root, privileged mode, the host's network or a host path | Its `risky` item, and the env's grant for it (`privileged`, `root`, `host-network` or `host-path`) |
| A GPU | `gpu: {memory: 16G}` (a floor in G, as cards are sold, so `16G` and not `16Gi`; `{}` for any), the env's `gpu` grant, and `nvidia.com/gpu: 1` on its container. One card, so a Deployment takes `strategy: Recreate`. It sets `resources` too: the default cap refuses a pod that large at run time, which the check can't see |

Not as an app: cluster-wide objects or API rights (CRDs, operators, webhooks, DaemonSets), its own Ingress, LoadBalancer or NodePort, or a name outside `apps.<dns suffix>`.

## Write myapp

In your apps repository, the folder `myapp/` names the app: a lowercase DNS label of at most 59 characters. It runs in namespace `app-myapp`.

1. Write `myapp/app.yaml`. Only `volumes` is required (`[]` for none); each field is in the CRD, `core/feature/app-hosting/crd/app-crd.yaml`.

   ```yaml
   apiVersion: hosting.jarvis.io/v1
   kind: App
   metadata:
     name: myapp
   spec:
     network:
       web:                  # https://myapp.apps.<dns suffix>, to Service web, port 8080
         - service: web
           port: 8080
       ports:                # what it serves, under names it picks; opens nothing alone
         - name: mqtt
           service: broker
           port: 1883
           protocol: TCP
       needs: [db]           # what it must reach; the env says from where
       egress:
         internet: true      # asks for the internet; the env decides
     volumes:
       - name: data          # a PVC named data
         backup: true
   ```

   An app never names another app, a LAN address or a LAN port number. Its `deploy/` objects and a chart's values read where its needs and LAN ports are from [variables](../core/feature/app-hosting/CONTRACT.md#the-app-file), such as `${need_db:=db.invalid}` with a default. Render fills them in, so a changed grant reaches the objects, but an app that copies its config into its volume on first start keeps the first value: pass such a value through a container env var its config reads. Optional: `risky`, and `resources`, what all its pods need together; above 500m CPU or 512Mi, the env's entry must set its cap. CPU counts by its requests, which share a busy node, so a container needs no CPU limit.
2. Put its objects in `myapp/deploy/`, plain manifests or a kustomization, with no `metadata.namespace`. Or ship no `deploy/` and name an upstream chart, which core installs as it is:

   ```yaml
   spec:
     chart:
       url: oci://registry.example/charts/myapp
       version: 1.2.3
       digest: sha256:<digest>   # optional: pulled in place of the version's tag
       values: {}                # the chart's values, set so its output meets admission
   ```

   Either way, the objects meet admission: [its table](../core/feature/app-hosting/GRANTS.md#what-admission-holds). Nothing waits for an app's pods, so a long first start, such as a model download, needs a `startupProbe` that outlasts it. Images by digest are your apps repository's choice; core asks for none.
3. Check it from your apps repository, with [the CLI](quickstart.md#2-install-the-tools): `jarvis app check myapp`. It checks against the CLI's own core release; run inside an instance repository, with the folder's path, against the one the env pins. CI runs it as `uses: gordoncooper/jarvis/.github/actions/app-check@<tag>`, at a core tag. It holds `app.yaml` to its schema and the objects to admission; like the cluster, each policy reports only its first refusal of an object, so fix it and run again. An object's misspelt field, or a web entry with no such Service, shows only in the cluster.
4. Release it as the tag an env runs, `myapp/v0.1.0`, and never move a released tag: an env pins the commit it named, so a moved tag shows up as a render diff on the env's next pull request.

## Limits

- Web names answer on the LAN only. Traefik reaches the app over plain HTTP, passing WebSockets and `X-Forwarded-Proto: https`, from a pod address that changes; only the app's namespace, Traefik and callers the env grants reach it, so an app may trust the env's `pod_cidr` for forwarded headers.
- Pods don't get the env's CA: reach another app through a need, not its web name.
- No NAS share as a volume of its own: reach a NAS's API as a LAN device. An env's storage class may still be a network share, where SQLite's WAL mode doesn't work.
- What the network policies can't hold: [app hosting's limits](../core/feature/app-hosting/GRANTS.md#limits).
