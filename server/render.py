"""Turn the settings in .env into the files that machines download."""
import os
import re
import sys
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path

DEFAULTS = {
    "TIMEZONE": "UTC",
    "POD_CIDR": "10.90.0.0/16",
    "SERVICE_CIDR": "10.250.0.0/16",
    "MENU_TIMEOUT": "60",
    "MIN_DISK_GB": "20",
    "ROCKY_VERSION": "10",
    "K8S_VERSION": "1.36.8",
    "KUBE_VIP_VERSION": "v1.3.2",
    "CALICO_VERSION": "v3.33.1",
}
REQUIRED = ("SERVER_IP", "SUBNET", "CLUSTER_VIP", "SSH_PUBLIC_KEY")

TAG = (r"v\d+\.\d+\.\d+", "a release tag such as v1.2.3")
PATTERNS = {
    "TIMEZONE": (r"[A-Za-z0-9_+-]+(/[A-Za-z0-9_+-]+)*", "a name such as Europe/London"),
    "MENU_TIMEOUT": (r"[1-9]\d{0,4}", "a number of seconds, at least 1"),
    "MIN_DISK_GB": (r"[1-9]\d{0,5}", "a whole number of GB"),
    "ROCKY_VERSION": (r"(9|10)(\.\d+)?", "9, 10 or an exact release such as 9.8"),
    "K8S_VERSION": (r"1\.\d+\.\d+", "an exact version such as 1.37.4, without a v"),
    "KUBE_VIP_VERSION": TAG,
    "CALICO_VERSION": TAG,
    # The characters allowed here are safe inside kickstart and shell files.
    "SSH_PUBLIC_KEY": (
        r"(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp\d+|sk-[a-z0-9@.-]+) [A-Za-z0-9+/=]+( [\w@.+ -]*)?",
        "one line from a .pub file",
    ),
}


def _network(settings, key):
    try:
        return IPv4Network(settings[key])
    except ValueError as e:
        raise ValueError(f"{key}: {e}") from None


def _address(settings, key, subnet):
    try:
        address = IPv4Address(settings[key])
    except ValueError as e:
        raise ValueError(f"{key}: {e}") from None
    if address not in subnet:
        raise ValueError(f"{key}: {address} is not inside SUBNET {subnet}")
    return address


def load_settings(env):
    """Check the settings and fill in defaults. ValueError names the bad one."""
    settings = {key: (env.get(key) or "").strip() for key in (*REQUIRED, *DEFAULTS)}
    for key in REQUIRED:
        if not settings[key]:
            raise ValueError(f"{key}: must be set in .env")
    for key, default in DEFAULTS.items():
        settings[key] = settings[key] or default
    for key, (pattern, hint) in PATTERNS.items():
        if not re.fullmatch(pattern, settings[key]):
            raise ValueError(f"{key}: {settings[key]!r} must be {hint}")

    subnet = _network(settings, "SUBNET")
    pods = _network(settings, "POD_CIDR")
    services = _network(settings, "SERVICE_CIDR")
    server = _address(settings, "SERVER_IP", subnet)
    if _address(settings, "CLUSTER_VIP", subnet) == server:
        raise ValueError("CLUSTER_VIP: must be different from SERVER_IP")
    if not pods.is_private or not 8 <= pods.prefixlen <= 22:
        raise ValueError(f"POD_CIDR: {pods} must be a private network from /8 to /22")
    if not services.is_private or not 12 <= services.prefixlen <= 24:
        raise ValueError(f"SERVICE_CIDR: {services} must be a private network from /12 to /24")
    if services.overlaps(subnet):
        raise ValueError(f"SERVICE_CIDR: {services} overlaps SUBNET {subnet}")
    for key, other in (("SUBNET", subnet), ("SERVICE_CIDR", services)):
        if pods.overlaps(other):
            raise ValueError(f"POD_CIDR: {pods} overlaps {key} {other}")

    major, minor, _ = settings["K8S_VERSION"].split(".")
    if int(minor) < 33:
        raise ValueError("K8S_VERSION: 1.33.0 or newer is needed")
    settings["K8S_MINOR"] = f"{major}.{minor}"
    settings["ROCKY_MAJOR"] = settings["ROCKY_VERSION"].split(".")[0]
    return settings


def _lf(text):
    return text.replace("\r\n", "\n")


def render(text, settings):
    """Replace every @@NAME@@ and use LF line endings."""
    def value(match):
        if match[1] not in settings:
            raise ValueError(f"unknown placeholder {match[0]}")
        return settings[match[1]]
    return re.sub(r"@@([A-Z0-9_]+)@@", value, _lf(text))


def render_all(templates, node, cache, out, settings):
    """Write everything the web server offers, apart from Rocky itself."""
    def read(path):
        return path.read_bytes().decode()

    files = {"menu.ipxe": render(read(templates / "menu.ipxe.tmpl"), settings)}
    pick_disk = _lf(read(node / "pick-disk.sh"))
    for role in ("worker", "control-plane"):
        values = {**settings, "ROLE": role, "PICK_DISK": pick_disk}
        files[f"ks/{role}.cfg"] = render(read(templates / "node.ks.tmpl"), values)
    for name in ("node.env", "calico.yaml"):
        files[f"node/{name}"] = render(read(templates / f"{name}.tmpl"), settings)
    for path in node.iterdir():
        files[f"node/{path.name}"] = _lf(read(path))
    for name in ("operator-crds.yaml", "tigera-operator.yaml"):
        files[f"node/{name}"] = _lf(read(cache / name))

    for name, text in files.items():
        target = out / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(text.encode())


if __name__ == "__main__":
    try:
        loaded = load_settings(os.environ)
        if sys.argv[1:] == ["settings"]:
            print("\n".join(f"{k}={v}" for k, v in loaded.items() if k != "SSH_PUBLIC_KEY"))
        else:
            render_all(*(Path(arg) for arg in sys.argv[1:5]), loaded)
    except ValueError as error:
        sys.exit(f"Problem with the settings: {error}")
