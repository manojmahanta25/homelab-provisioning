import base64
import io
import os
import subprocess
import tarfile
import threading
from pathlib import Path

import pytest

from join import Cluster, make_server
from render import load_settings, render

COMMAND = "kubeadm join 192.168.1.20:6443 --token abcdef.0123 --discovery-token-ca-cert-hash sha256:00ff"
MAC, OTHER = "aa:bb:cc:dd:ee:01", "aa:bb:cc:dd:ee:02"
PKI = ["ca.crt", "ca.key", "sa.key", "sa.pub", "front-proxy-ca.crt",
       "front-proxy-ca.key", "etcd/ca.crt", "etcd/ca.key"]

STUBS = {
    # Records the call, then leaves behind the files the real command would.
    "kubeadm": r"""
echo "kubeadm $*" >> "$ROOT/calls"
k=$ROOT/etc/kubernetes
vip=$k/manifests/kube-vip.yaml
case $1 in
  init)
    cp "$vip" "$ROOT/vip-during-init" || true
    [ ! -e "$ROOT/fail-init" ] || exit 1
    mkdir -p $k/pki/etcd
    for f in %s; do echo "$f" > "$k/pki/$f"; done
    echo admin > $k/admin.conf; echo super > $k/super-admin.conf ;;
  join)
    [ ! -e "$ROOT/fail-join" ] || exit 1
    [ ! -e "$vip" ] || echo "kube-vip manifest was there too early" >> "$ROOT/calls"
    [ ! -e $k/pki/ca.key ] || echo "keys present" >> "$ROOT/calls"
    mkdir -p $k/manifests; echo admin > $k/admin.conf; echo kubelet > $k/kubelet.conf ;;
  reset) rm -rf $k/manifests $k/pki $k/*.conf ;;
esac
""" % " ".join(PKI),
    "kubectl": """
echo "kubectl $*" >> "$ROOT/calls"
[ ! -e "$ROOT/fail-kubectl" ] || exit 1
""",
    "ctr": """
echo "ctr $*" >> "$ROOT/calls"
case "$*" in *"manifest pod"*) cat <<YAML
# $*
    volumeMounts:
    - mountPath: /etc/kubernetes/admin.conf
  volumes:
  - hostPath:
      path: /etc/kubernetes/admin.conf
YAML
esac
""",
    "ip": "echo 'default via 192.168.1.1 dev eth7 proto dhcp src 192.168.1.50 metric 100'",
    "chown": ":",
    "sleep": ":",
}


class Node:
    def __init__(self, tmp_path, settings):
        self.root = tmp_path / "root"
        bin_dir = tmp_path / "bin"
        for d in (bin_dir, self.root / "etc/kubernetes/manifests", self.root / "opt/provision",
                  self.root / "home/provision"):
            d.mkdir(parents=True)
        for name, body in STUBS.items():
            (bin_dir / name).write_text("#!/bin/bash\n" + body)
            (bin_dir / name).chmod(0o755)
        root = self.root

        class Recording(Cluster):
            def publish(self, *args):
                super().publish(*args)
                with (root / "calls").open("a") as f:
                    f.write("published\n")

        loaded = load_settings(settings)
        self.cluster = Recording(tmp_path / "state", lambda kubeconfig: COMMAND, loaded)
        self.server = make_server(self.cluster, ("127.0.0.1", 0))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        env = {**loaded, "SERVER_IP": f"127.0.0.1:{self.server.server_port}"}
        (root / "opt/provision/node.env").write_text(
            render(Path("templates/node.env.tmpl").read_text(), env))
        (root / "etc/provision-id").write_text(MAC + "\n")
        self.env = {**os.environ, "ROOT": str(root), "PATH": f"{bin_dir}:{os.environ['PATH']}"}

    def run(self, role):
        (self.root / "etc/provision-role").write_text(role + "\n")
        return subprocess.run(["bash", "node/join.sh"], env=self.env, text=True,
                              capture_output=True, timeout=60)

    @property
    def calls(self):
        path = self.root / "calls"
        return path.read_text().splitlines() if path.exists() else []

    @property
    def done(self):
        return (self.root / "var/lib/provision/done").exists()

    def existing_cluster(self):
        tar = io.BytesIO()
        with tarfile.open(fileobj=tar, mode="w:gz") as t:
            for name in PKI:
                info = tarfile.TarInfo(name)
                info.size = len(name)
                t.addfile(info, io.BytesIO(name.encode()))
        self.cluster.claim(OTHER)
        self.cluster.publish(OTHER, "kc", base64.b64encode(tar.getvalue()).decode())
        (self.root / "calls").unlink()


@pytest.fixture
def node(tmp_path, settings):
    n = Node(tmp_path, settings)
    yield n
    n.server.shutdown()
    n.server.server_close()


def test_worker_joins(node):
    node.existing_cluster()
    r = node.run("worker")
    assert r.returncode == 0, r.stderr
    assert node.calls == [COMMAND]
    assert node.done


def test_worker_waits_on_503(node):
    r = node.run("worker")
    assert r.returncode == 1
    assert node.calls == [] and not node.done
    assert "no cluster yet" in r.stdout + r.stderr


def test_first_cp_inits_then_publishes(node):
    r = node.run("control-plane")
    assert r.returncode == 0, r.stderr
    wanted = ["kubeadm init", "operator-crds.yaml", "kubectl wait", "tigera-operator.yaml",
              "calico.yaml", "published"]
    positions = [next(i for i, c in enumerate(node.calls) if w in c) for w in wanted]
    assert positions == sorted(positions)
    assert node.done
    assert node.cluster.claim(OTHER) == "join"
    assert (node.root / "home/provision/.kube/config").read_text() == "admin\n"


def test_second_cp_gets_the_published_keys(node):
    assert node.run("control-plane").returncode == 0
    pki = node.cluster.join("control-plane")["pki"]
    with tarfile.open(fileobj=io.BytesIO(base64.b64decode(pki))) as t:
        assert sorted(t.getnames()) == sorted(PKI)


def test_second_cp_joins(node):
    node.existing_cluster()
    r = node.run("control-plane")
    assert r.returncode == 0, r.stderr
    joined = node.calls.index(f"{COMMAND} --control-plane")
    assert node.calls[joined + 1] == "keys present"
    assert not any("too early" in c for c in node.calls)
    key = node.root / "etc/kubernetes/pki/etcd/ca.key"
    assert key.read_text() == "etcd/ca.key"
    assert (node.root / "etc/kubernetes/manifests/kube-vip.yaml").exists()
    assert node.done


def test_waiting_cp_does_nothing(node):
    node.cluster.claim(OTHER)
    r = node.run("control-plane")
    assert r.returncode == 1
    assert node.calls == [] and not node.done


def test_failed_init_resets(node):
    (node.root / "fail-init").touch()
    r = node.run("control-plane")
    assert r.returncode == 1
    assert any(c.startswith("kubeadm reset -f") for c in node.calls)
    assert "published" not in node.calls and not node.done
    (node.root / "fail-init").unlink()
    assert node.run("control-plane").returncode == 0


def test_interrupted_init_is_cleaned_before_retry(node):
    """Power lost during init: files are there, but nothing says it finished."""
    (node.root / "etc/kubernetes/admin.conf").write_text("half")
    assert node.run("control-plane").returncode == 0
    commands = [c.split()[1] for c in node.calls if c.startswith("kubeadm")]
    assert commands[:2] == ["reset", "init"]


def test_failed_join_resets(node):
    node.existing_cluster()
    (node.root / "fail-join").touch()
    assert node.run("worker").returncode == 1
    assert node.calls[-1].startswith("kubeadm reset -f") and not node.done


def test_retry_after_failed_publish_skips_init(node):
    (node.root / "fail-kubectl").touch()
    assert node.run("control-plane").returncode == 1
    assert not node.done
    (node.root / "fail-kubectl").unlink()
    r = node.run("control-plane")
    assert r.returncode == 0, r.stderr
    assert sum(c.startswith("kubeadm init") for c in node.calls) == 1
    assert "published" in node.calls


def test_kube_vip_uses_admin_conf_after_init(node):
    assert node.run("control-plane").returncode == 0
    during = (node.root / "vip-during-init").read_text()
    assert "      path: /etc/kubernetes/super-admin.conf\n" in during
    # kube-vip always reads this path inside its container.
    assert "mountPath: /etc/kubernetes/admin.conf\n" in during
    after = (node.root / "etc/kubernetes/manifests/kube-vip.yaml").read_text()
    assert "/etc/kubernetes/admin.conf" in after and "super-admin" not in after
    assert "--interface eth7" in after and "--address 192.168.1.20" in after


def test_init_config_follows_settings(node):
    assert node.run("control-plane").returncode == 0
    config = (node.root / "opt/provision/kubeadm.yaml").read_text()
    for text in ("kubernetesVersion: v1.36.8", "controlPlaneEndpoint: 192.168.1.20:6443",
                 "podSubnet: 10.90.0.0/16", "serviceSubnet: 10.250.0.0/16", "mode: nftables"):
        assert text in config


def test_unexpected_join_command_is_refused(node):
    node.existing_cluster()
    node.cluster._mint = lambda kubeconfig: "rm -rf /"
    assert node.run("worker").returncode == 1
    assert node.calls == []


def test_unit_retries_until_done():
    unit = Path("node/k8s-provision.service").read_text()
    for line in ("ConditionPathExists=!/var/lib/provision/done", "Restart=on-failure",
                 "RestartSec=20", "StartLimitIntervalSec=0"):
        assert line in unit.splitlines()
    assert unit.index("prepare.sh") < unit.index("join.sh")


def test_shell_scripts_are_clean():
    scripts = [*Path("node").glob("*.sh"), *Path("pve").glob("*.sh"), *Path("tests").glob("*.sh")]
    if Path("provision").exists():
        scripts.append(Path("provision"))
    r = subprocess.run(["shellcheck", *scripts], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout
