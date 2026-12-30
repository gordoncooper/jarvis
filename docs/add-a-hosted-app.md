# Add a hosted app to an env

An env runs a hosted app from an apps repository at a tag, and grants what the app's file asks for. Writing the app: [Write a hosted app](write-a-hosted-app.md). The full rules: [app hosting's contract](../core/feature/app-hosting/CONTRACT.md).

## Turn it on in an env

In the instance repository (`<env>` is the env's name):

1. List `app-hosting` under `features` in `envs/<env>/values/switches.yaml`, once per env.
2. Add the app to `envs/<env>/values/apps.yaml` (make the file for the first), with what it asks for granted ([every key](reference.md)):

   ```yaml
   repository: https://github.com/<owner>/<apps repository>   # any public one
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

   Jarvis's own apps are at `https://github.com/gordoncooper/jarvis-apps`, where each folder's `VERSION` file holds its newest release, without the `v`.

   Every grant matches an ask in the app's file at its tag, and `jarvis validate` fails a risky or GPU ask with no grant; an internet, LAN or need ask with none warns and stays closed. A provide reaches only the providing app's named port, and the provider needs no grant. A need can come from the LAN instead, one line per port, `provide db 192.168.1.20/32 5432/TCP`, inside the env's `lan_cidrs`, which `lan-all` needs too.
3. `jarvis secrets mint --env <env>` if the app keeps a `backup: true` volume ([Its backups](#its-backups)), then `jarvis render --env <env>`, commit and push. `jarvis up --env <env>` waits until the app's objects apply, not its pods; `jarvis verify`'s `pod health` warns of one still not Ready after five minutes. Once Ready, the app answers at `https://myapp.apps.<dns suffix>`.

A new release is a new tag, live when the entry's `version` moves. Render pins the commit the tag names, so a tag moved later shows up as a `jarvis render --check` diff.

## Size it

An entry's `resources` caps the app's namespace, as ResourceQuota `env-quota`: its pods' summed CPU requests and summed memory, a rollout's extra pod included. An app may use a node's idle CPU beyond it. A backup's mover doesn't count.

```yaml
    myapp:
      version: v0.1.0
      resources: {cpu: "2", memory: 8Gi}
```

Without it the cap is what the app's file asks, or 500m CPU and 512Mi. `jarvis validate` fails an app whose file asks for more with no `resources` in its entry, naming the line to add, and warns of an entry below the app's ask.

## A GPU

With feature `gpu` on and a [GPU node](nodes.md#a-gpu-node), the grant `gpu [<n>G] [<node>]` gives the app one card of at least `<n>G` (never below its file's own floor), on node `<node>`, its inventory name, when named: `gpu 16G node1.home.lan`. `jarvis validate` fails a node that isn't in the inventory, and warns of one without the `gpu` role. Hosted apps don't preempt one another for a card, so an app keeps its node's card only where every `gpu` grant names a node; `jarvis verify` warns while another namespace holds it.

## Copies

An entry named `myapp-<suffix>` with `app: myapp` runs another copy of the app, at its own `version`, with its own namespace, web names, grants, size, backups and `app remove`:

```yaml
    myapp-big:
      app: myapp
      version: v0.1.0
      resources: {cpu: "6", memory: 12Gi}
      grants: [gpu 16G node3.home.lan]
```

One Renovate pull request moves every copy of an app. Renaming an entry into a copy makes a new app, whose volumes start empty.

## Chart values

A chart app's entry may set `values`, merged over the app's own; a `deploy/` app takes none. They read the same variables as the app ([the app file](../core/feature/app-hosting/CONTRACT.md#the-app-file)), such as `${need_db}`, which render fills. They sit in Git as plain text, so a password goes in [its credentials](#its-credentials).

## Its credentials

A password or token its pods read is a Secret the env seals into its namespace. Write a mode `0600` manifest outside the repo with `metadata.namespace: app-myapp`, then `jarvis secrets encrypt --env <env> --folder app-myapp --name <name> <manifest>`, delete the manifest, render, commit and push; `jarvis validate` fails one sealed for another namespace. To rotate it, seal it again with `--force`, push, and restart the pods that read it.

## Its backups

A `backup: true` volume is backed up with the app's own credential while its entry's `backups` is on (the default): `jarvis secrets mint` makes it, sealed under `secrets/app-myapp/`, and `jarvis validate` fails until it is. A release that adds one waits for it ([operations](operations.md#a-renovate-pr-that-stays-red)). A claim made before its credential was registered: `kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml annotate pvc -n app-myapp <pvc> backup-credential=registered --overwrite`.

On k3s's `local-path`, a volume lives on the node that made it, so the app stays there. Once that node is [deleted from the cluster](nodes.md#a-dead-node-that-isnt-coming-back), [`jarvis restore --node`](backups.md#restore-one-namespace) makes the claim again on another and restores it.

### Replace its backup credential

The new one opens none of the app's old backups.

1. Delete `envs/<env>/secrets/app-myapp/backups-restic-app-myapp.sops.yaml`, run `jarvis secrets mint --env <env> --new-restic-password`, commit, push, and `jarvis up --env <env>`.
2. Restart the rest-server and touch each backed-up claim, since neither follows the credential alone:

   ```bash
   kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml -n platform-backups rollout restart deployment restic-apps
   kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml -n app-myapp annotate pvc <pvc> backup-credential=<any new value> --overwrite
   ```

3. As root on the backup node, move `<backup_path>/restic/ns-app-myapp` (the env's `backup_path`) out of `restic/`. On the off-host target, move `ns-app-myapp` aside too.

Done: [a backup](backups.md#back-up-a-volume-now) prints a time.

## Turn it off

1. Take its entry out of `values/apps.yaml`, and out of `secrets/app-myapp/` every file but `backups-restic-app-myapp.sops.yaml`, which opens its backups. Then render, commit and push. Flux stops the app and keeps its namespace and volumes.
2. Once Flux has pruned its App, `jarvis app remove myapp --env <env>` (a copy by its own name) deletes what Flux kept, volumes included, never its backups. It refuses without a fresh backup of each backed-up volume, unless `--force`, so run it soon: about two backup intervals after the app goes, its last backup counts as stale.

### Retire an app

[Back up](backups.md#back-up-a-volume-now) each volume, then turn the app off as above. Then choose:

- **Keep its backups:** keep that credential. `restic-check` and the off-host copy go on reading them, and once the env lists the app again, `jarvis restore --env <env> --namespace app-myapp --as-of <time>`, with a time from before it came back, restores its data.
- **Drop them:** delete the credential's file, render, commit and push, then run `jarvis app remove myapp --env <env>` again, which deletes its Secret. As root on the backup node, remove `<backup_path>/restic/ns-app-myapp`, and `ns-app-myapp` on the off-host target. With only the credential deleted, `restic-check` fails on the folder.
