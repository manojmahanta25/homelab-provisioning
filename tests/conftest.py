import pytest


@pytest.fixture
def settings():
    return {
        "SERVER_IP": "192.168.1.10",
        "SUBNET": "192.168.1.0/24",
        "CLUSTER_VIP": "192.168.1.20",
        "SSH_PUBLIC_KEY": "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExample admin@example",
    }
