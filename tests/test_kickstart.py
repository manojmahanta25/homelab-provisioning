import re
import subprocess
from pathlib import Path

import pytest

from render import load_settings, render


@pytest.fixture
def rendered_ks(settings, tmp_path):
    def make(role, rocky="9"):
        s = load_settings({**settings, "ROCKY_VERSION": rocky})
        s |= {"ROLE": role, "PICK_DISK": Path("node/pick-disk.sh").read_text()}
        ks = render(Path("templates/node.ks.tmpl").read_text(), s)
        path = tmp_path / "ks.cfg"
        path.write_text(ks)
        subprocess.run(["ksvalidator", "-v", f"RHEL{rocky}", path], check=True)
        return ks
    return make


def script(ks, kind):
    return re.search(rf"^%{kind}\b[^\n]*\n(.*?)^%end$", ks, re.S | re.M)[1]


@pytest.mark.parametrize("rocky", ["9", "10"])
@pytest.mark.parametrize("role", ["worker", "control-plane"])
def test_kickstart(role, rocky, rendered_ks):
    ks = rendered_ks(role, rocky)
    assert f"url --url=http://192.168.1.10/rocky/{rocky}/Minimal\n" in ks and "AppStream" not in ks
    assert "rootpw --lock" in ks
    assert f"echo {role} > /etc/provision-role" in ks
    assert "swap" not in ks
    assert "PasswordAuthentication no" in ks
    assert "firewall --disabled" in ks


@pytest.mark.parametrize("kind", ["pre", "post"])
def test_scripts_are_clean(kind, rendered_ks):
    r = subprocess.run(["shellcheck", "-s", "bash", "-"], text=True,
                       input=script(rendered_ks("worker"), kind), capture_output=True)
    assert r.returncode == 0, r.stdout


def run_pre(ks, tmp_path, lsblk, auto=False, old=None, server_up=True):
    """Run %pre with fake commands; a stopped install sleeps, so time out.

    old: what the disk's xfs partition holds: "node", "other" or "unreadable"."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    xfs = "/dev/sda3 xfs" if old else ""
    commands = {
        "lsblk": f"case $1 in -dnbP) cat <<'X'\n{lsblk}\nX\n;; *) echo '/dev/sda'; echo '{xfs}' ;; esac",
        "curl": f"echo \"$*\" >> {tmp_path}/curl; exit {0 if server_up else 7}",
        "mount": {"node": f"mkdir -p {tmp_path}/old/etc; touch {tmp_path}/old/etc/provision-role",
                  "unreadable": "exit 32"}.get(old, "exit 0"),
        "umount": "exit 0",
        "reboot": f"touch {tmp_path}/rebooted",
        "sleep": "[ $1 = 10 ] || exec /bin/sleep $1",
    }
    for name, text in commands.items():
        (bin_dir / name).write_text(f"#!/bin/sh\n{text}\n")
        (bin_dir / name).chmod(0o755)
    (tmp_path / "cmdline").write_text(
        "ip=dhcp BOOTIF=01-AA-bb-cc-dd-ee-ff" + (" provision.auto" if auto else "") + "\n")
    body = script(ks, "pre")
    for real, fake in (("/tmp/", "/"), ("/dev/tty1", "/tty1"), ("/proc/cmdline", "/cmdline")):
        body = body.replace(real, f"{tmp_path}{fake}")
    try:
        subprocess.run(["bash", "-c", body], timeout=2, capture_output=True,
                       env={"PATH": f"{bin_dir}:/usr/bin:/bin"})
    except subprocess.TimeoutExpired:
        return "stopped"
    return "continued"


SDA = 'NAME="sda" SIZE="100000000000" TYPE="disk" RM="0" TRAN="sata" RO="0"'


def test_install_touches_only_the_picked_disk(rendered_ks, tmp_path):
    usb = SDA.replace("sda", "sdb").replace("sata", "usb")
    assert run_pre(rendered_ks("worker"), tmp_path, f"{SDA}\n{usb}") == "continued"
    disk_ks = (tmp_path / "disk.ks").read_text()
    assert "ignoredisk --only-use=sda" in disk_ks
    assert "sdb" not in disk_ks


def test_two_disks_stop_before_anything_is_erased(rendered_ks, tmp_path):
    two = SDA + "\n" + SDA.replace("sda", "sdb")
    assert run_pre(rendered_ks("worker"), tmp_path, two) == "stopped"
    assert not (tmp_path / "disk.ks").exists()
    assert "sdb" in (tmp_path / "tty1").read_text()


@pytest.mark.parametrize("old", [None, "other"])
def test_automatic_install_is_recorded_then_goes_ahead(old, rendered_ks, tmp_path):
    assert run_pre(rendered_ks("worker"), tmp_path, SDA, auto=True, old=old) == "continued"
    assert (tmp_path / "disk.ks").exists() and not (tmp_path / "rebooted").exists()
    sent = (tmp_path / "curl").read_text()
    assert '{"id": "aa:bb:cc:dd:ee:ff"}' in sent and "http://192.168.1.10/api/installing" in sent


@pytest.mark.parametrize("old", ["node", "unreadable"])
def test_automatic_install_never_erases_a_node(old, rendered_ks, tmp_path):
    assert run_pre(rendered_ks("worker"), tmp_path, SDA, auto=True, old=old) == "stopped"
    assert (tmp_path / "rebooted").exists() and not (tmp_path / "disk.ks").exists()
    assert "api/installing" in (tmp_path / "curl").read_text()    # so the next boot shows the menu


def test_chosen_install_may_replace_a_node(rendered_ks, tmp_path):
    assert run_pre(rendered_ks("worker"), tmp_path, SDA, old="node") == "continued"
    assert (tmp_path / "disk.ks").exists()


def test_nothing_is_erased_when_it_cannot_be_recorded(rendered_ks, tmp_path):
    assert run_pre(rendered_ks("worker"), tmp_path, SDA, auto=True, server_up=False) == "stopped"
    assert not (tmp_path / "disk.ks").exists()
    assert "did not answer" in (tmp_path / "tty1").read_text()


@pytest.mark.parametrize("role,name", [("worker", "k8s-wk-ddeeff"), ("control-plane", "k8s-cp-ddeeff")])
def test_post_names_the_machine(role, name, rendered_ks, tmp_path):
    root = tmp_path / "root"
    for d in ("etc/ssh/sshd_config.d", "etc/sudoers.d", "etc/systemd/system", "opt", "proc"):
        (root / d).mkdir(parents=True)
    (root / "proc/cmdline").write_text("ip=dhcp BOOTIF=01-AA-bb-cc-dd-ee-ff quiet\n")
    body = re.sub(r"(?<![\w.:/}])/(etc|opt|proc)/", rf"{root}/\1/", script(rendered_ks(role), "post"))
    stubs = "curl() { echo \"$*\" >> %s/curl; }\nsystemctl() { :; }\n" % root
    r = subprocess.run(["bash", "-c", stubs + body], text=True, capture_output=True)
    assert r.returncode == 0, r.stderr
    assert (root / "etc/hostname").read_text().strip() == name
    assert (root / "etc/provision-id").read_text().strip() == "aa:bb:cc:dd:ee:ff"
    for f in ("prepare.sh", "join.sh", "node.env", "operator-crds.yaml",
              "tigera-operator.yaml", "calico.yaml", "k8s-provision.service"):
        assert f"/node/{f}" in (root / "curl").read_text()
