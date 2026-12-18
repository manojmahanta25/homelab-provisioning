import os
import subprocess

import pytest

KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExample admin@example\n"


@pytest.fixture
def pve(tmp_path):
    """A pretend Proxmox host: records qm calls; VM ID 100 is taken."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stubs = {
        "qm": 'echo "qm $*" >> "$CALLS"; [ "$2" != "${FAIL_VMID:-}" ]',
        "pvesh": '[ "$4" != 100 ] || { echo "VM 100 already exists" >&2; exit 1; }',
        "pvesm": "exit 0",
        "curl": """
while [ $# -gt 0 ]; do [ "$1" = -o ] && out=$2; url=$1; shift; done
case $url in
  *SHA512SUMS) echo "$(printf image | sha512sum | cut -d' ' -f1)  debian-13-generic-amd64.qcow2" ;;
  *) printf "${IMAGE:-image}" > "$out" ;;
esac""",
    }
    for name, body in stubs.items():
        (bin_dir / name).write_text(f"#!/bin/bash\n{body}\n")
        (bin_dir / name).chmod(0o755)
    key = tmp_path / "key.pub"
    key.write_text(KEY)
    calls = tmp_path / "calls"

    def run(script, *args, **env):
        calls.unlink(missing_ok=True)
        r = subprocess.run(
            ["bash", f"pve/{script}", *args], text=True, capture_output=True,
            env={**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "CALLS": str(calls),
                 "IMAGE_DIR": str(tmp_path), **env})
        r.calls = calls.read_text() if calls.exists() else ""
        return r
    run.key = str(key)
    return run


def server_args(pve, vmid="9000", address="192.168.1.10/24"):
    return ("create-server.sh", vmid, "local-lvm", "vmbr0", address, "192.168.1.1", pve.key)


def test_server(pve):
    r = pve(*server_args(pve))
    assert r.returncode == 0, r.stderr
    for text in ("qm create 9000 ", "--cores 1", "--memory 1024", "--net0 virtio,bridge=vmbr0 ",
                 "ip=192.168.1.10/24,gw=192.168.1.1", "local-lvm:cloudinit", "import-from=",
                 "qm disk resize 9000 scsi0 20G", "qm start 9000"):
        assert text in r.calls, text


def test_server_size_can_be_changed(pve):
    calls = pve(*server_args(pve), CORES="2", MEMORY="2048", DISK_GB="40").calls
    assert "--cores 2 --memory 2048" in calls and "scsi0 40G" in calls


def test_server_on_a_vlan(pve):
    assert "--net0 virtio,bridge=vmbr0,tag=40 " in pve(*server_args(pve), "40").calls


@pytest.mark.parametrize("args", [
    ("create-server.sh",),
    ("create-server.sh", "9000", "local-lvm", "vmbr0", "192.168.1.10", "192.168.1.1", "key"),
    ("create-node.sh", "9001"),
    ("create-node.sh", "9001", "cp1", "local-lvm", "vmbr0", "floppy"),
])
def test_wrong_arguments_change_nothing(pve, args):
    r = pve(*args)
    assert r.returncode != 0 and r.calls == "" and r.stderr


def test_private_key_is_refused(pve, tmp_path):
    secret = tmp_path / "id"
    secret.write_text("-----BEGIN OPENSSH PRIVATE KEY-----\n")
    r = pve(*server_args(pve)[:-1], str(secret))
    assert r.returncode != 0 and r.calls == "" and "public" in r.stderr


def test_taken_vm_id_is_never_touched(pve):
    for args in (server_args(pve, "100"), ("create-node.sh", "100", "cp1", "local-lvm", "vmbr0")):
        r = pve(*args)
        assert r.returncode != 0 and r.calls == "" and "100" in r.stderr


def test_damaged_download_stops(pve):
    r = pve(*server_args(pve), IMAGE="broken")
    assert r.returncode != 0 and r.calls == ""


def test_bios_node(pve):
    r = pve("create-node.sh", "9001", "cp1", "local-lvm", "vmbr0")
    assert r.returncode == 0, r.stderr
    for text in ("qm create 9001 --name cp1 ", "--cores 2", "--memory 4096", "--cpu x86-64-v3",
                 "--scsi0 local-lvm:40", "--boot order=scsi0;net0", "--bios seabios"):
        assert text in r.calls, text
    assert "qm start" not in r.calls


def test_uefi_node(pve):
    calls = pve("create-node.sh", "9002", "w1", "local-lvm", "vmbr0", "uefi", "40").calls
    for text in ("--bios ovmf", "pre-enrolled-keys=0", "--rng0 source=/dev/urandom",
                 "bridge=vmbr0,tag=40"):
        assert text in calls, text


def test_node_cpu_can_be_changed(pve):
    r = pve("create-node.sh", "9001", "cp1", "local-lvm", "vmbr0", CPU_TYPE="x86-64-v2-AES")
    assert "--cpu x86-64-v2-AES" in r.calls
