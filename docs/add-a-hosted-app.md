# Add a hosted app

A hosted app is one folder at the root of your apps repository, released by tag. The cluster reads that repository over `https` with no credential, so on GitHub it is public, unlike your clusters'. The app is untrusted: the env grants what it may reach, and admission holds it there. This guide packages a made-up `myapp`; the full rules are [app hosting's contract](../core/feature/app-hosting/CONTRACT.md).

## What fits

| If your app needs | Here's how |
| --- | --- |
| Its own manifests | `deploy/`: Deployments, StatefulSets, Jobs, CronJobs, ClusterIP Services, ConfigMaps, Secrets (as public as the repository), PVCs, PodDisruptionBudgets, HorizontalPodAutoscalers |
| An upstream Helm chart at an `oci://` address | `chart` in `app.yaml`, with the chart's ServiceAccount, Ingress, route and CRDs off |
| Only an image | A generic chart, such as [bjw-s app-template](https://bjw-s-labs.github.io/helm-charts/docs/app-template/) |
| Web pages over HTTPS | A web entry: `https://myapp.apps.<dns suffix>`, under the env's DNS suffix, or `myapp-<entry>.apps.<dns suffix>` for one named `<entry>` |
| Routing one Service and port can't express | `ownRoute: true` on the entry, and the app's own HTTPRoute, as the contract says |
| Data that's kept | A volume, backed up or declared `backup: false` |
| A TCP or UDP port on the LAN | A named port, and the env's `lan-port` grant |
| Another app, or a LAN device (a NAS's API, a printer) | A need, and the env's `provide` grant |
| The internet, or the whole LAN | `egress`, and the env's `internet` or `lan-all` grant |
| Root, privileged mode, the host's network or a host path | Its `risky` item, and the env's grant of the same name |

Not as an app: cluster-wide objects or API rights (CRDs, operators, webhooks, DaemonSets), its own Ingress, LoadBalancer or NodePort, or a name outside `apps.<dns suffix>`.

## Write myapp

In your apps repository, the folder `myapp/` names the app: a lowercase DNS label of at most 59 characters. It runs in namespace `app-myapp`.

1. Write `myapp/app.yaml`. Only `volumes` is required (`[]` for none); each field is in the CRD, `core/feature/app-hosting/crd/app-crd.yaml`.

   ```yaml
   apiVersion: hosting.jarvis.io/v1alpha1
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

   An app never names another app, a LAN address or a LAN port number. A `deploy/` app reads where its needs and LAN ports are from [variables](../core/feature/app-hosting/CONTRACT.md#the-app-file), such as `${need_db:=db.invalid}` with a default; a chart app gets them from the env's `values`. Optional: `risky`, and `resources`, which caps all its pods together.
2. Put its objects in `myapp/deploy/`, plain manifests or a kustomization, with no `metadata.namespace`. Or ship no `deploy/` and name an upstream chart, which core installs as it is:

   ```yaml
   spec:
     chart:
       url: oci://registry.example/charts/myapp
       version: 1.2.3
       values: {}        # the chart's values, set so its output meets admission
   ```

   Either way, the objects meet admission ([the contract's table](../core/feature/app-hosting/CONTRACT.md#what-admission-holds)): Pod Security `restricted`, each container's memory request equal to its limit, PVCs only the declared volumes, Services ClusterIP only, and no `priorityClassName`.
3. Check it from your apps repository: `mise -C <core> exec -- <core>/.venv/bin/python -m jarvis.apps.check "$PWD/myapp"`, where `<core>` is the folder jarvis keeps for the env's core, `~/.cache/jarvis/core/<tag>-<commit>`. CI can run the same check, `uses: gordoncooper/jarvis/.github/actions/app-check@<tag>`, at that core tag. It holds `app.yaml` to its schema and the objects to admission; a misspelt field, or a web entry with no such Service, shows only in the cluster.
4. Release it as the tag `myapp/v0.1.0`. An env runs a tag, never a branch.

## Turn it on in an env

In the instance repository (`<env>` is the env's name):

1. List `app-hosting` under `features` in `envs/<env>/values/switches.yaml`, once per env.
2. Add the app to `envs/<env>/values/apps.yaml`, with what it asks for granted ([every key](reference.md)):

   ```yaml
   repository: https://github.com/<owner>/<apps repository>   # your apps repository
   apps:
     mydb:
       version: v2.0.0                # serves named port sql
     myapp:
       version: v0.1.0
       grants:
         - internet
         - lan-port mqtt 1883         # named port mqtt on the LAN at 1883
         - provide db mydb:sql        # need db from mydb's named port sql
   ```

   Every grant matches an ask in the app's file at its tag, and `jarvis validate` fails a risky ask with no grant; an internet, LAN or need ask with none warns and stays closed. A provide reaches only the providing app's named port, and the provider needs no grant. A need can come from the LAN instead, one line per port, `provide db 192.168.1.20/32 5432/TCP`, inside the env's `lan_cidrs`, which `lan-all` needs too.
3. `jarvis secrets --env <env>` if the app keeps a `backup: true` volume ([Its backups](#its-backups)), then `jarvis render --env <env>` and `jarvis validate`, and commit and push. `jarvis up --env <env>` then waits for the app and checks it.

A new release is a new tag, which the env runs once the entry's `version` moves.

## Its backups

A `backup: true` volume is backed up with the app's own credential while its entry's `backups` is on (the default): `jarvis secrets` mints it, sealed under `secrets/app-myapp/`, and `jarvis validate` fails until it is. CI can't mint it, so the first release that adds such a volume brings a Renovate PR that stays red until you run `jarvis secrets` and push. A claim made before its credential was registered: `kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml annotate pvc -n app-myapp <pvc> backup-credential=registered --overwrite`, with the claim's name for `<pvc>`.

## Turn it off

1. Take its entry out of `values/apps.yaml`, render, commit and push. Flux stops the app and keeps its namespace and volumes.
2. Once Flux has pruned its App, `jarvis app remove myapp --env <env>` deletes what Flux kept, volumes included, never its backups. It refuses without a fresh backup of each backed-up volume, unless `--force`, so run it soon: about two backup intervals after the app goes, its last backup counts as stale.

### Retire an app

To keep its data, back up each volume first ([Back up a volume now](backups.md#back-up-a-volume-now)), then turn it off as above, deleting `secrets/app-myapp/` with its entry. Git history keeps the credential, which reopens the repositories if the app comes back. Once the data isn't needed, remove `<backup_path>/restic/ns-app-myapp` (the env's `backup_path`) as root on the backup node; until then `restic-check` fails it.

## Limits

- A volume lives on the node that made it, so the app stays there.
- Web names answer on the LAN only, and web entries are plain HTTP to the app.
- Pods don't get the env's CA: reach another app through a need, not its web name.
- No GPU, no NAS share as a volume (reach a NAS's API as a LAN device), and no sealed secrets of the app's own (chart `values` are plaintext): two apps trust the path a `provide` opens, not a password.
- An app runs once per env.
- What the network policies can't hold: [the contract's Limits](../core/feature/app-hosting/CONTRACT.md#limits).
