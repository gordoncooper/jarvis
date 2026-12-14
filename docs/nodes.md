# Nodes

What a node needs before `jarvis node prep`, which Jarvis can't do for it: the firmware, the install, the disks and the network. [deploy.md](deploy.md) takes it from there. Each line here is something core relies on, or something that has bitten a node.

## Hardware

- **amd64.** `site.yml`'s opening play refuses any other architecture before it changes a node. The controller may be amd64 or arm64.
- **What's proven:** CI's 4-CPU, 16 GB runners. e2e runs core, every feature and the example apps on three k3s nodes sharing one runner, and core alone on one; the quickstart runs core and App DNS on one. Less is untested.
- **One wired network interface,** up. k3s registers the address of the default route's interface (core sets no `node-ip`), and pod traffic between nodes uses it, so a second link up (Wi-Fi beside Ethernet) can register the wrong one.
- **GPUs:** NVIDIA only, on a host with the `gpu` role; `site.yml` warns of a `gpu` host with no NVIDIA device. Their drivers wait for the GPU feature. A node with a discrete GPU may show its firmware and GRUB on the GPU's video output, not the board's: keep a screen for it.

## Firmware

- **Power on after power loss,** so a node comes back by itself after a power cut. Nodes never reboot on their own otherwise.
- **Boot order:** Ubuntu's entry first, network boot last or off. Keep another OS on the disk only if the node never boots it while in a cluster: a Windows update can put its own boot manager first, and the next reboot takes the node out of the cluster. After any firmware change, `efibootmgr` shows `BootCurrent` equal to the first entry of `BootOrder`.
- **No sleep:** turn off any suspend or sleep setting in the firmware.

## Install

- **Ubuntu Server LTS, the minimized install,** a release in `ubuntu_releases` (`infra/ansible/group_vars/all.yml`, 26.04 today; `site.yml` warns of any other), with the OpenSSH server and one user who can `sudo`. `jarvis node prep` takes it from there: key login, passwordless `sudo`, `python3`, the hostname.
- **No LVM, or a root volume that fills it:** Ubuntu's guided LVM layout leaves part of the volume group unallocated. Grow the root volume (`sudo lvextend -r -l +100%FREE /dev/ubuntu-vg/ubuntu-lv`), or install without LVM.
- **No swap:** the kubelet evicts pods once free memory falls under `node_memory_reserve_percent`, and memory swapped out hides that. The installer makes `/swap.img`: `sudo swapoff -a`, delete it, and remove its line from `/etc/fstab`.
- **No sleep:** `sudo systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target`.
- **No crash-kernel reservation:** the minimized install still adds `kdump-tools`, which keeps memory from the node (512 MiB of 32 GiB). `sudo apt purge kdump-tools kexec-tools`, then `sudo update-grub` and a reboot; `/proc/cmdline` then has no `crashkernel=`.
- **The hardware clock in UTC:** `timedatectl` shows `RTC in local TZ: no` (`sudo timedatectl set-local-rtc 0`). Core's chrony keeps the system clock.

## Network

- **A fixed address,** by a DHCP reservation on the router or a static one. `jarvis node prep` warns when DHCP set it: k3s breaks when a node's address changes.
- **Host names:** each node's name resolves from the controller and from every node (`inventory/hosts.yml` holds names, never addresses).
- **Ports:** nodes reach each other on 8472/udp (flannel's VXLAN) and 10250/tcp (the kubelet), and agents reach the control plane on 6443/tcp. Core sets up no host firewall. The rest: [deploy.md](deploy.md#prerequisites).
- **Time:** the nodes reach NTP on 123/udp, and with NTS on (`chrony_nts`, the default) on 4460/tcp too. A network that blocks NTS needs `chrony_nts: false`.
- **The env's names:** with App DNS on, the router forwards the env's `dns_suffix` to every `edge` node, so names keep resolving while one reboots ([App DNS](../core/feature/app-dns/CONTRACT.md)). Without it, a wildcard record for `*.<dns_suffix>` at the edge nodes' addresses.

## Disks

- **The OS disk** holds the OS, k3s (`/var/lib/rancher/k3s`, etcd on the control plane) and, unless a data disk is mounted there, `/var/lib/jarvis`: the volumes (`local_path_data`) and the backups (`backup_path`).
- **A data disk,** optional, is mounted at `/var/lib/jarvis` by its label ([below](#a-data-disk)). Core never partitions, formats or mounts a disk. k3s's unit needs the mounts that hold `local_path_data` and `backup_path` (`RequiresMountsFor=`), so if the data disk doesn't mount, the node still boots, and k3s stays down instead of writing to the OS disk.
- **The backup node** keeps every volume's restic repository under `backup_path`. On one disk, volumes and their backups share it, and the off-host copy (feature `offsite-backup-copy`) is the only guard against losing that disk: give backups their own disk, or their own node, where you can.
- **More disks** are combined with LVM or mdraid into one filesystem before it is mounted at `/var/lib/jarvis`: Jarvis sees one path.

### A data disk

On the node, as the login user. `<disk-id>` is the whole disk's link under `/dev/disk/by-id/`: the `<bus>-<model>_<serial>` one with no `-part` suffix (an NVMe also has `…_1` and `nvme-eui.…` links to the same disk). `wipefs` and `mkfs.ext4` erase it: check the `lsblk` line first.

```bash
ls -l /dev/disk/by-id/
lsblk -o NAME,SIZE,MODEL,SERIAL,MOUNTPOINT /dev/disk/by-id/<disk-id>
sudo wipefs -a /dev/disk/by-id/<disk-id>
sudo blockdev --rereadpt /dev/disk/by-id/<disk-id>
sudo mkfs.ext4 -L jarvis-data /dev/disk/by-id/<disk-id>
sudo mkdir -p /var/lib/jarvis
printf '%s\n' 'LABEL=jarvis-data /var/lib/jarvis ext4 defaults,nofail 0 2' | sudo tee -a /etc/fstab
sudo systemctl daemon-reload
sudo udevadm settle
sudo mount /var/lib/jarvis
findmnt /var/lib/jarvis
```

`wipefs -a` clears an old partition table, which `mkfs.ext4` would otherwise ask about, and `blockdev --rereadpt` drops the kernel's stale partitions. `udevadm settle` waits for the label's link: without it, a `nofail` mount right after `mkfs` can exit 0 and mount nothing. The label keeps the mount right when disk names swap between boots. `findmnt` prints the mount; if it prints nothing, the disk isn't mounted. A disk that replaces a lost one starts empty: on the backup node, follow [Data disk lost](backups.md#rebuild-a-dead-node) before `jarvis site`.

## Three nodes

A control plane that keeps the backups, and two nodes that run the apps and serve the LAN:

```bash
jarvis init my-clusters --env home --domain home.lan --repo-url "$REPO_URL" \
  --node node1.home.lan:control_plane,backup --node node2.home.lan:workers,edge --node node3.home.lan:workers,edge
```

`envs/home/inventory/hosts.yml` then reads:

```yaml
# Host names only; each must resolve from the controller and every node.
all:
  hosts:
    node1.home.lan:
      node_roles: [control_plane, backup]
    node2.home.lan:
      node_roles: [workers, edge]
    node3.home.lan:
      node_roles: [workers, edge]
```

- Each host's data disk, if it has one, is mounted on that host, as above.
- `jarvis node prep <host> --login-user <user>` on every host, then `jarvis up`.
- A host with neither `workers` nor `edge` gets the taint `node-role.jarvis.io/dedicated=true:NoSchedule`, so only core's backup workloads run there, which tolerate it. Apps and their volumes land on node2 and node3, and the LoadBalancers (Traefik, App DNS, an app's LAN ports) answer at both their addresses.
- With App DNS on, the router forwards `home.lan` to both node2 and node3.
- One host has `control_plane`: a high-availability control plane isn't supported yet, so its reboot is an API outage ([what to expect](operations.md#while-a-node-reboots)).
