# Nodes

What a node needs, a cluster's shapes, a GPU node, adding and removing a node, a data disk, and your own storage class. What each role does: [concepts](concepts.md#nodes-and-roles).

## What a node needs

- **amd64.** `jarvis site` refuses any other architecture.
- **Ubuntu Server** at a release in `ubuntu_releases` (`infra/ansible/group_vars/all.yml`; `jarvis site` warns of any other), with the OpenSSH server and a login that can `sudo`.
- **Security updates on:** Ubuntu Server's `unattended-upgrades` installs them daily and doesn't reboot. Core leaves its settings to you; a node without it gets them only from `jarvis node update`.
- **One network interface up:** k3s registers the default route's address and carries pod traffic between nodes on it.
- **A fixed address,** by a DHCP reservation or a static one: k3s breaks when a node's address changes.
- **A name that resolves,** its inventory host name: each node's on the controller, and the control plane's on every other node. A controller that is the only node may resolve its own to loopback.
- **Ports:** 8472/udp and 10250/tcp between nodes, 6443/tcp from agents to the control plane, and out to NTP on 123/udp, plus 4460/tcp for NTS (`chrony_nts: false` where that's blocked). The controller's and the LAN's ports are in [deploy.md](deploy.md#prerequisites).
- **A trusted network:** core sets up no host firewall. Besides the ports above, a node's own address answers on etcd's 2379 and 2380 (the control plane), every LoadBalancer's port (an edge node) and NodePorts, 30000 to 32767 (every node). A node with a public address needs a firewall between all of them and the internet.

## Shapes

A shape is the `--node` flags you give `jarvis init` or `jarvis env add`, one per node: `<host>:<role>,<role>`, with each role as many times as [concepts](concepts.md#nodes-and-roles) says.

**One node with every role,** the minimum and the [Quickstart](quickstart.md)'s. A lone `--node` gets every role but `gpu`:

```bash
--node node1.home.lan
```

**A control plane with workers.** The control plane runs the cluster and keeps the backups; the other nodes run the apps and serve the LAN. Give one `workers,edge` flag per node:

```bash
--node node1.home.lan:control_plane,backup --node node2.home.lan:workers,edge
```

**Backups on their own node,** so a lost control plane doesn't take them along:

```bash
--node node1.home.lan:control_plane --node node2.home.lan:backup --node node3.home.lan:workers,edge
```

Every edge node answers for the env's names, so `*.home.lan` should resolve to each. While one reboots: [operations.md](operations.md#while-a-node-reboots).

Run `jarvis node prep` once for each node before the first `jarvis up`.

## A GPU node

A node with an NVIDIA card takes the `gpu` role, alone or beside others: `--node node4.home.lan:gpu` keeps it for GPU apps and the pods its roles need, and `node4.home.lan:workers,gpu` runs other pods too. With feature `gpu` listed, `jarvis up` installs the driver, says `REBOOT PENDING` and ends with two FAILs, `GPUs` and `core workloads available` on the GPU plugin, since the driver loads only at the next boot; `jarvis node update` gives that reboot, and `jarvis verify` then lists each card. The node's driver and kernel move only with `jarvis node update` ([GPUs](../core/feature/gpu/CONTRACT.md)).

## Add a node

1. Add it to `envs/<env>/inventory/hosts.yml`, where `<env>` is the env's name, with its roles:

   ```yaml
   all:
     hosts:
       node4.home.lan:
         node_roles: [workers, edge]
   ```

2. `jarvis node prep node4.home.lan --env <env> --login-user <user>`, where `<user>` is the node's login that can `sudo`. It makes the env's Ansible user (`ssh_user`) on the node if that's another user.
3. Commit and push, then `jarvis up --env <env>`, which joins and labels the node. No `jarvis render` is needed.

## Remove a node

For any node but the env's control plane, backup node and only edge node, `<host>` being its inventory name:

1. If it has the `gpu` role, take the role off and run `jarvis up --env <env>`, so its driver and holds come off. A node whose only role is `gpu` takes `workers` for that run.
2. [Back up](backups.md#back-up-a-volume-now) each volume on it.
3. `kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml drain <host> --ignore-daemonsets --delete-emptydir-data --timeout=300s`, then `kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml delete node <host>`. A drain that times out names the pod a PodDisruptionBudget holds: delete it, and drain again.
4. On the node, run k3s's uninstall script as [Start over](operations.md#start-over)'s step 1 does.
5. For each namespace with a claim on it, `jarvis restore --env <env> --namespace <namespace> --node <node>`, with another node for `<node>`: it makes each claim that was on it again there and restores it from its latest backup, takes the namespace's unbound claims too, and leaves its other claims as they are. If it stops, run it again. A `backup: none` claim comes back empty, where its pod next runs.
6. Take it out of `inventory/hosts.yml`, commit and push. If it was an edge node, the env's names must now resolve to the other edge nodes.

### A dead node that isn't coming back

What its volumes got since their last backups is lost.

1. `kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml delete node <host>`, then steps 5 and 6 above.
2. Its old volumes stay `Released` in `kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml get pv`: `delete pv <pv>` each the same way. One that hangs waits for its driver on the dead node: `patch pv <pv> --type merge -p '{"metadata":{"finalizers":null}}'`.

## A data disk

Optional. Volumes and backups live under `/var/lib/jarvis`; to give them their own disk, mount it there by label. These commands erase the disk: check its `lsblk` line first.

```bash
ls /dev/disk/by-id/
lsblk -o NAME,SIZE,MODEL,SERIAL /dev/disk/by-id/<disk-id>
sudo mkfs.ext4 -L jarvis-data /dev/disk/by-id/<disk-id>
sudo mkdir -p /var/lib/jarvis
echo 'LABEL=jarvis-data /var/lib/jarvis ext4 defaults,nofail 0 2' | sudo tee -a /etc/fstab
sudo systemctl daemon-reload && sudo udevadm settle && sudo mount /var/lib/jarvis
findmnt /var/lib/jarvis
```

`<disk-id>` is a whole disk's name in that list, with no `-part<n>` at its end. Reusing a disk, unmount it and take its old line out of `/etc/fstab` first. If the disk doesn't mount, the node still boots, and k3s stays down rather than write to the OS disk, because `jarvis site` makes its unit require the mount. A replacement disk starts empty: on the backup node, keep k3s stopped until the repositories are back ([Data disk lost](backups.md#rebuild-a-dead-node)).

## Your own storage class

k3s's `local-path` is a folder on the pod's node, backed up as a live copy. Your own class can take new claims:

1. Install its CSI driver and a snapshot controller. Turn the driver chart's snapshot CRDs off: core ships them.
2. If it snapshots a whole volume at one moment, mark one VolumeSnapshotClass of its driver default (`snapshot.storage.kubernetes.io/is-default-class: "true"`), and its backups read snapshots, within the hour for claims already there.
3. Last, and only if every node that runs apps has the driver, mark its StorageClass default: elsewhere a claim never binds. The newest default wins, so `local-path` keeps its mark.

To move a namespace's backed-up claims onto it, [back up](backups.md#back-up-a-volume-now) every one, then delete them and their pods together: the restore takes them all. Flux makes each again, a chart app's once you run `flux --kubeconfig ~/.kube/jarvis-<env>.yaml reconcile helmrelease app-<name> -n flux-system --force`; then [restore the namespace](backups.md#restore-one-namespace). After a rebuild, install the driver and delete the claims so, with no backup first, before `jarvis restore --all`.

TopoLVM deletes a node's claims along with the node, unless its chart sets `controller.nodeFinalize.skipped: true`.
