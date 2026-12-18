# Network Provisioning for Kubernetes Nodes Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A blank machine network-boots, shows a Worker / Control Plane menu, and becomes a Rocky Linux Kubernetes node with no further input.

**Architecture:** pfSense gives out addresses and points clients at a Debian VM on PVE. That VM runs three containers: `tftp` (our iPXE files), `web` (nginx: menu, kickstarts, Rocky files, node scripts) and `join` (Python: decides who creates the cluster and issues join details). Nodes install from kickstart; a first-boot systemd unit then installs Kubernetes and initialises or joins.

**Tech Stack:** Docker Compose, dnsmasq (TFTP only), iPXE, nginx, Python 3.13 standard library, Bash, kickstart, kubeadm, containerd, kube-vip, Calico, pytest.

**Spec:** `docs/superpowers/specs/2026-12-19-pxe-k8s-provisioning-design.md`

## Global Constraints

- Defaults: Kubernetes `1.37.4`, kube-vip `v1.3.2`, Calico `v3.33.1`, Rocky `9`, pods `10.90.0.0/16`, all changeable in `.env`.
- `POD_CIDR` is the only network range the user manages. `SERVICE_CIDR` defaults to `10.250.0.0/16` in `render.py` and is left out of `.env.example`; the README mentions it only as an override for a clash. iPXE `v2.0.0` is fixed. x86_64 only.
- No Rocky or Kubernetes version may be written anywhere except `render.py` defaults, `.env.example`, tests and docs. Everything else uses the settings.
- Supported: Rocky 9 and 10 (a major like `9`, or an exact release like `9.8`); Kubernetes 1.33 or newer, as an exact `X.Y.Z`.
- pfSense is the only DHCP server. Nothing here may answer DHCP.
- Menu: two profiles plus a preselected "Boot from local disk" line, which runs after 60 seconds.
- Never pick a disk when more than one qualifies.
- SSH key only; root and password login off. Admin user is `provision`, with passwordless sudo.
- Secure Boot off. BIOS and UEFI both work.
- One settings file (`.env`), one start command (`./provision up`).
- All text files use LF line endings.

## Review Focus

1. Machine boots to network first every time, including after install: the menu times out to its own disk, never reinstalls. (Task 2)
2. Two disks, or a USB stick left in: USB ignored; two real disks stop the install with their names shown. (Task 3)
3. Files edited on Windows gain CRLF line endings: rendered output is LF anyway. (Task 1)
4. First control plane dies or is reinstalled midway: the same machine may retry; others keep waiting, never a second cluster. (Task 4)
5. The recorded cluster no longer exists (VMs deleted): nodes log "run ./provision reset-cluster" and keep retrying. (Task 4)

## File Structure

```
.env.example  .gitattributes  compose.yaml  provision  README.md
server/render.py                  settings -> generated files
server/join.py                    join service
server/Dockerfile                 Python + kubeadm image (render and join)
server/nginx.conf
boot/Dockerfile  boot/chain.ipxe  boot/dnsmasq.conf
templates/menu.ipxe.tmpl  templates/node.ks.tmpl  templates/node.env.tmpl  templates/calico.yaml.tmpl
node/pick-disk.sh  node/prepare.sh  node/join.sh  node/k8s-provision.service
pve/create-server.sh  pve/create-node.sh
tests/  (pytest; Dockerfile adds shellcheck and pykickstart)
data/   (git-ignored: cache/, rocky/, www/, state/)
```

---

### Task 1: Settings and rendering

**Files:**
- Create: `.env.example`, `.gitattributes` (`* text=auto eol=lf`), `.gitignore` (`.env`, `data/`), `server/render.py`, `templates/calico.yaml.tmpl`, `tests/Dockerfile`, `tests/conftest.py`
- Test: `tests/test_render.py`

**Interfaces:**
- Produces: `load_settings(env: Mapping[str, str]) -> dict[str, str]`, raising `ValueError` naming the bad key
- Produces: `render(text: str, settings: dict[str, str]) -> str`, using `@@NAME@@` placeholders; `ValueError` on an unknown one
- Produces: `render_all(templates: Path, node: Path, cache: Path, out: Path, settings: dict) -> None`, writing `menu.ipxe`, `ks/worker.cfg`, `ks/control-plane.cfg`, `node/*` (including `node/node.env`, `node/calico.yaml`, and `node/operator-crds.yaml` and `node/tigera-operator.yaml` copied from `cache`)
- Produces: pytest fixture `settings` (valid dict) used by all later tests

Settings: required `SERVER_IP`, `SUBNET` (CIDR), `CLUSTER_VIP`, `SSH_PUBLIC_KEY`. Defaults: `TIMEZONE=UTC`, `POD_CIDR=10.90.0.0/16`, `SERVICE_CIDR=10.250.0.0/16`, `MENU_TIMEOUT=60`, `MIN_DISK_GB=20`, `ROCKY_VERSION=9`, `K8S_VERSION=1.37.4`, `KUBE_VIP_VERSION=v1.3.2`, `CALICO_VERSION=v3.33.1`. `POD_CIDR` must be a private network between `/8` and `/22`. `SUBNET`, `POD_CIDR` and `SERVICE_CIDR` must not overlap. `load_settings` also adds two derived values: `ROCKY_MAJOR` (`9.8` gives `9`) and `K8S_MINOR` (`1.37.4` gives `1.37`).

- [ ] **Step 1:** Run `git init` (the folder is not a repository yet). Write `tests/Dockerfile` from `python:3.13-slim` with `pytest`, `pykickstart`, `shellcheck`, `bash`.
- [ ] **Step 2: Write failing tests**

```python
@pytest.mark.parametrize("key,value", [
    ("SERVER_IP", ""), ("SERVER_IP", "nope"),
    ("CLUSTER_VIP", "10.99.0.5"),        # outside SUBNET
    ("CLUSTER_VIP", "192.168.1.10"),     # same as SERVER_IP
    ("POD_CIDR", "192.168.0.0/16"),      # overlaps SUBNET 192.168.1.0/24
    ("POD_CIDR", "10.250.0.0/16"),       # overlaps SERVICE_CIDR
    ("POD_CIDR", "10.90.0.0/24"),        # too small
    ("POD_CIDR", "10.90.0.5/16"),        # not a network address
    ("SERVICE_CIDR", "192.168.1.0/24"),  # overlaps SUBNET
    ("SSH_PUBLIC_KEY", "not-a-key"),
    ("ROCKY_VERSION", "8"), ("ROCKY_VERSION", "latest"),
    ("K8S_VERSION", "1.37"), ("K8S_VERSION", "v1.37.4"), ("K8S_VERSION", "1.32.0"),
])
def test_bad_setting_is_named(settings, key, value):
    with pytest.raises(ValueError, match=key):
        load_settings({**settings, key: value})

def test_defaults(settings):
    s = load_settings(settings)
    assert (s["ROCKY_VERSION"], s["K8S_VERSION"]) == ("9", "1.37.4")

def test_versions_are_configurable(settings):
    s = load_settings({**settings, "ROCKY_VERSION": "10.1", "K8S_VERSION": "1.36.8"})
    assert (s["ROCKY_MAJOR"], s["K8S_MINOR"]) == ("10", "1.36")

@pytest.mark.parametrize("cidr", ["10.90.0.0/16", "10.120.0.0/16", "10.249.0.0/16"])
def test_pod_cidr_reaches_calico(settings, cidr):
    s = load_settings({**settings, "POD_CIDR": cidr})
    text = render(Path("templates/calico.yaml.tmpl").read_text(), s)
    assert f"cidr: {cidr}" in text and "linuxDataplane: Nftables" in text

def test_no_hardcoded_versions():
    for f in [*Path("node").glob("*"), *Path("templates").glob("*"), Path("server/Dockerfile")]:
        if f.exists():
            assert not re.search(r"\b1\.3\d|rocky/\d|RHEL-?\d", f.read_text()), f

def test_crlf_becomes_lf(settings):
    assert render("a @@SERVER_IP@@\r\nb\r\n", settings) == "a 192.168.1.10\nb\n"

def test_unknown_placeholder_fails(settings):
    with pytest.raises(ValueError, match="TYPO"):
        render("@@TYPO@@", settings)
```

- [ ] **Step 3:** Run `docker build -t provision-tests tests && docker run --rm -v "$PWD:/src" -w /src provision-tests pytest -q`. Expected: FAIL, `render` not importable.
- [ ] **Step 4:** Implement. `calico.yaml.tmpl` holds one `operator.tigera.io/v1` `Installation` named `default`: the nftables data plane and one IP pool with `cidr: @@POD_CIDR@@`, `VXLANCrossSubnet`, NAT enabled. Leave out Calico's optional web UI.
- [ ] **Step 5:** Rerun. Expected: PASS. Commit `feat: settings and rendering`.

### Task 2: iPXE files, TFTP and menu

**Files:**
- Create: `boot/Dockerfile`, `boot/chain.ipxe`, `boot/dnsmasq.conf`, `templates/menu.ipxe.tmpl`
- Test: `tests/test_boot.py`

**Interfaces:**
- Consumes: `render`, `settings`
- Produces: TFTP files `undionly.kpxe` (BIOS) and `snponly.efi` (UEFI); menu at `http://SERVER_IP/menu.ipxe`
- Kernel and initrd come from `http://SERVER_IP/rocky/ROCKY_VERSION/images/pxeboot/`

- [ ] **Step 1: Write failing tests**

```python
def test_menu(menu):                      # fixture: rendered template
    items = [l for l in menu.splitlines() if l.startswith("item ")]
    assert items == ["item worker Kubernetes Worker",
                     "item control-plane Kubernetes Control Plane",
                     "item local Boot from local disk"]
    assert "choose --timeout 60000 --default local role || goto local" in menu
    assert "inst.ks=http://192.168.1.10/ks/${role}.cfg" in menu
    assert "BOOTIF=01-${netX/mac:hexhyp}" in menu
    assert "http://192.168.1.10/rocky/9/images/pxeboot/vmlinuz" in menu

def test_local_never_installs(menu):
    local = menu.split("\n:local\n")[1]
    assert "sanboot --no-describe --drive 0x80" in local
    assert "kernel" not in local

def test_tftp_never_serves_dhcp():
    conf = Path("boot/dnsmasq.conf").read_text()
    assert "port=0" in conf and "enable-tftp" in conf and "dhcp" not in conf
```

- [ ] **Step 2:** Run the tests. Expected: FAIL, files missing.
- [ ] **Step 3:** Write the menu. iPXE selects the highlighted line on timeout, so `local` must be a real item and the default; without it the timeout would choose a profile and wipe the disk. In `:local`, `pcbios` runs the sanboot line above and `efi` runs `exit 1` so firmware tries the next boot entry.
- [ ] **Step 4:** Write `chain.ipxe`: `dhcp`, then `chain http://@@SERVER_IP@@/menu.ipxe`, retrying every 5 seconds on failure. The image build substitutes the address from a `SERVER_IP` build argument, so pfSense needs no iPXE-specific rule and iPXE cannot loop into itself.
- [ ] **Step 5:** Write `boot/Dockerfile`: stage one builds iPXE `v2.0.0` targets `bin/undionly.kpxe` and `bin-x86_64-efi/snponly.efi` with `EMBED=chain.ipxe`; stage two is Debian slim with dnsmasq.
- [ ] **Step 6:** Run the tests, then `docker build --build-arg SERVER_IP=192.168.1.10 boot` and `dnsmasq --test` inside the image. Expected: PASS, "syntax check OK". Commit `feat: network boot menu`.

### Task 3: Unattended Rocky install

**Files:**
- Create: `templates/node.ks.tmpl`, `node/pick-disk.sh`
- Test: `tests/test_pick_disk.py`, `tests/test_kickstart.py`

**Interfaces:**
- Produces: `pick-disk.sh MIN_GB`, reading `lsblk -dnbP -o NAME,SIZE,TYPE,RM,TRAN,RO` on stdin, printing one disk name; exit 1 with a message on stderr otherwise
- Produces: on the node, `/opt/provision/{prepare.sh,join.sh,node.env,operator-crds.yaml,tigera-operator.yaml,calico.yaml}`, `/etc/provision-role` containing `worker` or `control-plane`, and `k8s-provision.service` enabled
- Hostname: `k8s-wk-` or `k8s-cp-` plus the last 6 hex digits of the boot network card's MAC

- [ ] **Step 1: Write failing tests**

```python
@pytest.mark.parametrize("disks,expected", [
    ([disk("sda", 100)], "sda"),
    ([disk("nvme0n1", 500)], "nvme0n1"),
    ([disk("sda", 100), disk("sdb", 32, tran="usb")], "sda"),
    ([disk("sda", 100), disk("sdb", 8)], "sda"),            # under 20 GB
    ([disk("vda", 40), disk("sr0", 12, type="rom")], "vda"),
])
def test_picks_only_disk(disks, expected): ...   # stdout.strip() == expected, rc == 0

def test_two_disks_stop():
    r = pick([disk("sda", 100), disk("sdb", 200)])
    assert r.returncode == 1 and r.stdout == ""
    assert "sda" in r.stderr and "sdb" in r.stderr

def test_no_disk_stops(): ...                    # rc == 1, "No usable disk" in stderr

@pytest.mark.parametrize("rocky", ["9", "10"])
@pytest.mark.parametrize("role", ["worker", "control-plane"])
def test_kickstart(role, rocky, rendered_ks):    # fixture also runs ksvalidator -v RHEL{rocky}
    ks = rendered_ks(role, rocky)
    assert f"/rocky/{rocky}/BaseOS" in ks
    assert "rootpw --lock" in ks
    assert f"echo {role} > /etc/provision-role" in ks
    assert "swap" not in ks
    assert "PasswordAuthentication no" in ks
```

- [ ] **Step 2:** Run the tests. Expected: FAIL.
- [ ] **Step 3:** Implement `pick-disk.sh`.
- [ ] **Step 4:** Implement the template. `%pre` embeds `pick-disk.sh`, writes `/tmp/disk.ks`, and on failure prints the message on tty1 and sleeps forever, so nothing is wiped. `/tmp/disk.ks` holds `ignoredisk --only-use`, `clearpart --all --initlabel --drives`, `reqpart --add-boot` and one growing XFS `/`. Use `url --url=http://SERVER_IP/rocky/ROCKY_VERSION/BaseOS`, an AppStream `repo`, `network --device=bootif --bootproto=dhcp`, `text`, `reboot`, and `@^minimal-environment`. `%post --erroronfail` downloads the node files and enables the unit.
- [ ] **Step 5:** Run the tests and shellcheck. Expected: PASS. Commit `feat: unattended Rocky install`.

### Task 4: Join service

**Files:**
- Create: `server/join.py`, `server/Dockerfile` (Python slim plus checksum-verified `kubeadm` `K8S_VERSION` from `dl.k8s.io`)
- Test: `tests/test_join.py`

**Interfaces:**
- Produces: `class Cluster(state_dir: Path, mint: Callable[[Path], str])`; `mint(kubeconfig)` returns the output of `kubeadm token create --ttl 30m --print-join-command`
- Produces HTTP, with `id` being the boot MAC:
  - `POST /api/claim` `{"id"}` returns `{"action": "init" | "wait" | "join"}`
  - `POST /api/cluster` `{"id","kubeconfig","pki"}` returns 204, or 403 if `id` does not hold the claim (`pki` is a base64 tar of the `ca`, `sa`, `front-proxy-ca` and `etcd/ca` files)
  - `POST /api/join` `{"role"}` returns `{"command", "pki"}`, with `pki` only for `control-plane`; 503 with `{"error"}` when unavailable
- State in `data/state/`, files mode 0600

- [ ] **Step 1: Write failing tests**

```python
def test_one_initialiser_under_race(cluster):
    with ThreadPoolExecutor(8) as ex:
        got = list(ex.map(cluster.claim, [f"mac{i}" for i in range(8)]))
    assert got.count("init") == 1 and got.count("wait") == 7

def test_same_machine_may_retry(cluster):
    assert [cluster.claim("a"), cluster.claim("b"), cluster.claim("a")] == ["init", "wait", "init"]

def test_claim_survives_restart(cluster, reopen):
    cluster.claim("a")
    assert reopen().claim("b") == "wait"

def test_after_publish_everyone_joins(published):
    assert published.claim("a") == published.claim("b") == "join"

def test_only_claimer_publishes(cluster):
    cluster.claim("a")
    with pytest.raises(PermissionError):
        cluster.publish("b", "kc", "pki")

def test_worker_never_gets_keys(published):
    assert "pki" not in published.join("worker")
    assert published.join("control-plane")["pki"] == "pki"

def test_join_before_cluster_is_503(http): ...       # error == "no cluster yet"
def test_dead_cluster_tells_user_to_reset(http_dead): ...
    # mint raises CalledProcessError or TimeoutExpired -> 503, "./provision reset-cluster" in error
def test_bad_input_is_400(http): ...                 # bad JSON, unknown role, missing id
```

- [ ] **Step 2:** Run the tests. Expected: FAIL.
- [ ] **Step 3:** Implement with `ThreadingHTTPServer`, one lock, atomic file replace, and a 20-second `mint` timeout. Never log request or response bodies.
- [ ] **Step 4:** Run the tests. Expected: PASS. Commit `feat: join service`.

### Task 5: First-boot node scripts

**Files:**
- Create: `node/prepare.sh`, `node/join.sh`, `node/k8s-provision.service`, `templates/node.env.tmpl`
- Test: `tests/test_node_scripts.py`

**Interfaces:**
- Consumes: Task 4 HTTP API; files and role from Task 3
- Produces: `/var/lib/provision/done` on success. The unit runs both scripts, `Restart=on-failure`, `RestartSec=20`, no start limit, skipped once `done` exists

- [ ] **Step 1: Write failing tests.** Run `join.sh` with stub `kubeadm`, `kubectl`, `ctr` and `curl` on `PATH` that record their calls, and `ROOT` pointing to a temp directory.

```python
def test_worker_joins(node): ...           # runs returned command; no --control-plane; done exists
def test_worker_waits_on_503(node): ...    # exit 1, no kubeadm call, server's error printed
def test_first_cp_inits_then_publishes(node): ...
    # order: kubeadm init, operator-crds.yaml, tigera-operator.yaml, calico.yaml, POST /api/cluster, done
def test_second_cp_joins(node): ...        # pki unpacked first; --control-plane; kube-vip manifest written after join
def test_waiting_cp_does_nothing(node): ...  # exit 1, no kubeadm call
def test_failed_init_resets(node): ...     # kubeadm reset -f runs; nothing published; exit 1
def test_retry_after_failed_publish_skips_init(node): ...
def test_kube_vip_uses_admin_conf_after_init(node): ...
    # manifest mounts super-admin.conf during init, admin.conf afterwards
```

- [ ] **Step 2:** Run the tests. Expected: FAIL.
- [ ] **Step 3:** Implement `prepare.sh`, safe to rerun: modules `overlay` and `br_netfilter`; sysctls `net.ipv4.ip_forward=1` and both `bridge-nf-call` keys (install `kernel-modules-extra` if a module is missing); SELinux permissive; Docker CE repo for `containerd.io` with `SystemdCgroup = true`; `pkgs.k8s.io` `K8S_MINOR` repo with `gpgcheck=1`; exact `kubelet`, `kubeadm` and `kubectl` `K8S_VERSION`, excluded from normal updates. Disable firewalld, as Calico's requirements say to. Tell NetworkManager to leave `cali*` and `vxlan.calico` interfaces alone.
- [ ] **Step 4:** Implement `join.sh`. `kubeadm init` uses a config file with `controlPlaneEndpoint: CLUSTER_VIP:6443`, both CIDRs, `K8S_VERSION`, and kube-proxy in `nftables` mode so the same setup suits Rocky 9 and 10. Apply the Calico files with `kubectl apply --server-side`, waiting for the operator's CRDs before `calico.yaml`, so a retry is safe. kube-vip runs as a static pod in ARP mode on the default-route interface. Copy the admin kubeconfig to the `provision` user on control planes.
- [ ] **Step 5:** Run the tests and shellcheck. Expected: PASS. Commit `feat: first-boot Kubernetes setup`.

### Task 6: One start command

**Files:**
- Create: `compose.yaml`, `provision`, `server/nginx.conf`
- Test: `tests/smoke.sh`

**Interfaces:**
- Produces: `./provision up | status | logs | reset-cluster`
- `up`: checks settings; downloads and checksum-verifies the `ROCKY_VERSION` DVD ISO (from `pub/rocky`, falling back to `vault/rocky` for older releases), extracts it to `data/rocky/ROCKY_VERSION`, and caches `operator-crds.yaml` and `tigera-operator.yaml` for `CALICO_VERSION` in `data/cache` (both skipped if present); renders; builds; starts; confirms the menu URL answers
- Changing a version: edit `.env` and run `./provision up`. Only machines installed afterwards are affected; each Rocky version keeps its own folder. If a cluster already exists on a different `K8S_VERSION`, `up` prints a warning: upgrade that cluster first or run `reset-cluster`. It prints the same kind of warning for a changed `POD_CIDR` or `SERVICE_CIDR`, which only a new cluster picks up
- `reset-cluster`: asks for confirmation, then clears `data/state` only

- [ ] **Step 1:** Write `tests/smoke.sh` using a stub `data/rocky`. It starts the stack and asserts: `menu.ipxe`, both kickstarts and `node/join.sh` return 200; `/api/claim` returns `init`; a TFTP download of `undionly.kpxe` and `snponly.efi` is non-empty; `/state/` returns 404; nothing listens on UDP 67 or 4011. It then reruns with another `ROCKY_VERSION` and `K8S_VERSION`: the menu and `node.env` show the new values, and the version warning appears because a cluster is recorded.
- [ ] **Step 2:** Run it on a Linux host. Expected: FAIL, no compose file.
- [ ] **Step 3:** Implement. `tftp` uses host networking, because TFTP replies come from random ports. nginx serves `data/www` and `data/rocky` read-only and proxies `/api/` to `join`, which publishes no port of its own.
- [ ] **Step 4:** Rerun. Expected: PASS. Commit `feat: single start command`.

### Task 7: PVE helpers, pfSense guide and real test

**Files:**
- Create: `pve/create-server.sh`, `pve/create-node.sh`, `README.md`

**Interfaces:**
- `create-server.sh VMID STORAGE BRIDGE IP/CIDR GATEWAY SSH_KEY_FILE [VLAN]`: Debian 13 cloud image, 2 cores, 4 GB RAM, 60 GB disk, Docker installed
- `create-node.sh VMID NAME STORAGE BRIDGE [bios|uefi] [VLAN]`: blank 40 GB disk, 2 cores, 4 GB RAM, `--cpu x86-64-v3` (suits Rocky 9 and 10; set `CPU_TYPE=x86-64-v2-AES` on older hosts, which can run Rocky 9 only), `--boot order='scsi0;net0'`. UEFI adds `--rng0 source=/dev/urandom` (newer PVE firmware needs it to network boot) and an EFI disk with `pre-enrolled-keys=0` (Secure Boot off)
- Both refuse to run if the VMID exists

- [ ] **Step 1:** Write both scripts; shellcheck passes.
- [ ] **Step 2:** Write the README: quick start; settings; rebuilding a node; troubleshooting; links to the design and this plan; a security note that **anyone on this network can obtain cluster admin access**, so use a trusted VLAN, and nodes run without firewalld; a note to check Calico's tested Kubernetes versions when changing either (v3.33 is tested with 1.35 to 1.37); a note that pod and service ranges must not match any LAN, VLAN or VPN range in pfSense; and the pfSense steps:
  - Services > DHCP Server > your interface > Network Booting: enable
  - Next Server: `SERVER_IP`
  - Default BIOS File Name: `undionly.kpxe`
  - UEFI 64 bit File Name: `snponly.efi`; fill the other three file names with the same value, as Netgate's docs say all five are needed
  - Leave UEFI HTTPBoot URL empty. Keep `CLUSTER_VIP` and `SERVER_IP` outside the DHCP range
  - If UEFI machines get the BIOS file, that is a reported problem with pfSense's Kea backend: update pfSense or switch the backend to ISC
- [ ] **Step 3: Real test on PVE, with the user.** Creating VMs and changing pfSense need their go-ahead. Record each result in the README:
  - BIOS VM as Control Plane, then UEFI VM as Worker: both `Ready` in `kubectl get nodes`, pods get `10.90.x.x` addresses, pods on different nodes reach each other, and a deny-all NetworkPolicy blocks them
  - Second Control Plane joins the same cluster
  - Worker chosen before any cluster exists: waits, then joins by itself
  - Installed VM set to network boot first and left at the menu: starts its own disk
  - Set `ROCKY_VERSION=10` and `K8S_VERSION=1.36.8`, reset, and repeat one Control Plane and one Worker: both `Ready` on the new versions
  - Two-disk VM: stops, names both disks, writes to neither
- [ ] **Step 4:** Commit `docs: setup guide and PVE helpers`.
