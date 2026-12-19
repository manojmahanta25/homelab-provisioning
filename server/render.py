"""Turn the settings in .env into the files that machines download."""
import os
import re
import sys
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path

DEFAULTS = {
    "NODE_USER": "kube",
    "WORKER_IPS": "",
    "CONTROL_PLANE_IPS": "",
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

# Names Rocky already uses, so the installer could not create them.
TAKEN_USERS = {"root", "bin", "daemon", "adm", "lp", "sync", "shutdown", "halt", "mail",
               "operator", "games", "ftp", "nobody", "wheel", "users", "sshd", "chrony",
               "dbus", "tss", "disk", "kmem", "tty", "sys", "man", "lock", "audio", "video"}

TAG = (r"v\d+\.\d+\.\d+", "a release tag such as v1.2.3")
PATTERNS = {
    "NODE_USER": (r"[a-z_][a-z0-9_-]{0,30}", "a Linux user name: lowercase letters, digits, - or _"),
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


def parse_range(text):
    """Turn FIRST-LAST, or one address, into both ends. None if it is empty."""
    if not text:
        return None
    first, _, last = text.partition("-")
    first = IPv4Address(first.strip())
    last = IPv4Address(last.strip()) if "-" in text else first
    if last < first:
        raise ValueError(f"{text} ends before it begins")
    return first, last


def _check_ranges(settings, subnet):
    ranges = {}
    for key in ("WORKER_IPS", "CONTROL_PLANE_IPS"):
        try:
            found = parse_range(settings[key])
        except ValueError as e:
            raise ValueError(f"{key}: {e}") from None
        if not found:
            continue
        first, last = found
        if first not in subnet or last not in subnet:
            raise ValueError(f"{key}: {settings[key]} is not inside SUBNET {subnet}")
        for other in ("SERVER_IP", "CLUSTER_VIP"):
            if first <= IPv4Address(settings[other]) <= last:
                raise ValueError(f"{key}: {settings[key]} must not contain {other}")
        ranges[key] = found
    if len(ranges) == 2:
        (a, b), (c, d) = ranges.values()
        if a <= d and c <= b:
            raise ValueError("CONTROL_PLANE_IPS: must not overlap WORKER_IPS")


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
    if settings["NODE_USER"] in TAKEN_USERS:
        raise ValueError(f"NODE_USER: {settings['NODE_USER']} is already used by Rocky")

    subnet = _network(settings, "SUBNET")
    pods = _network(settings, "POD_CIDR")
    services = _network(settings, "SERVICE_CIDR")
    server = _address(settings, "SERVER_IP", subnet)
    if _address(settings, "CLUSTER_VIP", subnet) == server:
        raise ValueError("CLUSTER_VIP: must be different from SERVER_IP")
    _check_ranges(settings, subnet)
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
