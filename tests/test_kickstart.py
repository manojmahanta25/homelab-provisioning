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


def run_pre(ks, tmp_path, lsblk):
    """Run %pre with a fake lsblk; a stopped install sleeps, so time out."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "lsblk").write_text(f"#!/bin/sh\ncat <<'X'\n{lsblk}\nX\n")
    (bin_dir / "lsblk").chmod(0o755)
    body = script(ks, "pre").replace("/tmp/", f"{tmp_path}/").replace("/dev/tty1", f"{tmp_path}/tty1")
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
