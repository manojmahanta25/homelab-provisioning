# Provision

Start an empty machine, pick **Kubernetes Worker** or **Kubernetes Control Plane**
from a menu, and it installs Rocky Linux Minimal and joins your cluster by itself.

pfSense gives out addresses and points machines at this server. The server holds the
menu, the Rocky files and the setup scripts. Why it is built this way:
[design](docs/superpowers/specs/2026-12-19-pxe-k8s-provisioning-design.md),
[plan](docs/superpowers/plans/2026-12-19-pxe-k8s-provisioning.md).

> **Choosing a profile erases that machine's disk.** Without a choice, the machine
> starts its own disk after 60 seconds. [Address ranges](#installing-by-address) can make
> that choice for you.

## 1. Create the server on Proxmox

Copy `pve/create-server.sh` and your SSH **public** key to a Proxmox node. As root there:

```
bash create-server.sh 9000 local-lvm vmbr0 192.168.1.10/24 192.168.1.1 id_ed25519.pub
```

The values are: VM ID, storage, bridge, the server's fixed address, gateway, key file, and
a VLAN tag if you use one. Any other Debian 13 machine works too.

## 2. Start it

Log in with `ssh provision@192.168.1.10`, then:

```
sudo apt-get update && sudo apt-get install -y git
git clone <address of this repository> provision && cd provision
bash pve/setup-server.sh        # installs Docker; log out and back in afterwards
cp .env.example .env && nano .env
./provision up
```

The first run downloads Rocky Minimal (2 to 3 GB).

## 3. Point pfSense at it

Services > DHCP Server > your interface > Network Booting:

- Enable: on
- Next Server: `SERVER_IP`
- Default BIOS File Name: `undionly.kpxe`
- UEFI 64 bit File Name: `snponly.efi`, and the same in the other three file name fields,
  because pfSense needs all five filled in
- UEFI HTTPBoot URL: empty

Keep `SERVER_IP` and `CLUSTER_VIP` outside the DHCP range.

## 4. Add machines

Physical machines: turn on network boot and turn off Secure Boot. For an empty Proxmox VM:

```
bash create-node.sh 9001 cp1 local-lvm vmbr0 bios
bash create-node.sh 9002 worker1 local-lvm vmbr0 uefi
```

Open the VM's console, start it, and choose a profile. Begin with one control plane. Then:

```
ssh kube@<control plane address>
kubectl get nodes
```

`NODE_USER` in `.env` changes the name `kube` for machines installed afterwards.

## Installing by address

To skip the menu, reserve an address for the machine's MAC in pfSense and put that address
in a range in `.env`, then run `./provision up`:

```
WORKER_IPS=192.168.1.30-192.168.1.39
CONTROL_PLANE_IPS=192.168.1.40-192.168.1.42
```

The first time such a machine network-boots, it counts down 10 seconds and then **erases its
disk and installs that role**. Press a key during the countdown for the menu. Any other
address gets the menu as usual.

This happens once per machine. The server remembers its MAC, even after `reset-cluster`, and
from then on it gets the menu, which starts its own disk. An automatic install also never
erases a disk that was set up from here before. To install a machine again, choose a profile
in the menu.

For a cluster you already had, `CONTROL_PLANE_IPS` does nothing: only workers can join it.

## Joining a cluster you already have

In `.env`, set `CLUSTER_VIP` to the address that cluster's control planes share, and
`K8S_VERSION` to its exact version (`kubectl get nodes` shows it). Then, after
`./provision up` and before installing any machine:

```
ssh root@<control plane address> cat /etc/kubernetes/admin.conf | ./provision use-cluster
```

This checks that the cluster answers at `CLUSTER_VIP`, whose address must be in the API
server's certificate. Only workers can be added to such a cluster. They use its networks,
so `POD_CIDR` and `SERVICE_CIDR` in `.env` don't matter. `data/state` then holds that
cluster's admin login.

## Commands

- `./provision up`: apply `.env` and start, or update after a change
- `./provision status`: what is running, and whether a cluster exists
- `./provision logs`: follow the server's logs
- `./provision use-cluster < admin.conf`: add workers to a cluster you already have
- `./provision reset-cluster`: let the next control plane create a new cluster

## Changing versions and networks

Edit `.env` and run `./provision up`. Only machines installed afterwards are affected.

- Rocky 10 needs a newer processor (x86-64-v3). For older Proxmox hosts, set `ROCKY_VERSION=9` and
  run `create-node.sh` with `CPU_TYPE=x86-64-v2-AES`.
- Calico releases support certain Kubernetes versions: v3.33 is tested with 1.35 to 1.37.
- `POD_CIDR` and `SERVICE_CIDR` need a new cluster to change, and must not match any other
  network, VLAN or VPN in pfSense.
- `ROCKY_VERSION=10` keeps the release it first downloaded. To refresh it, delete
  `data/rocky/10` and run `./provision up`.

## Rebuilding a machine

Remove it first with `kubectl drain <node> --ignore-daemonsets --delete-emptydir-data` and
`kubectl delete node <node>`. For a control plane, run `sudo kubeadm reset` on it before
that. Then network-boot it and choose a profile.

## Security

Anyone on this network can start a machine, choose Control Plane and get **full control of
the cluster**, and keys cross the network unencrypted. Use a VLAN you trust. `data/state`
holds the cluster's keys. Nodes run without firewalld, because it conflicts with Calico.

## When something goes wrong

- **No menu:** check the pfSense fields and `http://SERVER_IP/menu.ipxe` in a browser.
- **UEFI machine gets the BIOS file:** a reported problem with pfSense's Kea DHCP. Update
  pfSense, or switch to ISC DHCP under System > Advanced > Networking.
- **"INSTALL STOPPED":** there is no usable disk, or more than one. Nothing was erased.
- **Installed but not joining:** on the machine, run `journalctl -u k8s-provision -f`.
  It keeps retrying, and says what it is waiting for.
- **"The cluster is not answering":** if you deleted it, run `./provision reset-cluster`.

## Tests

```
docker build -t provision-tests tests
docker run --rm -v "$PWD:/src" provision-tests    # quick tests
bash tests/smoke.sh                               # the real server; needs port 80
bash tests/prepare-in-rocky.sh 10 1.36.8          # real Rocky and Kubernetes packages
```
