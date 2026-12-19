import re
from pathlib import Path

import pytest

from render import load_settings, render, render_all


@pytest.mark.parametrize("key,value", [
    ("SERVER_IP", ""), ("SERVER_IP", "nope"),
    ("SERVER_IP", "10.99.0.5"),          # outside SUBNET
    ("CLUSTER_VIP", "10.99.0.5"),        # outside SUBNET
    ("CLUSTER_VIP", "192.168.1.10"),     # same as SERVER_IP
    ("POD_CIDR", "192.168.0.0/16"),      # overlaps SUBNET
    ("POD_CIDR", "10.250.0.0/16"),       # overlaps SERVICE_CIDR
    ("POD_CIDR", "10.90.0.0/24"),        # too small
    ("POD_CIDR", "10.90.0.5/16"),        # not a network address
    ("POD_CIDR", "8.8.0.0/16"),          # public
    ("SERVICE_CIDR", "192.168.1.0/24"),  # overlaps SUBNET
    ("SSH_PUBLIC_KEY", "not-a-key"),
    ("SSH_PUBLIC_KEY", "ssh-ed25519 AAAA 'quoted"),
    ("ROCKY_VERSION", "8"), ("ROCKY_VERSION", "latest"),
    ("K8S_VERSION", "1.37"), ("K8S_VERSION", "v1.37.4"), ("K8S_VERSION", "1.32.0"),
    ("CALICO_VERSION", "3.33.1"), ("KUBE_VIP_VERSION", "latest"),
    ("MENU_TIMEOUT", "0"), ("MIN_DISK_GB", "big"),
    ("TIMEZONE", "UTC; reboot"),
    ("NODE_USER", "Kube"), ("NODE_USER", "a b"), ("NODE_USER", "root"), ("NODE_USER", "x;reboot"),
    ("WORKER_IPS", "nope"), ("WORKER_IPS", "192.168.1.39-192.168.1.30"),
    ("WORKER_IPS", "192.168.1.30-"), ("WORKER_IPS", "192.168.1.30-192.168.2.5"),
    ("WORKER_IPS", "192.168.1.5-192.168.1.15"),            # holds SERVER_IP
    ("CONTROL_PLANE_IPS", "192.168.1.20"),                 # is CLUSTER_VIP
])
def test_bad_setting_is_named(settings, key, value):
    with pytest.raises(ValueError, match=key):
        load_settings({**settings, key: value})


def test_ranges_must_not_overlap(settings):
    with pytest.raises(ValueError, match="overlap"):
        load_settings({**settings, "WORKER_IPS": "192.168.1.30-192.168.1.39",
                       "CONTROL_PLANE_IPS": "192.168.1.39-192.168.1.45"})
    load_settings({**settings, "WORKER_IPS": "192.168.1.30 - 192.168.1.39",
                   "CONTROL_PLANE_IPS": "192.168.1.40"})


def test_user_name_is_configurable(settings):
    assert load_settings(settings)["NODE_USER"] == "kube"
    s = {**load_settings({**settings, "NODE_USER": "ops"}), "ROLE": "worker", "PICK_DISK": ""}
    ks = render(Path("templates/node.ks.tmpl").read_text(), s)
    assert "user --name=ops " in ks and "sshkey --username=ops " in ks
    assert "echo 'ops ALL=(ALL) NOPASSWD: ALL' > /etc/sudoers.d/ops" in ks and "kube " not in ks
    assert 'NODE_USER="ops"' in render(Path("templates/node.env.tmpl").read_text(), s)


def test_defaults(settings):
    s = load_settings(settings)
    assert (s["ROCKY_VERSION"], s["K8S_VERSION"]) == ("10", "1.36.8")
    assert (s["POD_CIDR"], s["SERVICE_CIDR"]) == ("10.90.0.0/16", "10.250.0.0/16")


def test_service_cidr_is_configurable(settings):
    assert load_settings({**settings, "SERVICE_CIDR": "10.200.0.0/16"})["SERVICE_CIDR"] == "10.200.0.0/16"


def test_blank_optional_setting_uses_default(settings):
    assert load_settings({**settings, "TIMEZONE": ""})["TIMEZONE"] == "UTC"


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


def test_render_all_writes_every_file(settings, tmp_path):
    templates, node, cache, out = (tmp_path / d for d in ("t", "n", "c", "out"))
    for d in (templates, node, cache):
        d.mkdir()
    (templates / "menu.ipxe.tmpl").write_text("menu @@SERVER_IP@@")
    (templates / "node.ks.tmpl").write_text("role @@ROLE@@\n@@PICK_DISK@@")
    (templates / "node.env.tmpl").write_text("V=@@K8S_VERSION@@")
    (templates / "calico.yaml.tmpl").write_text("cidr: @@POD_CIDR@@")
    (node / "pick-disk.sh").write_bytes(b"pick\r\n")
    (node / "join.sh").write_bytes(b"join\r\n")
    for f in ("operator-crds.yaml", "tigera-operator.yaml"):
        (cache / f).write_text(f)

    render_all(templates, node, cache, out, load_settings(settings))

    assert (out / "menu.ipxe").read_text() == "menu 192.168.1.10"
    assert (out / "ks/worker.cfg").read_text() == "role worker\npick\n"
    assert (out / "ks/control-plane.cfg").read_text() == "role control-plane\npick\n"
    assert (out / "node/join.sh").read_bytes() == b"join\n"
    assert (out / "node/node.env").read_text() == "V=1.36.8"
    assert (out / "node/calico.yaml").read_text() == "cidr: 10.90.0.0/16"
    assert (out / "node/operator-crds.yaml").read_text() == "operator-crds.yaml"
    assert (out / "node/tigera-operator.yaml").read_text() == "tigera-operator.yaml"
