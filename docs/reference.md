# Reference: an env's values

Generated from the JSON Schemas in `schema/` and the features' folders by `python -m jarvis.schema.reference`; edit the schemas, not this page.
Rules that span keys or files are in [schema/CONTRACT.md](../schema/CONTRACT.md), and `jarvis validate` checks them all.

## `values/cluster-vars.yaml`

An env's cluster values: values/cluster-vars.yaml. Rules that span fields (the CIDRs, known hosts, the time zone, paths) are checked by jarvis validate.

| Key | Required | Type | Default | Meaning |
| --- | --- | --- | --- | --- |
| `age_key_file` | yes | string |  | The working age key on the controller: Flux's sops-age is made from it, and the k3s tokens are read with it. Each env has its own: jarvis init and jarvis env add write the path they used. SOPS_AGE_KEY_FILE overrides it for every env, so unset it when you work on another env. |
| `backup_check_schedule` | no | string | `30 6 * * 3` | Five-field cron for the weekly restic repository check (CronJob platform-backups/restic-check), in time_zone. The check takes no lock, so it never blocks a backup; a prune at the same time can fail one run, and the Job retries. |
| `backup_path` | yes | string |  | Absolute path on the backup node: etcd snapshots under backup_path/etcd-snapshots, and one restic repository per PVC under backup_path/restic/ns-&lt;namespace&gt;/pvc-&lt;pvc&gt;. |
| `backup_retention_daily` | yes | integer |  | Daily snapshots restic keeps, per PVC. |
| `backup_retention_monthly` | yes | integer |  | Monthly snapshots restic keeps, per PVC. |
| `backup_retention_weekly` | yes | integer |  | Weekly snapshots restic keeps, per PVC. |
| `backup_schedule` | yes | string |  | Five-field cron for each PVC's backup (its VolSync ReplicationSource), in time_zone. |
| `chrony_nts` | no | boolean | `true` | Whether chrony asks the pools for NTS, over 4460/tcp. false where that is blocked, or for a pool or LAN time source that does not speak it. Host-only (Ansible). |
| `core_git_ref` | yes | string |  | The core release the env runs: refs/tags/&lt;tag&gt;. Every jarvis command runs that release; for a branch the env follows, its tip, with a warning. |
| `core_git_repo_url` | yes | string |  | The public core repository, Flux's core source. https, read with no credential, with no trailing slash. |
| `dns_suffix` | yes | string |  | The env's internal DNS zone: services are &lt;name&gt;.&lt;dns_suffix&gt;, hosted apps &lt;app&gt;.apps.&lt;dns_suffix&gt;. A lowercase DNS name of two or more labels (the env's CA is constrained to it, so it never covers a whole top-level name), and not under .local, which most clients resolve over mDNS without asking the LAN's DNS. |
| `flux_git_ref` | yes | string |  | The root source's Git ref, e.g. refs/heads/main: the branch the env follows, unless flux_git_try_ref is set. |
| `flux_git_repo_url` | yes | string |  | The env repository, Flux's root source. https:// with no userinfo, query or fragment, or ssh://&lt;user&gt;@&lt;host&gt;/&lt;owner&gt;/&lt;repo&gt;, read with the sealed deploy key. |
| `flux_git_try_ref` | no | string |  | A work branch's ref, refs/heads/&lt;branch&gt;, that the root source follows in place of flux_git_ref while it is set, to try changes on the env before merging them. jarvis up switches the env onto it and, once it is deleted, back; while the env follows it, describe names it and verify warns. Delete it before the branch is merged. |
| `flux_known_hosts` | no | string | `github.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl` | SSH known_hosts lines Flux trusts for an ssh:// root; the root's host must be among them. The default is GitHub's published key (api.github.com/meta), which serves only github.com. Host-only (Ansible). |
| `jarvis_env` | yes | string |  | The env's name, a DNS label: its folder under envs/, the /etc/jarvis/env marker on its nodes, and the name its guards check. |
| `k3s_kubelet_eviction_hard` | yes | string |  | kubelet eviction-hard: entries such as memory.available&lt;500Mi, comma-separated, each threshold a Kubernetes quantity (500Mi) or a percent (10%). Its memory.available is raised to node_memory_reserve_percent when that is larger. A host may override it. |
| `k3s_kubelet_kube_reserved` | yes | string |  | kubelet kube-reserved, without the kube-reserved= prefix. A host may override it. |
| `k3s_kubelet_system_reserved` | yes | string |  | kubelet system-reserved, without the system-reserved= prefix. A host may override it. |
| `k3s_sha256` | no; yes with k3s_version | string |  | SHA-256 of that release's amd64 k3s binary, checked on install. |
| `k3s_version` | no; yes with k3s_sha256 | string |  | A k3s release in place of core's (v&lt;major&gt;.&lt;minor&gt;.&lt;patch&gt;+k3s&lt;n&gt;). Set with k3s_sha256, or neither. |
| `local_path_data` | yes | string |  | Where the k3s local-path provisioner keeps volumes: an absolute path. |
| `node_memory_reserve_percent` | no | integer | `10` | The share of every node's memory no pod is scheduled into (0 to 50): the kubelet's memory.available hard eviction threshold. Under it, pods over their requests are evicted first, by priority, before the kernel's OOM killer acts. 0 leaves eviction-hard as written. Host-only (Ansible). |
| `ntp_pools` | yes | array |  | Chrony pool hostnames for the nodes, one pool line each. Each must speak NTS while chrony_nts is on: 1.ntp.ubuntu.com to 4.ntp.ubuntu.com do, ntp.ubuntu.com does not. |
| `pod_cidr` | yes | string |  | The pod network, set once per env. |
| `service_cidr` | yes | string |  | The service network, set once per env. |
| `ssh_user` | no | string | `ubuntu` | The user Ansible logs in to the nodes as; tasks run as root through sudo. jarvis init writes the one it is given or asked for. A host's own ssh_user overrides it. |
| `time_zone` | yes | string |  | IANA time zone for the nodes and for every schedule (VolSync, the restic check). Unknown names fail. |

## `values/switches.yaml`

What an env turns on, by name only. jarvis validate also checks each feature name against core. Hosted apps are listed in values/apps.yaml.

| Key | Required | Type | Default | Meaning |
| --- | --- | --- | --- | --- |
| `features` | no | array |  | Core features this env turns on, by name: a folder under core/feature/. Off until listed. |

## `inventory/hosts.yml: each host under all.hosts`

An env's hosts and their roles. jarvis validate also checks one control_plane and one backup host, and at least one edge host.

| Key | Required | Type | Default | Meaning |
| --- | --- | --- | --- | --- |
| `k3s_kubelet_eviction_hard` | no | string |  | This host's kubelet eviction-hard, in place of the env's. The env's node memory reserve still applies. |
| `k3s_kubelet_kube_reserved` | no | string |  | This host's kubelet kube-reserved, in place of the env's. |
| `k3s_kubelet_system_reserved` | no | string |  | This host's kubelet system-reserved, in place of the env's. |
| `node_roles` | yes | array of `backup`, `control_plane`, `edge`, `gpu`, `workers` |  | The host's roles. Across hosts: exactly one control_plane, exactly one backup, at least one edge. A host may hold several, and no role implies another. |
| `ssh_user` | no | string |  | The user Ansible logs in to this host as, in place of the env's ssh_user. |

## `values/alerts.yaml`

The alerts feature's settings, read while switches.yaml lists alerts. The file is optional: with none, every key takes its default.

| Key | Required | Type | Default | Meaning |
| --- | --- | --- | --- | --- |
| `alerts_provider` | no | string | `generic` | The type of the Flux Provider the alerts feature posts to, such as discord, slack, msteams or googlechat; its whole target is the address in the sealed alerts-notify Secret. generic posts each event as JSON. Flux's Provider CRD lists the types. |

## `values/apps.yaml`

App hosting's settings and the hosted apps an env runs, read while switches.yaml lists app-hosting. While it is off, apps is empty. jarvis validate also checks each app at its pinned tag against core's app rules, and each grant against the app list.

| Key | Required | Type | Default | Meaning |
| --- | --- | --- | --- | --- |
| `apps` | no | object |  | The hosted apps the env runs, one entry each, keyed by the app's folder name in the repository, or by a copy's name, &lt;app&gt;-&lt;suffix&gt;, with app naming the folder. Listing an app turns it on and grants it nothing. |
| `lan_cidrs` | no; yes when apps grants lan-all, or provides a need from a LAN address | array |  | The LAN's ranges: IPv4 CIDRs inside RFC 1918, clear of pod_cidr and service_cidr. Hosted apps' internet egress excludes them; lan-all opens them, and a need provided from a LAN address sits inside them. Not published to the cluster; the render writes each app's allows from them. |
| `repository` | no; yes when apps lists an app | string |  | The hosted apps repository, https, read with no credential. Anyone's: the example apps' (jarvis/kit/examples-apps.yaml), or your own. |

## `values/apps.yaml: each entry under apps`

| Key | Required | Type | Default | Meaning |
| --- | --- | --- | --- | --- |
| `app` | no | string |  | The folder in the apps repository this entry runs, when the entry is a copy: its key is then &lt;app&gt;-&lt;suffix&gt;, the copy's namespace, web names and backups its own. Default: the key. |
| `backups` | no | boolean | `true` | Whether the app's backup: true volumes are backed up. On, jarvis secrets mints the app's own credential and validate requires it, once the app keeps such a volume. Off, none is sealed and nothing reports the volumes. |
| `grants` | no | array |  | What the env opens for the app, one item per line, each matching an ask in the app's file at its tag: privileged, root, host-network, host-path (its risky field), internet (egress.internet), lan-all (egress.lan), gpu [&lt;n&gt;G] [&lt;node&gt;] (one line: one GPU, its gpu: at least n G of memory, at or above the app's own floor, and on that inventory node if named), lan-port &lt;named port&gt; &lt;number&gt; (a network.ports name, on the LAN at that number), provide &lt;need&gt; &lt;app or feature&gt;:&lt;named port&gt; or provide &lt;need&gt; &lt;cidr&gt; &lt;port&gt;/&lt;TCP\|UDP&gt; (a network.needs name, from inside the cluster or from a LAN address; a line per port). jarvis validate fails a grant the file does not ask for, and a risky or GPU ask with no grant. |
| `resources` | no | object |  | The cap on the app's namespace: its summed CPU and memory requests, and its summed limits, a rollout's extra pod and a backup's mover included. Default: the app file's resources, or 500m CPU and 512Mi; an app whose file asks for more needs this line. |
| `values` | no | object |  | Values for the app's chart, laid over the app file's own; only for an app whose file names a chart. They read the app's variables, which render fills, and jarvis validate renders the chart with them against core's app rules. |
| `version` | yes | string |  | The app's release: v&lt;x.y.z&gt;, the apps repository's tag &lt;app&gt;/v&lt;x.y.z&gt;. The env runs the commit that tag named when jarvis render read it, until this moves. |

## `values/cluster-read.yaml`

The cluster-read feature's settings, read while switches.yaml lists cluster-read. The file is optional: with none, every key takes its default.

| Key | Required | Type | Default | Meaning |
| --- | --- | --- | --- | --- |
| `lab` | no | object |  | Optional jarvis.lab/1 physical layout (devices and switch cabling) served at GET /lab for visualizers; omit for 404. |
| `metrics_interval_seconds` | no | integer | `15` | How often cluster-read polls kubelet /stats/summary across nodes for live telemetry and the 5-minute ring buffer, in seconds. |
| `poll_interval_seconds` | no | integer | `300` | How often cluster-read refreshes its cached Kubernetes object snapshot, in seconds. |
