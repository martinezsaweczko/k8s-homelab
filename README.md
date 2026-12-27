# K8s Homelab - Kubernetes & Ceph Ansible Automation

Automated installation and configuration of Kubernetes and Ceph clusters using Ansible with GitHub Secrets integration for secure credential management.

**Supports**: Fedora 38+, Ubuntu 20.04 LTS+, RHEL 8+

## Quick Start

1. **Clone the repository and configure inventory:**
   ```bash
   cp inventories/hosts.example.yml inventories/hosts.yml
   # Edit with your target hosts
   ```

2. **Set up Ansible vault for secrets:**
   ```bash
   ansible-vault create group_vars/all/vault.yml
   # Add your sensitive data (passwords, keys, etc.)
   ```

3. **Run the main playbook:**
   ```bash
   ansible-playbook playbooks/site.yml --vault-password-file .vault-pass
   ```

## Features

- ✅ Modular role-based architecture
- ✅ GitHub Secrets integration for secure credential management
- ✅ Separate Kubernetes and Ceph installation playbooks
- ✅ Environment-specific variables (group_vars, host_vars)
- ✅ **Multi-OS support**: Fedora, Ubuntu, RHEL
- ✅ CI/CD ready with GitHub Actions workflow

## Cluster Overview

Sketch of the running cluster (3 nodes): traffic enters through the Envoy gateways, matches an HTTPRoute, reaches a Service and lands on a pod. It also shows the MetalLB LoadBalancers, Ceph CSI storage, monitoring and platform namespaces.

![Cluster map](docs/cluster-map.svg)

> Snapshot taken from the live cluster on 2026-10-23. It is not generated automatically, so refresh it when workloads change.

## Documentation

See [SETUP.md](SETUP.md) for detailed setup and usage instructions.

## Directory Structure

- **playbooks/** - Main orchestration playbooks
- **roles/** - Reusable Ansible roles for different components
- **inventories/** - Host inventory configurations
- **group_vars/** - Group-level variables
- **host_vars/** - Host-specific variables

## GitHub Secrets Setup

For CI/CD pipelines, add these secrets in GitHub:

- `VAULT_PASSWORD` - Ansible vault password for encrypted variables
- `SSH_PRIVATE_KEY` - (Optional) SSH key for automation

See SETUP.md for detailed instructions.

## Requirements

- Ansible 2.9+
- Python 3.7+
- SSH access to target hosts
- **Fedora 38+, Ubuntu 20.04 LTS+, or RHEL 8+ on target hosts**
- `gh` CLI authenticated on your admin machine (for Flux CD bootstrap and GitHub token access)

## Running the playbooks (as executed on this cluster)

The `.env` file at the repo root holds the SSH credentials (`ssh_user`, `ssh_password`).
They are **not** read automatically by Ansible; they are passed as extra vars.
All commands run from the repo root and use the virtualenv in `.venv/`.

> One playbook run covers **all** servers at once: the inventory groups
> (`k8s_masters`, `ceph_monitors`, `ceph_osds`) map to the 3 nodes
> (k8s1/k8s2/k8s3.martinez-saweczko.es). Use `--limit` to target a single server.

```bash
cd /home/david/Externo/k8s-homelab
source .env   # loads ssh_user / ssh_password

# 1) Full installation on all 3 servers (bootstrap + common + MicroK8s + Ceph + CSI)
.venv/bin/ansible-playbook playbooks/site.yml \
  --vault-password-file .vault-pass \
  -e ansible_user=$ssh_user -e ansible_password=$ssh_password

# 2) (If needed) re-run only the Ceph OSD creation on all OSD nodes
.venv/bin/ansible-playbook playbooks/ceph.yml --tags ceph-osd \
  --vault-password-file .vault-pass \
  -e ansible_user=$ssh_user -e ansible_password=$ssh_password

# 3) (If needed) re-run the Ceph CSI setup including the end-to-end PVC test
.venv/bin/ansible-playbook playbooks/k8s-ceph-csi.yml \
  -e enable_ceph_csi_test=true \
  --vault-password-file .vault-pass \
  -e ansible_user=$ssh_user -e ansible_password=$ssh_password
```

Useful variations:

```bash
# Run on a single server only (inventory names: homelab1, homelab2, homelab3)
.venv/bin/ansible-playbook playbooks/site.yml --limit homelab2 \
  --vault-password-file .vault-pass \
  -e ansible_user=$ssh_user -e ansible_password=$ssh_password

# Check SSH connectivity to all nodes
.venv/bin/ansible all -m ping \
  --vault-password-file .vault-pass \
  -e ansible_user=$ssh_user -e ansible_password=$ssh_password

# Dry-run / syntax check
.venv/bin/ansible-playbook playbooks/site.yml --syntax-check \
  --vault-password-file .vault-pass
```

## Kubernetes administration & troubleshooting

All commands run on any of the 3 nodes as `root` (e.g. `ssh root@k8s1.martinez-saweczko.es`).
This cluster uses **MicroK8s**, so `kubectl` is a wrapper for `microk8s.kubectl`.

```bash
# Cluster / node status
microk8s status                       # MicroK8s + HA status (dqlite masters)
microk8s kubectl get nodes -o wide    # node list, IPs, versions
kubectl get nodes                     # same via the kubectl wrapper

# Workloads
kubectl get pods -A -o wide           # all pods on all namespaces
kubectl get sc                        # storage classes (ceph-csi-rbd, microk8s-hostpath)
kubectl get pvc -A                    # persistent volume claims
kubectl describe pod <pod> -n <ns>    # events (why is my pod pending?)
kubectl logs <pod> -n <ns> [-c <container>]

# Ceph CSI driver
kubectl get pods -n ceph-csi-rbd -o wide   # provisioner + nodeplugin pods
kubectl logs -n ceph-csi-rbd deploy/ceph-csi-rbd-provisioner -c csi-rbdplugin --tail=50

# Services / daemons (MicroK8s runs as snap services)
microk8s stop && microk8s start       # restart MicroK8s on one node (do it node by node!)
journalctl -u snap.microk8s.daemon-kubelite -f   # control-plane logs
microk8s inspect                      # full diagnostics report

# Kubeconfig for remote kubectl access
microk8s config                       # prints kubeconfig (also in ~/.kube/config)
```

**Note:** on multi-NIC nodes the kubelet IP is pinned via `--node-ip=` in
`/var/snap/microk8s/current/args/kubelet` and Calico autodetection via
`can-reach=` in `/var/snap/microk8s/current/args/cni-network/cni.yaml`.
Restart MicroK8s after changing them.

## Ceph administration & troubleshooting

Run on any node as `root` (the `ceph` CLI authenticates with
`/etc/ceph/ceph.client.admin.keyring` automatically).

```bash
# Overall health
ceph -s                               # cluster status summary
ceph health detail                    # details on any HEALTH_WARN
ceph df                               # capacity usage per pool

# Monitors / managers
ceph mon stat                         # monitor quorum status
ceph mon dump                         # monitor map (addresses)
ceph mgr stat                         # active/standby managers
ceph mgr module ls                    # enabled mgr modules

# OSDs
ceph osd tree                         # OSDs per host, up/in state, class, weight
ceph osd df                           # per-OSD usage
ceph-volume lvm list                  # OSDs on the local node (LVM layout)
systemctl status ceph-osd@0           # OSD daemon state (id from ceph-volume lvm list)
journalctl -u ceph-osd@0 -f           # OSD logs

# Pools / RBD
ceph osd pool ls detail               # pools (kubernetes pool: size 3, min_size 2)
rbd ls kubernetes                     # RBD images in the kubernetes pool (one per PVC)
rbd du kubernetes                     # space used by images

# Services
systemctl status ceph-mon@$(hostname -s)   # monitor daemon
systemctl status ceph-mgr@$(hostname -s)   # manager daemon

# Crash log (Fedora's mgr build logs module-scan crashes on every mgr restart;
# they are harmless noise - archive them to get back to HEALTH_OK)
ceph crash ls-new                     # unarchived crashes
ceph crash info <id>                  # crash details
ceph crash archive-all                # clear them all
```

## Ceph credentials & dashboard access

| What | Where / Value |
|------|---------------|
| **Ceph Dashboard URL** | `http://172.26.20.248:8080` (works on any monitor IP: .246/.247/.248, HTTP no SSL, HA via standby mgrs) |
| **Dashboard user** | `admin` |
| **Dashboard password** | Value of `ceph_dashboard_password` — default `Test123!` in `roles/ceph-monitor/defaults/main.yml` |
| **Ceph CLI admin key** | `/etc/ceph/ceph.client.admin.keyring` on each server (used transparently by `ceph`/`rbd` as root) |
| **Kubernetes RBD client** | Ceph user `client.kubernetes`, keyring at `/etc/ceph/ceph.client.kubernetes.keyring`; also stored in the `ceph-secret` k8s Secrets (namespaces `ceph-csi-rbd` and `default`) used by the CSI driver |
| **Cluster FSID** | `ceph fsid` on any node (also in `/etc/ceph/ceph.conf`) |

> **Note on CephFS CSI monitor port:** The CephFS CSI driver uses the Linux kernel client (`mount -t ceph`) by default, which only supports the legacy **msgr1** protocol on port `6789`. It does not support msgr2/port `3300`. Therefore the CSI `ConfigMap` and Secrets must use `:6789` in `mon_host`. See [Ceph msgr2 docs](https://docs.ceph.com/en/latest/rados/configuration/msgr2/) and [Ceph-CSI issue #1258](https://github.com/ceph/ceph-csi/issues/1258).

Change the dashboard password:

```bash
echo -n 'NewSecurePassword' > /tmp/pwd.txt
ceph dashboard ac-user-set-password admin -i /tmp/pwd.txt
rm -f /tmp/pwd.txt
```

## GitOps with Flux CD

After the Ansible playbook finishes, **Flux CD** is automatically bootstrapped on the cluster. It watches the public GitOps repository [k8s-homelab-gitops](https://github.com/martinezsaweczko/k8s-homelab-gitops) and automatically deploys any committed changes.

> **Note:** If your GitHub organization has Deploy Keys disabled, the `flux bootstrap` step will fail with a `422 Validation Failed` error. This is expected — the cluster still installs Flux controllers and the `sops-age` Secret. You only need to manually wire the GitRepository and Kustomization CRDs. See the full guide below.

### Full Setup & Troubleshooting Guide

See [docs/FLUX_GITOPS.md](docs/FLUX_GITOPS.md) for:
- Prerequisites (`gh` CLI, `age`, `sops`)
- One-time setup after Ansible (including the bootstrap workaround)
- SOPS/Age encryption workflow
- Day-to-day operations (adding apps, editing secrets, forcing reconciliation)
- Disaster recovery

### Quick Reference

| Task | Command |
|------|---------|
| Encrypt a secret | `sops --encrypt --in-place secret.sops.yaml` |
| Edit an encrypted secret | `sops secret.sops.yaml` |
| Force Flux to reconcile | `kubectl annotate --overwrite kustomization cluster -n flux-system reconcile.fluxcd.io/requestedAt="$(date +%s)"` |
| Verify Flux status | `kubectl get kustomization -n flux-system cluster` |

## License

See LICENSE file


*For testing with 1 OSD*

 ceph osd pool set kubernetes size 1
Error EPERM: configuring pool size as 1 is disabled by default.
ceph config set global mon_allow_pool_size_one true
ceph osd pool set kubernetes size 1
Error EPERM: WARNING: setting pool size 1 could lead to data loss without recovery. If you are *ABSOLUTELY CERTAIN* that is what you want, pass the flag --yes-i-really-mean-it.
ceph osd pool set kubernetes size 1 --yes-i-really-mean-it

## Known issue: healthy nodes become NotReady after a node dies (frozen k8s-dqlite)

When the node that leads the MicroK8s database (dqlite) dies without closing its
connections (power cut, hard reset, unplugged cable), the API servers on the **surviving**
nodes can freeze. They keep answering, but with old data. It does not recover by itself.

Seen on this cluster on 2026-11-29. Status checked that day: **no released MicroK8s has the fix.**

### Affected versions

| MicroK8s | k8s-dqlite | Affected |
|----------|------------|----------|
| 1.25 - 1.32 | 1.0.4 - 1.3.5 | No |
| 1.33 | 1.3.5 | No, except builds from 2025-07-18 to 2025-08-13 (1.7.0) |
| **1.34 - 1.37** | 1.8.0 - 1.8.1 | **Yes** |

Source: upstream issue #379, and for 1.37 the k8s-dqlite version its branch pins (checked 2026-12-27).
This cluster ran MicroK8s **v1.35.6 (snap revision 9072)** when it happened. Since 2026-12-27 it runs
**v1.36.2 (snap revision 9092)**, which pins the same k8s-dqlite 1.8.1, so it is still affected.

### Symptoms

- Nodes that are running fine show `NotReady` (`NodeStatusUnknown`), while their leases in
  `kube-node-lease` keep renewing.
- New pods stay `Pending` and controllers do nothing. Existing pods keep running.
- `/readyz` and `/livez` still return `ok`, so health checks do not notice.

### Confirm it

Run on **each** control-plane node, twice, about 30 seconds apart:

```bash
for q in '?resourceVersion=0&limit=1' '?limit=1'; do
  microk8s kubectl get --raw "/api/v1/nodes$q" | grep -o '"resourceVersion":"[0-9]*"' | head -1
done
```

The first line is the API server's cache, the second is the database. **Frozen: the first number
is identical in both runs while the second grows.** A gap in a single run is normal, even a large
one, as long as the first number moves in the next run.

### Recover

Restart the database service on every frozen node, **one node after the other, without long
pauses**. Containers keep running.

```bash
snap restart microk8s.daemon-k8s-dqlite
sleep 45
microk8s kubectl get nodes
```

If that node is still `NotReady` after about a minute, also run there:
`snap restart microk8s.daemon-kubelite`. It was not needed in this incident: both nodes became
`Ready` after restarting k8s-dqlite alone.

- **Be quick between nodes.** Once one node is live again, its controller may taint the nodes that
  are still frozen. Pods on them are evicted 5 minutes later, even though those nodes are healthy.
- Start with the nodes that are not the dqlite leader. Never restart two at the same time.
- Until all nodes are `Ready`, do not reboot, drain or power off nodes, force-delete pods or
  detach volumes. A frozen node may still be running them.

### What happened here

Times in UTC, 2026-11-29. Three control-plane nodes, all dqlite voters.

| Time | Event |
|------|-------|
| 17:52 | k8s3 hard-reset by a watchdog test. k8s1 and k8s2 log dqlite timeouts and their caches freeze |
| 17:53 | All three nodes are marked `NotReady`. k8s3 returns and becomes `Ready` |
| 17:58:51 | k8s-dqlite restarted on k8s2, `Ready` at 17:59:41 |
| 17:59:43 | k8s2's controller taints healthy k8s1 with `NoExecute` |
| 18:01:39 | k8s-dqlite restarted on k8s1, `Ready` at 18:02:28, taint removed and nothing evicted |
| 18:03:01 | kubelite also restarted on k8s1, after it was already `Ready` |

No pods or data were lost. Hard-resetting k8s1 and k8s2 earlier that day did not trigger it. The
likely reason is that they were not the dqlite leader, but this was not confirmed.

### Mitigations (applied on 2026-11-29)

Reported upstream. With them, the API stayed live in two crashes of the dqlite leader (k8s2) on
2026-11-30: a hard reset and an 11 minute power cut. Two runs are good evidence, not proof. The
guard below stayed silent, correctly, but **has never seen a real freeze**.

- `net.ipv4.tcp_retries2=6`: drops connections to a dead leader in about 30 s instead of about
  15 min. It affects the host's other connections too, including Ceph and SSH.
- `--watch-query-timeout=10m` for k8s-dqlite (default 20 s). Not enough alone if the leader stays
  away longer.
- `--leader-elect-renew-deadline=45s` for the controller manager and scheduler (was 30 s).

`site.yml` applies them as its last step (tag `resilience`), one node at a time and only while the
cluster is healthy. Services restart only if a setting changed. **Run
`playbooks/microk8s-resilience.yml` after a MicroK8s update** to check them again. Every node needs
`/dev/watchdog0` to be a watchdog listed in `roles/microk8s-resilience/defaults/main.yml`, so this
step fails on the Vagrant VMs.

MicroK8s is pinned to `k8s_microk8s_channel` and held. `snap refresh microk8s` ignores the hold, so
never run it on two nodes at once.

`site.yml` also installs a check (tag `freeze-guard`) that runs every 15 seconds on each node. In its
default `log` mode it only reports: `journalctl -t dqlite-freeze-guard`. With
`dqlite_freeze_guard_mode: enforce` in `group_vars/k8s_masters.yml` it restarts that node's own
k8s-dqlite. Change it there and not with `-e`, or the next run undoes it.

Find the dqlite leader before any crash test, so that it is not a node running important pods:

```bash
D=/snap/microk8s/current; B=/var/snap/microk8s/current/var/kubernetes/backend
LD_LIBRARY_PATH=$D/lib:$D/usr/lib:$D/usr/lib/x86_64-linux-gnu $D/bin/dqlite \
  -c $B/cluster.crt -k $B/cluster.key -s file://$B/cluster.yaml k8s ".leader"
```

Set `LD_LIBRARY_PATH` only for that command, never with `export`: `ceph` then fails and prints the
admin key in its error.

Medik8s (see "Automatic node remediation" below) may act on stale node states while the API is
frozen. `minHealthy: 2` limits it to one node at a time. If you see a freeze, try to pause it
first. That may not work while the API hangs, so do not wait for it: recover as above.

### References

- [k8s-dqlite #379](https://github.com/canonical/k8s-dqlite/issues/379): affected versions and
  pending fixes. Check here for a release
- [k8s-dqlite #364](https://github.com/canonical/k8s-dqlite/issues/364): watches stop for good after a stall
- [k8s-dqlite #373](https://github.com/canonical/k8s-dqlite/issues/373): writes hang after a hard leader failure
- [MicroK8s #5352](https://github.com/canonical/microk8s/issues/5352): nodes stay `NotReady` on 1.35
- [MicroK8s #4596](https://github.com/canonical/microk8s/issues/4596): similar report on 1.28, closed in 2024

## Automatic node remediation (Medik8s)

Live since 2026-12-02. When a node stays `NotReady` or `Unknown` for 5 minutes, Medik8s reboots it
(if it is still running) and then moves its pods and releases its Ceph disks.

| Step | After the node fails |
|------|----------------------|
| Node marked `Unknown` (Kubernetes) | about 40 s |
| Remediation starts (`duration: 300s` in the NodeHealthCheck) | about 6 min |
| Disks released, pods start elsewhere (`safeTimeToAssumeNodeRebootedSeconds: 300`) | about 11.5 min |

Tested on 2026-12-02 by cutting k8s2's power: the test pod ran on k8s3 after 11 min 40 s with all
its data, and Medik8s cleaned up when k8s2 came back. **Not tested yet:** a pulled network cable,
and a crash of the dqlite leader. Alertmanager is disabled, so **a remediation is not announced**.

The settings live in the Flux repo (`k8s-homelab-gitops`), in
`cluster/infrastructure/medik8s-config/`:

- `node-healthcheck.yaml`: which nodes, when (5 min), at most one at a time (`minHealthy: 2`), and
  the pause.
- `self-node-remediation-config.yaml`: where agents run, how they check the API, and the 300 s
  before disks are released.

### Check it

```bash
microk8s kubectl get nhc nodes                 # Enabled, or Paused / Remediating
microk8s kubectl get snr -A                    # one entry per node being remediated now
microk8s kubectl get nodes -o custom-columns=NAME:.metadata.name,TAINTS:.spec.taints[*].key
```

### Pause it

For maintenance, or when something looks wrong. A pause stops new remediations. One already
running continues.

- **Lasting:** add `pauseRequests` to `node-healthcheck.yaml` in Git (the comment there shows how).
- **Right now:**

```bash
microk8s kubectl patch nodehealthcheck nodes --type=merge \
  -p '{"spec":{"pauseRequests":["<reason>"]}}'
# Remove the pause again:
microk8s kubectl patch nodehealthcheck nodes --type=json \
  -p '[{"op":"remove","path":"/spec/pauseRequests"}]'
```

Flux may undo a pause made with `kubectl` at its next sync. Check with `kubectl get nhc nodes`.

### The agents

`site.yml` labels every node (tag `medik8s-labels`): `node-role.kubernetes.io/worker`, and
`remediation.medik8s.io/exclude-from-remediation=true` while `medik8s_agent_enabled` is `false`.
**Pausing the NodeHealthCheck does not stop the agents**: they can reboot their own node. Only these
labels keep them off. Never remove the worker label while agents run.

Agents run on all three nodes (`medik8s_agent_enabled: true`). Each one arms its node's hardware
watchdog (60 s). A node reboots itself when it cannot reach the API for about 90 s and neither peer
answers.

To switch the agent off on one node, for example before maintenance:

```bash
ansible-playbook -i inventories/hosts.yml playbooks/medik8s-labels.yml --limit homelab2 \
  -e medik8s_agent_enabled=false --vault-password-file .vault-pass \
  -e ansible_user=$ssh_user -e ansible_password=$ssh_password
```

Wait until that node's `self-node-remediation-ds-*` pod is gone: it disarms the watchdog when it
stops normally. Run it again with `true` afterwards. To keep it off, change `group_vars` instead.

An agent that is killed or crashes does not disarm it, and the node reboots 60 s later unless a
new agent pod starts in time. So switch the agent off before anything that may kill containers
on that node, such as `microk8s stop` or a MicroK8s upgrade.

**Before rebooting a node on purpose**, pause the NodeHealthCheck too if the node may stay
`NotReady` for more than 5 minutes. Otherwise Medik8s remediates it while it boots.

### A pod is stuck because its node died

A pod with an RBD disk cannot start elsewhere while the dead node still holds the disk: it stays
`Terminating` or `ContainerCreating` with a `Multi-Attach` error. **Medik8s normally handles this
within about 11.5 minutes: wait for it.** While `kubectl get snr -A` lists the node, do not set the
taint below by hand.

Release the disks by hand only when Medik8s will not: it is paused, two nodes are unhealthy
(`minHealthy`), or the node has no agent.

1. Make sure the API is not frozen (see "Confirm it" above).
2. **Make sure the node is really off, at the machine itself.** If it is only unreachable it may
   still be writing, and two writers corrupt the disk.
3. Release its disks:

```bash
microk8s kubectl taint nodes <node> node.kubernetes.io/out-of-service=nodeshutdown:NoExecute
```

4. When the pods run again and the node is back and `Ready`, remove the taint:

```bash
microk8s kubectl taint nodes <node> node.kubernetes.io/out-of-service:NoExecute-
```

To see which address holds a disk: `rbd status kubernetes/<image>`.
