# Add a hosted app

A hosted app lives in the apps repository, one folder per app, and is untrusted: core decides what it may do, and the cluster holds it to that. The rules are in [core/feature/app-hosting/CONTRACT.md](../core/feature/app-hosting/CONTRACT.md).

Start from one of the three examples in the `jarvis-apps` apps repository:

- [hello-web](../ci/tests/fixtures/app-hosting/jarvis-apps/hello-web/): a web app with one web entry, which asks for the internet and needs `files` from another app.
- [notes](../ci/tests/fixtures/app-hosting/jarvis-apps/notes/): a stateful one, with a backed-up volume and a named port, `http`, which an env can provide hello-web's need from.
- [lan-demo](../ci/tests/fixtures/app-hosting/jarvis-apps/lan-demo/): a named port an env can place on the LAN, and no web address, run from an image by a generic upstream chart.

The links are to [ci/tests/fixtures/app-hosting/jarvis-apps/](../ci/tests/fixtures/app-hosting/jarvis-apps/), which holds copies of those three folders for this repository's tests.

## What fits

The rules are the contract's; this is the short form, by what an app needs.

| If your app needs | Here's how |
| --- | --- |
| Its own manifests | `deploy/`, with the kinds below: Deployments, StatefulSets, Jobs, CronJobs, ClusterIP Services, ConfigMaps, Secrets, volume claims, PodDisruptionBudgets, HorizontalPodAutoscalers |
| A vendor's Helm chart, published at an `oci://` address | Name it in `app.yaml`, with its ServiceAccount, Ingress, route and CRDs off in its values |
| Only an image, or a compose-style app | A generic chart (bjw-s app-template), as lan-demo does |
| Web pages over HTTPS | A web entry: `<app>.apps.<dns suffix>`, or `<app>-<entry>.apps.<dns suffix>`; routing one Service and port can't express uses `ownRoute` |
| Data that's kept | Volumes, backed up with the app's own credential, or declared `backup: false` |
| A port on the LAN, TCP or UDP | A named port, and the env's `lan-port <port> <number>` |
| Another app | A need, and the env's `provide <need> <app>:<port>` |
| A LAN device (a NAS's API, a bridge, a printer) | A need, and the env's `provide <need> <range> <port>/<protocol>` |
| The internet, or the whole LAN | `egress.internet` or `egress.lan`, and the env's `internet` or `lan-all` |
| Root, privileged, the host's network or a host path | Its `risky` item, and the env's `root`, `privileged`, `host-network` or `host-path` |

Not as an app, by design:

- Cluster-wide objects or Kubernetes API rights (CRDs, operators, webhooks, a ServiceAccount with rights), and per-node agents (DaemonSets): those belong in a core feature.
- Its own Ingress, LoadBalancer, NodePort or external IP: core makes those, from a web entry or a `lan-port` grant.
- A name that isn't one of its web entries' (under `apps.<dns suffix>`), public or internal.
- NFS, iSCSI or Ceph volumes in the app's own pods: the node would mount them outside every NetworkPolicy.

Not yet, each with what brings it and the way round today:

- NAS storage as a volume: a core feature will name a share as a storage class, with the first app that needs NAS data (media, models, datasets). Until then, reach the NAS's API as a LAN device.
- GPUs: a core feature, right after v0.9.0.
- The app's own secrets (API keys, tokens) sealed in the env's repository: planned, built with the first app that needs one. An env's `values` reach a chart in plaintext.
- A core service as a need: it comes once a core feature provides one. The mechanism exists, but no feature provides one yet.
- Calling another app's HTTPS web name with the env's CA trusted: it comes with the first app that needs it. Until then pods don't get the CA; use a need, over cluster HTTP.
- An HTTPS-only backend as a web entry: it comes with the first app that needs it. Until then web entries are plain HTTP; use a `lan-port`.
- One app listed twice: it comes with the first env that needs it.

Limits worth knowing: a volume lives on the node that made it, so on more than one node a stateful app stays there; each app has a quota, 500m CPU and 512Mi memory unless `resources` raises it; an app's first backed-up volume takes one operator step, `jarvis secrets`; web names answer on the LAN only; images and probes are the app's own.

## Write it

In the apps repository:

1. Make `<name>/`. The folder name is the app's name: a lowercase DNS label of at most 59 characters. Its namespace is `app-<name>`.
2. Write `<name>/app.yaml`:

   ```yaml
   apiVersion: hosting.jarvis.io/v1alpha1
   kind: App
   metadata:
     name: <name>
   spec:
     network:
       web:                 # absent = no web address; core makes each entry's HTTPRoute
         - service: web     # a Service of the app's, served at https://<name>.apps.<dns suffix>
           port: 80         # its port, plain HTTP
         - name: admin      # optional: https://<name>-admin.apps.<dns suffix>
           service: admin
           port: 8080
     volumes:               # every PVC the app keeps; [] for none
       - name: data
         backup: true
   ```

   The rest of `network` says what the app serves and what it must reach, in its own words. None of it opens anything: the env decides each opening ([Turn it on](#turn-it-on-in-an-env), step 3).

   ```yaml
   network:
     ports:                 # named ports: what the app serves, under names it picks
       - name: game         # a DNS label that says what the port is: http, sql, mqtt-tls, game
         service: minecraft # a ClusterIP Service of the app's, with a selector
         port: 25565        # that Service's port
         protocol: TCP      # or UDP
     needs: [database]      # what the app must reach; the env says where each comes from
     egress:
       internet: true       # asks for any port to the internet, never the LAN or the cluster; default false
       lan: true            # asks for the whole LAN; default false
   ```

   An app never names another app, a LAN address or a LAN port number. A `deploy/` app reads the address of a need the env provides from inside the cluster as `${need_<need>}` (`<service>.<namespace>.svc.cluster.local:<port>`), and the number the env gives one of its named ports as `${lan_port_<named port>}`, dashes as underscores; one that must also run where the env provides none gives a default, `${need_database:=db.invalid}`. `jarvis.apps.check` refuses a `deploy/` that reads any other variable. A chart app gets an address or number from the env's `values`.

   Also optional: `resources` (500m CPU, 512Mi memory for the whole app) and `risky` (nothing). Probes stay with the app's objects.

   An app whose routing one Service and port cannot express (several paths or backends) marks its entry `ownRoute: true` and ships that entry's HTTPRoute in `deploy/`: `hostnames: [${app_host}]` and `parentRefs: [{name: jarvis, namespace: platform-gateway, sectionName: apps}]`. The cluster refuses any other route an app ships, such as a chart's own route left on.
3. Put the app's objects in `<name>/deploy/`: plain manifests, or a kustomization. Or, for an app with an upstream Helm chart, ship no `deploy/` and name the chart in `app.yaml`; core installs it as the app, as is, with no fork:

   ```yaml
   spec:
     chart:
       url: oci://ghcr.io/example/charts/wiki   # the chart's own oci:// address
       version: 1.2.3
       values: {}                               # the chart's values, adapted to the rules below
   ```

   An app that ships only an image uses a generic chart such as [bjw-s app-template](https://bjw-s-labs.github.io/helm-charts/docs/app-template/), as lan-demo does. The chart's output meets the same rules as `deploy/`: turn off its ServiceAccount, Ingress, route and CRDs, and leave its namespace to the release. Either way, leave `metadata.namespace` unset. Only ConfigMaps, Secrets, Services, PVCs, Deployments, StatefulSets, Jobs, CronJobs, HTTPRoutes (an `ownRoute` entry's only), PodDisruptionBudgets and HorizontalPodAutoscalers. Pods meet Pod Security `restricted`: each container runs as non-root (`runAsNonRoot: true`) with `allowPrivilegeEscalation: false` and `capabilities.drop: [ALL]` (adding back only `NET_BIND_SERVICE`), a `seccompProfile` of `RuntimeDefault` (or `Localhost`) is set on the pod or every container, and pods use only configMap, secret, emptyDir, PVC, projected, downwardAPI, csi or ephemeral volumes. Each container's memory request equals its memory limit (or set the limit alone): the app reserves all the memory it may use, and a container past its limit is OOM-killed and restarted. Set no `priorityClassName`: core runs every app pod at `hosted-app`, below everything else, so core preempts it when space runs out. A PVC is named like a declared volume, carries annotation `backup: none` exactly when declared `backup: false`, and sets no `volumeName`, `dataSource` or `dataSourceRef`. The Gateway serves each web address's TLS. Every Service is ClusterIP (headless included), names no host (`coredns.io/hostname`, external-dns) and carries no Traefik annotation: core makes the LoadBalancer of each named port an env places on the LAN, copying its Service's selector and targetPort, so set a chart's Service type to ClusterIP in its values.
4. Run `<core checkout>/.venv/bin/python -m jarvis.apps.check <name>`, from a core checkout at the env's tag after `make deps` (which makes its `.venv`). It holds the app file to the CRD and each object to the cluster's admission as the app's tenant applies it, one message per policy and object, the cluster's own; the apps repository's CI runs the same tool through the app-check Action at a core tag (`uses: <owner>/jarvis/.github/actions/app-check@<tag>`).
5. Release it as a tag, `<name>/v<x.y.z>`, which an env pins. jarvis-apps' workflow tags it from the folder's `VERSION` file (`0.1.0`) when a change merges.

## Turn it on in an env

In the env's repository:

1. Once per env, turn app hosting on (it is off by default): add to `envs/<env>/values/switches.yaml`

   ```yaml
   features:
     - app-hosting
   ```

   Without it, env-schema refuses an app list. The first time, `features` may fail one apply while the new App CRD becomes known to the API server and Kyverno; its next retry, about a minute later, passes on its own.
2. Add the app's entry under `apps` in `envs/<env>/values/apps.yaml`, pinned to a released tag, with the apps repository as `repository` if it is not there yet. The apps repository tags `<name>/v<VERSION>` from the app's `VERSION` file when a change merges, and the env runs that tag until `version` moves; the instance's Renovate preset opens a PR for each new tag:

   ```yaml
   repository: https://github.com/<owner>/<apps repository>
   apps:
     <name>:
       version: v0.1.0
   ```

   For an app with a chart, the entry's `values:` lay the env's values over the app file's, such as a hostname the app must know; `jarvis validate` renders the chart with both against the same rules.

3. If the app's file asks for a risky item in `spec.risky`, the internet, the whole LAN or a need, or serves a named port you want on the LAN, add the matching grant under its entry's `grants:`, one item each: `privileged`, `root`, `host-network`, `host-path`, `internet`, `lan-all` (for `egress.lan: true`), `lan-port <named port> <number>` (the named port on the LAN at that number, with the port's protocol), or a `provide` line for a need.

   How to read a `provide` line: the word after `provide` is one of the app's needs, and the rest says where it comes from. Either a listed app and one of its named ports, joined by a colon as a host and port are (`provide database postgres:sql`), or a LAN range and a port, one line per port (`provide hue-bridge 192.168.20.5/32 443/TCP`). A need comes from one place. A provide from an app lets this app's pods reach that app's pods behind the named port, and nothing else of it; the providing app needs no grant, and its named port need not be on the LAN. For example:

   ```yaml
   apps:
     postgres:
       version: v0.4.0                  # serves named port sql; on no LAN, reached only where provided
     gitea:
       version: v1.2.0
       grants:
         - lan-port ssh 2222            # gitea's named port ssh on the LAN at 2222 (22 is the node's)
         - provide database postgres:sql
         - internet
     node-red:
       version: v2.1.0
       grants:
         - provide hue-bridge 192.168.20.5/32 443/TCP
   ```

   The file only asks, and the env decides: `jarvis validate` fails a risky ask with no grant, since the cluster would refuse the objects that use it, and warns of an internet, LAN or need ask with no grant, which stays closed. Every grant matches an ask in the app's file at its tag, so when a new tag stops asking for an item, its Renovate PR fails until you remove the grant. A LAN grant (`lan-all`, or a `provide` from a LAN address) needs the env's ranges, `lan_cidrs` in `values/apps.yaml`, and a provide's range sits inside them. A `lan-port` number is refused when core or the node holds it, or another app already does. The render writes what the env opens into `flux/apps/<name>/network.yaml`, and a `deploy/` app's addresses and numbers into ConfigMap `app-<name>-network`, so adding or removing a grant opens or closes it on Flux's next reconcile, with no new app tag. Removing a risky grant fails `jarvis validate` while the app's file asks for it. Once it is gone, what runs on it stops within minutes (pods and Jobs that need it), and the app's volumes stay; adding it back restores them. `internet` is not the only way out: cluster DNS forwards any name, so an app with none can still send data through lookups. `host-network` is more than binding host ports: it voids every NetworkPolicy on the app's node, so the app reaches every pod there and the node's own ports.
4. A `backup: true` volume is backed up with the app's own credential while the entry's `backups` is on (the default): `jarvis secrets --env <env>` mints it, and `jarvis validate` fails until it is sealed ([Backups and app credentials](#backups-and-app-credentials)). The first release of an app that adds a `backup: true` volume brings a Renovate PR that stays red until you run `jarvis secrets` for it and push the sealed credential: CI cannot mint the password. To keep the app's volumes out of backups, set `backups: false`.
5. Render the wiring: `jarvis render --env <env>`.
6. Run `jarvis validate`, then commit and push. `jarvis verify --env <env>` then checks the app's namespace, network baseline, grants and hosts, and that each LAN port's LoadBalancer and each need's allow select what their Service does.

Changing the app later is a new tag in the apps repository; the env runs it once the app's `version` moves, and `jarvis validate` checks it at that tag against the core the env pins.

## Backups and app credentials

An app's backups are on unless its entry in `values/apps.yaml` sets `backups: false`. With them on, an app whose file keeps a `backup: true` volume has its own credential: `jarvis validate` requires it, the render registers it, and app-hosting's apps server (`restic-apps`) serves it ([its contract](../core/feature/app-hosting/CONTRACT.md)). Schedule and retention are the env's. With them off, nothing is sealed and `jarvis verify` does not check the app's volumes.

**Add an app.**

1. `jarvis secrets --env <env>` seals each credential an app needs and lacks, while app hosting is listed. A second run changes nothing; a recorded file that has gone missing is refused, since its repositories open only with the first password.
2. `jarvis render --env <env>` registers it. Commit and push.
3. `restic-apps` restarts with the new user. A PVC that existed before: `kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml annotate pvc -n app-<name> <pvc> backup-credential=registered --overwrite`.
4. `jarvis verify --env <env>` passes; the next `restic-check` prints `PASS ns-app-<name>/pvc-<pvc>`.

**Retire an app.**

1. To keep data written since the last scheduled backup, back it up first: `kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml -n app-<name> delete replicationsource <pvc>`, and the source Kyverno makes again backs up at once.
2. Take it out of `apps` in `values/apps.yaml` and delete `secrets/app-<name>/` (`jarvis validate` fails a sealed file nothing reads), re-render, commit and push. Once Flux has pruned its App, `jarvis app remove <name>` deletes its credential's Secret with the rest of the app ([Turn it off](#turn-it-off)). To keep the app with its backups off, set its `backups: false` instead, and delete the Secret yourself: `kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml -n platform-backups delete secret backups-restic-app-<name>` (Flux does not prune it). Git history keeps the credential: restore the file before listing the name again, and its repositories open again.
3. Once the data is not needed, remove `<backup_path>/restic/ns-app-<name>` as root on the backup node. Until then `restic-check` prints `FAIL … no backup credential registered for it`, or, once app hosting is off, `FAIL … core's password does not open it`, and `restic-offsite` prints `FAIL … no backup credential registered for its app`.

With the off-host copy, an app's repositories are copied off-host with its own password. Reading one back into the drill namespace: [the off-host copy's contract](../core/feature/offsite-backup-copy/CONTRACT.md#restore-from-it-into-the-drill-namespace); onto a new disk with the rest: [Data disk lost](backups.md#rebuild-a-dead-node).

## Turn it off

1. To keep its data, back it up first ([Retire an app](#backups-and-app-credentials)). Remove its entry from `apps` in `values/apps.yaml`, and with it any `secrets/app-<name>/` (`jarvis validate` fails a sealed file nothing reads), and render again. Commit and push. Flux prunes the app's Kustomizations, which prune its objects, or its HelmRelease, which uninstalls the chart; it keeps the app's namespace and volumes.
2. Once Flux has pruned the App, run `jarvis app remove <name>` as the cluster admin. It deletes namespace `app-<name>` with its volumes, the tenant account, the app's Git and chart sources and its backup credential, and leaves its backups, here and off-host. It refuses while the env lists the app or provides another app's need from it, its App exists or its namespace lacks the label `hosting.jarvis.io/app=<name>`, and while a volume backups cover has no fresh backup, as `jarvis verify` judges it: to keep the data, list the app again and back it up first ([Retire an app](#backups-and-app-credentials)), or add `--force`. Run it soon after the App goes: about two backup intervals after the app is unlisted, `jarvis verify` judges its last backup stale, and `remove` then needs `--force`. Its repositories stay on the backup host until you delete them ([Retire an app](#backups-and-app-credentials), step 3).
3. With no app left, the env may turn app hosting off: remove `app-hosting` from `values/switches.yaml` and render again. Its objects prune but the App CRD, which keeps `prune: disabled`: delete it by hand once no App is left ([Turn it off](../core/feature/app-hosting/CONTRACT.md#turn-it-off)).
