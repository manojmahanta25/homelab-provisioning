"""Decide which control plane creates the cluster, and let the others join it."""
import json
import os
import re
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import IPv4Address
from pathlib import Path

from render import parse_range

ROLES = ("worker", "control-plane")
ROLE_RANGES = {"worker": "WORKER_IPS", "control-plane": "CONTROL_PLANE_IPS"}
MAC = r"([0-9a-f]{2}:){5}[0-9a-f]{2}"
# Settings that only a new cluster can pick up.
CLUSTER_SETTINGS = ("K8S_VERSION", "POD_CIDR", "SERVICE_CIDR")
MAX_BODY = 1_000_000
MINT_ERRORS = (subprocess.CalledProcessError, subprocess.TimeoutExpired)


class Unavailable(Exception):
    """Nothing to join right now; the message tells the user why."""


class Cluster:
    """What is known about the cluster, kept in files so restarts are safe.

    claim       the machine allowed to create the cluster
    cluster     the keys, present once the cluster exists; none if it was
                created elsewhere
    installed   the machines whose disk was erased from here, which are never
                installed by themselves again. Outlives a reset.
    """

    def __init__(self, state_dir, mint, settings):
        self._dir = state_dir
        self._mint = mint
        self._settings = {key: settings[key] for key in CLUSTER_SETTINGS}
        self._ranges = {role: parse_range(settings.get(key, "")) for role, key in ROLE_RANGES.items()}
        self._lock = threading.Lock()
        state_dir.mkdir(parents=True, exist_ok=True)

    def _write(self, name, text):
        temporary = self._dir / f".{name}"
        temporary.unlink(missing_ok=True)
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        temporary.replace(self._dir / name)

    def _read(self, name):
        try:
            return (self._dir / name).read_text()
        except FileNotFoundError:
            return None

    def _installed(self):
        return json.loads(self._read("installed") or "[]")

    def installing(self, machine):
        """Remember a machine just before its disk is erased."""
        with self._lock:
            known = self._installed()
            if machine not in known:
                self._write("installed", json.dumps([*known, machine]))

    def automatic_role(self, machine, address):
        """The role to install without asking, or None to show the menu."""
        address = IPv4Address(address)
        with self._lock:
            known = self._installed()
            cluster = self._read("cluster")
        if machine in known:
            return None
        for role, ends in self._ranges.items():
            if ends and ends[0] <= address <= ends[1]:
                # Erasing a disk for a machine that could never join helps nobody.
                if role == "control-plane" and cluster and not json.loads(cluster)["pki"]:
                    return None
                return role
        return None

    def claim(self, machine):
        with self._lock:
            if self._read("cluster"):
                return "join"
            owner = self._read("claim")
            if owner is None:
                self._write("claim", machine)
                owner = machine
            return "init" if owner == machine else "wait"

    def publish(self, machine, kubeconfig, pki):
        with self._lock:
            if self._read("claim") != machine:
                raise PermissionError("another machine is creating the cluster")
            self._write("kubeconfig", kubeconfig)
            self._write("settings", json.dumps(self._settings))
            # Written last: its presence means the cluster can be joined.
            self._write("cluster", json.dumps({"pki": pki}))

    def use(self, kubeconfig, endpoint):
        """Let workers join a cluster that was not created from here."""
        kubeconfig, found = re.subn(
            r"(?m)^(\s*server:).*$", rf"\1 https://{endpoint}", kubeconfig)
        if not found:
            raise ValueError("that is not a kubeconfig file")
        with self._lock:
            if self._read("claim"):
                raise ValueError("a cluster is already known. To replace it, "
                                 "run ./provision reset-cluster first")
            # Claimed first, so that no control plane creates a cluster meanwhile.
            self._write("claim", "another setup")
            self._write("kubeconfig", kubeconfig)
            try:
                self._mint(self._dir / "kubeconfig")
            except MINT_ERRORS as e:
                for name in ("kubeconfig", "claim"):
                    (self._dir / name).unlink()
                reason = (getattr(e, "stderr", None) or "no answer").strip()
                raise ValueError(f"could not use the cluster at {endpoint}: {reason}") from None
            self._write("settings", json.dumps({"K8S_VERSION": self._settings["K8S_VERSION"]}))
            self._write("cluster", json.dumps({"pki": None}))

    def join(self, role):
        with self._lock:
            cluster = self._read("cluster")
        if not cluster:
            raise Unavailable("no cluster yet")
        pki = json.loads(cluster)["pki"]
        if role == "control-plane" and not pki:
            raise Unavailable("this cluster was created elsewhere, so only workers "
                              "can be added. Install this machine again as a worker")
        try:
            answer = {"command": self._mint(self._dir / "kubeconfig").strip()}
        except MINT_ERRORS:
            raise Unavailable(
                "the cluster is not answering. If it no longer exists, run "
                "./provision reset-cluster on the provisioning server") from None
        if role == "control-plane":
            answer["pki"] = pki
        return answer


def changed_settings(state_dir, settings):
    """Describe each setting that differs from the cluster that exists."""
    try:
        recorded = json.loads((state_dir / "settings").read_text())
    except FileNotFoundError:
        return []
    return [f"{key} is {settings[key]}, but the existing cluster was made with {value}"
            for key, value in recorded.items() if settings[key] != value]


def describe(state_dir):
    """Say in one sentence how far the cluster has got."""
    if not (state_dir / "claim").exists():
        return "No cluster yet. The first control plane will create it."
    owner = (state_dir / "claim").read_text()
    if not (state_dir / "cluster").exists():
        return f"{owner} is creating the cluster."
    return f"A cluster exists. It was created by {owner}."


def reset(state_dir):
    """Forget the cluster, so the next control plane creates a new one."""
    for path in state_dir.iterdir():
        if path.name != "installed":
            path.unlink()


def mint_with_kubeadm(kubeconfig):
    return subprocess.run(
        ["kubeadm", "token", "create", "--ttl", "30m", "--print-join-command",
         "--kubeconfig", str(kubeconfig)],
        check=True, capture_output=True, text=True, timeout=20).stdout


def make_server(cluster, address):
    class Handler(BaseHTTPRequestHandler):
        timeout = 30

        def _reply(self, status, body=None):
            data = b"" if body is None else json.dumps(body).encode()
            self.send_response(status)
            if data:
                self.send_header("Content-Type", "application/json")
            if status != 204:
                self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _body(self):
            length = int(self.headers.get("Content-Length") or 0)
            if not 0 < length <= MAX_BODY:
                raise ValueError("a JSON body is needed")
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise ValueError("the body must be a JSON object")
            return body

        @staticmethod
        def _text(body, key, pattern=r"(?s).+"):
            value = body.get(key)
            if not isinstance(value, str) or not re.fullmatch(pattern, value):
                raise ValueError(f"{key} is missing or not valid")
            return value

        def do_GET(self):
            """Answer the boot menu with a small iPXE script."""
            asked = re.fullmatch(rf"/api/boot/(?P<mac>{MAC})/(?P<ip>[0-9.]{{7,15}})", self.path)
            if not asked:
                return self._reply(404, {"error": "not found"})
            try:
                role = cluster.automatic_role(asked["mac"], asked["ip"])
            except ValueError as e:
                return self._reply(400, {"error": str(e)})
            data = ("#!ipxe\n" + (f"set role {role}\n" if role else "")).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            try:
                if self.path not in ("/api/claim", "/api/cluster", "/api/join", "/api/installing"):
                    return self._reply(404, {"error": "not found"})
                body = self._body()
                if self.path == "/api/join":
                    role = self._text(body, "role", "|".join(ROLES))
                    return self._reply(200, cluster.join(role))
                machine = self._text(body, "id", MAC)
                if self.path == "/api/installing":
                    cluster.installing(machine)
                    return self._reply(204)
                if self.path == "/api/claim":
                    return self._reply(200, {"action": cluster.claim(machine)})
                cluster.publish(machine, self._text(body, "kubeconfig"), self._text(body, "pki"))
                self._reply(204)
            except ValueError as e:
                self._reply(400, {"error": str(e)})
            except PermissionError as e:
                self._reply(403, {"error": str(e)})
            except Unavailable as e:
                self._reply(503, {"error": str(e)})

    return ThreadingHTTPServer(address, Handler)


if __name__ == "__main__":
    from render import load_settings
    loaded = load_settings(os.environ)
    state = Path(os.environ.get("STATE_DIR", "/state"))
    if sys.argv[1:] == ["check"]:
        for line in changed_settings(state, loaded):
            print(f"Warning: {line}.\n  New machines may not be able to join. Change it back, "
                  "upgrade that cluster first, or run ./provision reset-cluster for a new one.")
    elif sys.argv[1:] == ["status"]:
        print(describe(state))
    elif sys.argv[1:] == ["use"]:
        try:
            Cluster(state, mint_with_kubeadm, loaded).use(
                sys.stdin.read(), f"{loaded['CLUSTER_VIP']}:6443")
        except ValueError as error:
            sys.exit(f"Nothing was changed: {error}")
        print("Done. New workers will join this cluster.")
    elif sys.argv[1:] == ["reset"]:
        reset(state)
        print("Done. The next control plane will create a new cluster.")
    else:
        make_server(Cluster(state, mint_with_kubeadm, loaded), ("", 8000)).serve_forever()
