# CONTRACT: GPUs

NVIDIA's driver on each host with the `gpu` role, and NVIDIA's DRA driver offering its cards to pods. A feature: `gpu` under `features`.

## Offers

| What | Detail |
| --- | --- |
| The driver | NVIDIA's open driver, from Ubuntu's archive, on each `gpu` host with a `-generic` kernel (`host.yml`). It loads at the host's next boot |
| When it moves | Once installed, the driver and the kernel move only with `jarvis node update`, which gives the reboot they need, but for a release that changes the driver's branch (Limits); `jarvis node apply` names the updates waiting |
| DeviceClass `gpu.nvidia.com` | One whole GPU. Each card is a device with capacity `memory`, in a ResourceSlice pool named for its node |

## Expects

| What | From |
| --- | --- |
| An NVIDIA GPU in each `gpu` host; `jarvis node apply` warns of one without. The driver there is core's: a hand-installed one of the same branch is held and, once the feature or the host's role is off, purged | the env's owner |
| A `-generic` kernel from Ubuntu's archive, with its `restricted` component; on another flavour, `jarvis node apply` warns and installs nothing | the host |

## Health

| Check | Pass |
| --- | --- |
| `jarvis verify` | `GPUs`: on each `gpu` node in the inventory, the plugin's pod is Ready and its ResourceSlices list a GPU, each named with its memory and driver |

## Limits

- The driver's branch is core's: a release may move it, and that release's `jarvis up` then installs the new one.
- Of what NVIDIA's chart brings, core promises that DeviceClass alone, not the extended resource `nvidia.com/gpu`, `mig.nvidia.com` or `vfio.gpu.nvidia.com`. A hosted app's `nvidia.com/gpu: 1` is [app hosting's](../app-hosting/CONTRACT.md#the-app-file), and stays. NVIDIA's container toolkit and compute domains aren't installed.

## Turn it on

1. Give each GPU host the `gpu` role in `inventory/hosts.yml`, add `gpu` to `features`, render, commit and push.
2. `jarvis up`: each `gpu` host gets the driver and `REBOOT PENDING`, and `up` ends with two FAILs until step 3's reboot: `GPUs`, and `core workloads available` on the plugin's DaemonSet.
3. `jarvis node update`: each reboots into it. One that is this controller reboots a minute after the run or, among other nodes, is left for you to reboot. `jarvis verify` then lists every card.

## Turn it off

Take `gpu` out of `features`, or a host's `gpu` role, then render, commit, push and `jarvis up`. With the feature off, nothing of it stays on the cluster; either way, the host lifts the holds, purges the driver and deletes `/etc/jarvis/holds`; the driver stays loaded until the host's next reboot. Its kernel metapackages stay, unheld, and the driver's dependencies (its firmware among them) stay for `apt autoremove`.
