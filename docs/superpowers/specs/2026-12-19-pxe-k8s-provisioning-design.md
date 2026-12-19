# Network provisioning for Kubernetes nodes: design

**Intent:** a blank machine on the homelab network boots, finds the provisioning server, shows a Worker / Control Plane menu, and becomes a Rocky Linux Kubernetes node with no further input. Assumed why: add or rebuild nodes in minutes without repeating manual setup.

## Goals
- Two menu choices: Kubernetes Worker, Kubernetes Control Plane.
- An address in `WORKER_IPS` or `CONTROL_PLANE_IPS` makes the choice without the menu, once per machine. (User's decision.) The server records the MAC just before the disk is erased, and the installer leaves disks alone that already hold a node.
- One settings file and one start command on the server; reusable for any number of nodes.
- Testable end to end on VMs in the user's Proxmox VE (PVE) cluster, then usable for real hardware.

## Non-goals
- Managing the cluster after nodes join (upgrades, apps, storage); removing old nodes before a rebuild.
- A web UI or machine inventory.

## Anti-goals
- Wiping a machine nobody chose to wipe.
- Breaking the network's existing DHCP.

## Constraints
- Server: a Linux VM on PVE, on the same bridge/VLAN as the nodes. (User's decision: PVE, for testing.)
- The existing pfSense is the DHCP server and tells machines where to network boot. (User's decision.) We run no DHCP of any kind. pfSense has no iPXE-specific field, so our iPXE files carry the menu address inside them.
- Secure Boot off on nodes. Both BIOS and UEFI machines supported.

## Approaches
1. **Small container stack (picked):** pfSense points machines at it; it runs TFTP for the iPXE files, a web server for menu and install files, and a small join service. Little to run and easy to read; we write the glue ourselves.
2. **Foreman / Cobbler / MAAS:** inventory and UI included, but heavy for two profiles, and MAAS centres on Ubuntu.
3. **Talos / Tinkerbell:** strong bare-metal Kubernetes tools, but Talos replaces Rocky, which was asked for, and Tinkerbell needs a cluster first.

Option 1 was proposed as part of the recommended design; the user went ahead with it by naming the host.

## Behaviour
- **Menu:** two profiles, plus a preselected "Boot from local disk" line that runs after 60 seconds. iPXE picks the highlighted line on timeout, so without the third line it would choose a profile and wipe the disk.
- **Versions:** the Rocky Linux and Kubernetes versions are settings. (User's decision.) Defaults are Rocky 10 and Kubernetes 1.36.8, matching the existing cluster; Rocky 9 and 10 are supported. A change applies to machines installed afterwards and never upgrades existing nodes.
- **Install:** Rocky Linux Minimal (user's decision), unattended. Uses the only disk; stops with a clear message if there are several. SSH key installed, password login off.
- **Both roles:** containerd; pinned kubeadm, kubelet, kubectl; swap, kernel modules and sysctls prepared; firewalld off because it conflicts with Calico.
- **Pod networking:** `POD_CIDR` (default `10.90.0.0/16`) and `SERVICE_CIDR` (default `10.250.0.0/16`) are settings. (User's decision.) Neither can change on a live cluster.
- **Control Plane:** the first creates the cluster behind a reserved shared address and installs pod networking. Later ones join. Two started together must not both create a cluster.
- **Worker:** joins with a fresh, short-lived token. Waits and retries if no cluster exists yet.

## Builder's calls (not user decisions)
- kube-vip for the shared address. Calico for pod networking, with firewalld off (both the user's decision): it enforces NetworkPolicy and works under Istio, which the user will install later (outside this project).
- The install files are served from a local copy, so installs don't depend on mirror speed.
- The join service trusts the local network: anyone on that LAN could join as a control plane and so gain full cluster admin. Use a trusted VLAN; documented in the README.

## Left to the builder
File layout, join service language, exact pinned versions (verify current ones), test tooling.

## Success
On PVE, one blank VM picked as Control Plane and one as Worker reach `Ready` in `kubectl get nodes` with only the menu choice made by hand. A second Control Plane joins the same cluster. A VM left at the menu boots its own disk unchanged.
