# Nodes

What a node needs, a cluster's shapes, adding a node, and a data disk. What each role does: [concepts](concepts.md#nodes-and-roles).

## What a node needs

- **amd64.** `jarvis site` refuses any other architecture.
- **Ubuntu Server** at a release in `ubuntu_releases` (`infra/ansible/group_vars/all.yml`; `jarvis site` warns of any other), with the OpenSSH server and a login that can `sudo`.
- **One network interface up:** k3s registers the default route's address and carries pod traffic between nodes on it.
- **A fixed address,** by a DHCP reservation or a static one: k3s breaks when a node's address changes.
- **A name that resolves,** its inventory host name, from the controller and from every node.
- **Ports:** 8472/udp and 10250/tcp between nodes, 6443/tcp from agents to the control plane, and out to NTP on 123/udp, plus 4460/tcp for NTS (`chrony_nts: false` where that's blocked). Core sets up no host firewall; the controller's and the LAN's ports are in [deploy.md](deploy.md#prerequisites).

## Shapes

A shape is the `--node` flags you give `jarvis init` or `jarvis env add`, one per node: `<host>:<role>,<role>`. Across the nodes there is exactly one `control_plane` and one `backup`, and at least one `edge`.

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

A node with neither `workers` nor `edge` runs only the core pods its roles need. Every edge node answers for the env's names, so point `*.home.lan` (or, with App DNS, the forward of `home.lan`) at each. While one reboots: [operations.md](operations.md#while-a-node-reboots).

## Add a node

1. Add it to `envs/<env>/inventory/hosts.yml` with its roles:

   ```yaml
   all:
     hosts:
       node4.home.lan:
         node_roles: [workers, edge]
   ```

2. `jarvis node prep node4.home.lan --env <env> --login-user <user>`, where `<env>` is the env's name and `<user>` the node's login that can `sudo`.
3. Commit and push, then `jarvis up --env <env>`, which joins and labels the node.

## A data disk

Optional. Volumes and backups live under `/var/lib/jarvis`; to give them their own disk, mount it there by label. These commands erase the disk: check its `lsblk` line first.

```bash
lsblk -o NAME,SIZE,MODEL,SERIAL /dev/disk/by-id/<disk-id>
sudo wipefs -a /dev/disk/by-id/<disk-id>
sudo blockdev --rereadpt /dev/disk/by-id/<disk-id>
sudo mkfs.ext4 -L jarvis-data /dev/disk/by-id/<disk-id>
sudo mkdir -p /var/lib/jarvis
echo 'LABEL=jarvis-data /var/lib/jarvis ext4 defaults,nofail 0 2' | sudo tee -a /etc/fstab
sudo systemctl daemon-reload && sudo udevadm settle && sudo mount /var/lib/jarvis
findmnt /var/lib/jarvis
```

`<disk-id>` is the disk's name under `/dev/disk/by-id/`. If the disk doesn't mount, the node still boots, and k3s stays down rather than write to the OS disk. A replacement disk starts empty: on the backup node, keep k3s stopped until the repositories are back ([Data disk lost](backups.md#rebuild-a-dead-node)).
