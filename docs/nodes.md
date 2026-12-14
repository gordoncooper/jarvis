# Nodes

A node, ready for [`jarvis node prep`](deploy.md#prepare-a-node).

## What a node needs

- **amd64.** `jarvis site` refuses any other architecture; the controller may be arm64.
- **Ubuntu Server** at a release in `ubuntu_releases` (`infra/ansible/group_vars/all.yml`; `jarvis site` warns of any other), with the OpenSSH server and a login that can `sudo`.
- **One network interface up:** k3s registers the default route's address and carries pod traffic between nodes on it.
- **A fixed address,** by a DHCP reservation or a static one: k3s breaks when a node's address changes.
- **Names that resolve:** each inventory host name, from the controller and from every node.
- **Ports:** 8472/udp and 10250/tcp between nodes, 6443/tcp from agents to the control plane, and out to NTP on 123/udp, plus 4460/tcp for NTS (`chrony_nts: false` where that's blocked). Core sets up no host firewall; the controller's and the LAN's ports are in [deploy.md](deploy.md#prerequisites).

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

If the disk doesn't mount, the node still boots, and k3s stays down rather than write to the OS disk. A replacement disk starts empty: on the backup node, follow [Data disk lost](backups.md#rebuild-a-dead-node) before `jarvis site`.

## Three nodes

A control plane that keeps the backups, and two nodes that run the apps and serve the LAN:

```bash
jarvis init my-clusters --env home --domain home.lan --repo-url "$REPO_URL" \
  --node node1.home.lan:control_plane,backup --node node2.home.lan:workers,edge --node node3.home.lan:workers,edge
```

Then `jarvis node prep` each host, and `jarvis up`. Apps and their volumes run on node2 and node3, and the LAN's DNS points `home.lan` at both ([roles](concepts.md#nodes-and-roles)). The one control plane's reboot is an API outage ([while a node reboots](operations.md#while-a-node-reboots)).
