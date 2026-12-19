import json
import stat
import subprocess
import threading
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import pytest

from join import Cluster, Unavailable, changed_settings, describe, make_server, reset

COMMAND = "kubeadm join 192.168.1.20:6443 --token t --discovery-token-ca-cert-hash sha256:h"
SETTINGS = {"K8S_VERSION": "1.37.4", "POD_CIDR": "10.90.0.0/16", "SERVICE_CIDR": "10.250.0.0/16"}
MAC_A, MAC_B = "aa:bb:cc:dd:ee:01", "aa:bb:cc:dd:ee:02"


@pytest.fixture
def reopen(tmp_path):
    return lambda mint=lambda kubeconfig: COMMAND + "\n": Cluster(tmp_path / "state", mint, SETTINGS)


@pytest.fixture
def cluster(reopen):
    return reopen()


@pytest.fixture
def published(cluster):
    cluster.claim("a")
    cluster.publish("a", "kc", "pki")
    return cluster


RANGES = {**SETTINGS, "WORKER_IPS": "10.8.1.30-10.8.1.39", "CONTROL_PLANE_IPS": "10.8.1.40"}


@pytest.fixture
def ranged(tmp_path):
    return lambda: Cluster(tmp_path / "state", lambda kubeconfig: COMMAND, RANGES)


@pytest.mark.parametrize("address,role", [
    ("10.8.1.29", None), ("10.8.1.30", "worker"), ("10.8.1.39", "worker"),
    ("10.8.1.40", "control-plane"), ("10.8.1.41", None), ("10.8.1.4", None),
])
def test_address_decides_the_role(ranged, address, role):
    assert ranged().automatic_role(MAC_A, address) == role


def test_no_ranges_means_the_menu(cluster):
    assert cluster.automatic_role(MAC_A, "10.8.1.30") is None


def test_a_machine_is_installed_automatically_only_once(ranged, tmp_path):
    c = ranged()
    assert c.automatic_role(MAC_A, "10.8.1.30") == c.automatic_role(MAC_A, "10.8.1.30") == "worker"
    c.installing(MAC_A)
    c.installing(MAC_A)
    assert c.automatic_role(MAC_A, "10.8.1.30") is None
    assert ranged().automatic_role(MAC_A, "10.8.1.40") is None       # after a restart, at any address
    assert c.automatic_role(MAC_B, "10.8.1.30") == "worker"
    reset(tmp_path / "state")
    assert ranged().automatic_role(MAC_A, "10.8.1.30") is None       # and after a reset


def test_no_automatic_control_plane_for_a_cluster_made_elsewhere(ranged):
    c = ranged()
    c.use(KUBECONFIG, VIP)
    assert c.automatic_role(MAC_A, "10.8.1.40") is None
    assert c.automatic_role(MAC_A, "10.8.1.30") == "worker"


def test_boot_answers_are_ipxe_scripts(serve, ranged):
    post = serve(ranged())

    def boot(path):
        try:
            with urllib.request.urlopen(post.url + path) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, None
    assert boot(f"/api/boot/{MAC_A}/10.8.1.30") == (200, "#!ipxe\nset role worker\n")
    assert boot(f"/api/boot/{MAC_A}/10.8.1.99") == (200, "#!ipxe\n")
    assert post("/api/installing", {"id": MAC_A}) == (204, None)
    assert boot(f"/api/boot/{MAC_A}/10.8.1.30") == (200, "#!ipxe\n")
    assert boot(f"/api/boot/{MAC_A}/999.1.1.1")[0] == 400
    assert boot("/api/boot/x/10.8.1.30")[0] == boot("/api/state")[0] == 404
    assert post("/api/installing", {"id": "nope"})[0] == 400


def test_one_initialiser_under_race(cluster):
    with ThreadPoolExecutor(8) as ex:
        got = list(ex.map(cluster.claim, [f"mac{i}" for i in range(8)]))
    assert got.count("init") == 1 and got.count("wait") == 7


def test_same_machine_may_retry(cluster):
    assert [cluster.claim("a"), cluster.claim("b"), cluster.claim("a")] == ["init", "wait", "init"]


def test_claim_survives_restart(cluster, reopen):
    cluster.claim("a")
    assert reopen().claim("b") == "wait"


def test_after_publish_everyone_joins(published, reopen):
    assert published.claim("a") == published.claim("b") == reopen().claim("c") == "join"


def test_only_claimer_publishes(cluster):
    cluster.claim("a")
    with pytest.raises(PermissionError):
        cluster.publish("b", "kc", "pki")
    assert cluster.claim("b") == "wait"


def test_publish_without_claim_is_refused(cluster):
    with pytest.raises(PermissionError):
        cluster.publish("a", "kc", "pki")


def test_publish_can_be_repeated(published):
    published.publish("a", "kc2", "pki2")
    assert published.join("control-plane")["pki"] == "pki2"


def test_worker_never_gets_keys(published):
    assert published.join("worker") == {"command": COMMAND}
    assert published.join("control-plane") == {"command": COMMAND, "pki": "pki"}


def test_token_is_made_with_the_published_kubeconfig(tmp_path):
    seen = []
    c = Cluster(tmp_path, lambda path: seen.append(path.read_text()) or COMMAND, SETTINGS)
    c.claim("a")
    c.publish("a", "kc", "pki")
    c.join("worker")
    assert seen == ["kc"]


def test_secrets_are_private(published, tmp_path):
    files = [f for f in (tmp_path / "state").iterdir() if f.is_file()]
    assert files and all(stat.S_IMODE(f.stat().st_mode) == 0o600 for f in files)


def test_changed_settings(cluster, tmp_path):
    new = {**SETTINGS, "K8S_VERSION": "1.36.8"}
    assert changed_settings(tmp_path / "state", new) == []          # no cluster yet
    cluster.claim("a")
    cluster.publish("a", "kc", "pki")
    assert changed_settings(tmp_path / "state", SETTINGS) == []
    (message,) = changed_settings(tmp_path / "state", new)
    assert "K8S_VERSION" in message and "1.37.4" in message and "1.36.8" in message


@pytest.fixture
def serve():
    servers = []

    def start(cluster):
        server = make_server(cluster, ("127.0.0.1", 0))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)

        def post(path, body):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            url = f"http://127.0.0.1:{server.server_port}{path}"
            try:
                with urllib.request.urlopen(urllib.request.Request(url, data=data)) as r:
                    text = r.read()
                    return r.status, json.loads(text) if text else None
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read())
        post.url = f"http://127.0.0.1:{server.server_port}"
        return post
    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def test_http_whole_story(serve, cluster):
    post = serve(cluster)
    assert post("/api/join", {"role": "worker"}) == (503, {"error": "no cluster yet"})
    assert post("/api/claim", {"id": MAC_A}) == (200, {"action": "init"})
    assert post("/api/claim", {"id": MAC_B}) == (200, {"action": "wait"})
    cluster_body = {"id": MAC_A, "kubeconfig": "kc", "pki": "pki"}
    assert post("/api/cluster", {**cluster_body, "id": MAC_B})[0] == 403
    assert post("/api/cluster", cluster_body) == (204, None)
    assert post("/api/claim", {"id": MAC_B}) == (200, {"action": "join"})
    assert post("/api/join", {"role": "worker"}) == (200, {"command": COMMAND})


@pytest.mark.parametrize("error", [
    subprocess.CalledProcessError(1, "kubeadm", stderr="refused"),
    subprocess.TimeoutExpired("kubeadm", 20),
])
def test_dead_cluster_tells_user_to_reset(serve, reopen, error):
    def mint(kubeconfig):
        raise error
    cluster = reopen(mint)
    cluster.claim(MAC_A)
    cluster.publish(MAC_A, "kc", "pki")
    status, body = serve(cluster)("/api/join", {"role": "worker"})
    assert status == 503 and "./provision reset-cluster" in body["error"]


@pytest.mark.parametrize("path,body", [
    ("/api/claim", b"not json"), ("/api/claim", b"[]"), ("/api/claim", {}),
    ("/api/claim", {"id": "../../etc/passwd"}), ("/api/claim", {"id": 5}),
    ("/api/cluster", {"id": MAC_A}),
    ("/api/join", {"role": "admin"}), ("/api/join", {}),
])
def test_bad_input_is_400(serve, cluster, path, body):
    status, answer = serve(cluster)(path, body)
    assert status == 400 and answer["error"]


def test_unknown_path_is_404(serve, cluster):
    assert serve(cluster)("/api/state", {})[0] == 404


def test_logs_never_contain_secrets(serve, cluster, capfd):
    post = serve(cluster)
    post("/api/claim", {"id": MAC_A})
    post("/api/cluster", {"id": MAC_A, "kubeconfig": "SECRET1", "pki": "SECRET2"})
    post("/api/join", {"role": "control-plane"})
    logged = "".join(capfd.readouterr())
    assert "/api/cluster" in logged
    assert "SECRET" not in logged and "--token" not in logged


def test_describe_and_reset(cluster, tmp_path):
    state = tmp_path / "state"
    assert describe(state) == "No cluster yet. The first control plane will create it."
    cluster.claim("a")
    assert describe(state) == "a is creating the cluster."
    cluster.publish("a", "kc", "pki")
    assert describe(state) == "A cluster exists. It was created by a."
    reset(state)
    assert list(state.iterdir()) == []
    assert cluster.claim("b") == "init"


KUBECONFIG = "clusters:\n- cluster:\n    server: https://192.168.1.5:6443\n"
VIP = "192.168.1.20:6443"


def test_workers_join_an_existing_cluster_through_the_shared_address(tmp_path):
    seen = []
    c = Cluster(tmp_path, lambda path: seen.append(path.read_text()) or COMMAND, SETTINGS)
    c.use(KUBECONFIG, VIP)
    assert c.join("worker") == {"command": COMMAND}
    assert seen == [KUBECONFIG.replace("192.168.1.5:6443", VIP)] * 2
    assert describe(tmp_path) == "A cluster exists. It was created by another setup."
    assert all(stat.S_IMODE(f.stat().st_mode) == 0o600 for f in tmp_path.iterdir())


def test_existing_cluster_gets_no_second_one_and_no_control_planes(cluster):
    cluster.use(KUBECONFIG, VIP)
    assert cluster.claim("a") == "join"
    with pytest.raises(Unavailable, match="only workers"):
        cluster.join("control-plane")


def test_existing_cluster_warns_about_the_version_only(cluster, tmp_path):
    cluster.use(KUBECONFIG, VIP)
    changed = {"K8S_VERSION": "1.36.8", "POD_CIDR": "10.1.0.0/16", "SERVICE_CIDR": "10.2.0.0/16"}
    (message,) = changed_settings(tmp_path / "state", changed)
    assert "K8S_VERSION" in message


@pytest.mark.parametrize("error", [
    subprocess.CalledProcessError(1, "kubeadm", stderr="x509: not trusted\n"),
    subprocess.TimeoutExpired("kubeadm", 20),
])
def test_unusable_existing_cluster_changes_nothing(reopen, tmp_path, error):
    def mint(kubeconfig):
        raise error
    with pytest.raises(ValueError, match=VIP):
        reopen(mint).use(KUBECONFIG, VIP)
    assert list((tmp_path / "state").iterdir()) == []


def test_not_a_kubeconfig_changes_nothing(cluster, tmp_path):
    with pytest.raises(ValueError, match="kubeconfig"):
        cluster.use("hello", VIP)
    assert list((tmp_path / "state").iterdir()) == []


def test_existing_cluster_does_not_replace_a_known_one(published):
    with pytest.raises(ValueError, match="reset-cluster"):
        published.use(KUBECONFIG, VIP)
    assert published.join("control-plane")["pki"] == "pki"
