# CONTRACT: GPUs

NVIDIA's driver on each host with the `gpu` role, and NVIDIA's DRA driver offering its cards to pods. A feature: `gpu` under `features`.

## Offers

| What | Detail |
| --- | --- |
| The driver | On each `gpu` host with a `-generic` kernel (`host.yml`): Ubuntu's prebuilt open modules for the flavour's newest kernel and NVIDIA's libraries, branch `580-server`, with no container toolkit. They load at the host's next boot |
| Holds | apt holds the driver's packages and the kernel's metapackages, named in `/etc/jarvis/holds`. `jarvis node update` lifts them for its upgrade and puts them back, so the driver and the kernel move only there, with its reboot; `jarvis node apply` names the held updates waiting |
| DeviceClass `gpu.nvidia.com` | The chart's: one whole GPU, also asked for as the extended resource `nvidia.com/gpu`. The chart's `mig.nvidia.com` and `vfio.gpu.nvidia.com` come with it |
| HelmRelease `flux-system/dra-driver-nvidia-gpu` | OCI chart `registry.k8s.io/dra-driver-nvidia/charts/dra-driver-nvidia-gpu`, its signature checked, and its image, both pinned by digest, in namespace `platform-gpu` (layer `feature`, Pod Security `privileged`). Its kubelet plugin runs on `gpu` nodes, `dedicated` ones included, and publishes each card as a device with capacity `memory`, in a ResourceSlice pool named for its node. Compute domains are off |
| `patches/` | Lets the plugin through core's `probes` and `resources` rules |

## Expects

| What | From |
| --- | --- |
| An NVIDIA GPU in each `gpu` host; `jarvis node apply` warns of one without. The driver there is core's: a hand-installed one of the same branch is held and, once the host is off, purged | the env's owner |
| A `-generic` kernel from Ubuntu's archive, with its `restricted` component; on another flavour, `jarvis node apply` warns and installs nothing | the host |

## Health

| Check | Pass |
| --- | --- |
| `jarvis verify` | `GPUs`: on each `gpu` node in the inventory, the plugin's pod is Ready and its ResourceSlices list a GPU, each named with its memory and driver |

## Turn it on

1. Give each GPU host the `gpu` role in `inventory/hosts.yml`, add `gpu` to `features`, render, commit and push.
2. `jarvis up`: each `gpu` host gets the driver and `REBOOT PENDING`, and `up` ends with two FAILs until step 3's reboot: `GPUs`, and `core workloads available` on the plugin's DaemonSet.
3. `jarvis node update`: each reboots into it, and `jarvis verify` lists every card.

## Turn it off

Take `gpu` out of `features`, or a host's `gpu` role, then render, commit, push and `jarvis up`. Everything on the cluster prunes, and each host lifts the holds, purges the driver and deletes `/etc/jarvis/holds`; the driver stays loaded until the host's next reboot. Its kernel metapackages stay, unheld, and the driver's dependencies (its firmware among them) stay for `apt autoremove`.
