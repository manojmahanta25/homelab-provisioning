from pathlib import Path

import pytest

from render import load_settings, render


@pytest.fixture
def menu(settings):
    return render(Path("templates/menu.ipxe.tmpl").read_text(), load_settings(settings))


def section(script, label):
    return script.split(f"\n:{label}\n")[1].split("\n:")[0]


def test_menu(menu):
    assert menu.startswith("#!ipxe\n")
    items = [line for line in menu.splitlines() if line.startswith("item ")]
    assert items == ["item worker Kubernetes Worker",
                     "item control-plane Kubernetes Control Plane",
                     "item local Boot from local disk"]
    assert "choose --timeout 60000 --default local role || goto local" in menu
    assert "iseq ${role} local && goto local ||" in menu


def test_install_boots_the_chosen_profile(menu):
    install = section(menu, "install")
    assert "http://192.168.1.10/rocky/10/images/pxeboot/vmlinuz" in install
    assert "inst.stage2=http://192.168.1.10/rocky/10" in install
    assert "inst.ks=http://192.168.1.10/ks/${role}.cfg" in install
    assert "BOOTIF=01-${netX/mac:hexhyp}" in install
    assert "initrd=initrd.img" in install          # UEFI needs it


def test_versions_and_timeout_follow_settings(settings):
    s = load_settings({**settings, "ROCKY_VERSION": "10", "MENU_TIMEOUT": "5"})
    menu = render(Path("templates/menu.ipxe.tmpl").read_text(), s)
    assert "/rocky/10/images/" in menu and "--timeout 5000 " in menu


def test_server_is_asked_before_the_menu(menu):
    start = menu.split("\n:auto\n")[0]
    assert "chain --autofree http://192.168.1.10/api/boot/${netX/mac}/${netX/ip} ||\n" in start
    assert "isset ${role} && goto auto || goto menu" in start


def test_automatic_install_can_be_stopped_and_is_marked(menu):
    auto = section(menu, "auto")
    assert "ERASES" in auto
    assert auto.index("&& goto menu ||") < auto.index("set auto provision.auto") < auto.index("goto install")
    assert section(menu, "menu").startswith("clear auto ||\n")     # a person chose: not automatic
    assert "${auto} || goto failed" in section(menu, "install")


def test_local_never_installs(menu):
    local = section(menu, "local")
    assert "sanboot --no-describe --drive 0x80" in local
    assert "exit 0" in local
    assert "kernel" not in local


def test_chain_leaves_ipxe_after_local_choice(settings):
    lines = render(Path("boot/chain.ipxe").read_text(), settings).splitlines()
    chain = lines.index("chain http://192.168.1.10/menu.ipxe || goto wait")
    # Reporting failure to UEFI makes it try the next boot entry: the disk.
    assert lines[chain + 1] == "exit 1"


def test_tftp_never_serves_dhcp():
    conf = Path("boot/dnsmasq.conf").read_text()
    assert "port=0" in conf and "enable-tftp" in conf and "dhcp" not in conf
