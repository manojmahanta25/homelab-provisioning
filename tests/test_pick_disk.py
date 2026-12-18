import subprocess

import pytest


def disk(name, gb, type="disk", rm=0, tran="sata", ro=0):
    return (f'NAME="{name}" SIZE="{gb * 10**9}" TYPE="{type}" '
            f'RM="{rm}" TRAN="{tran}" RO="{ro}"')


def pick(disks):
    return subprocess.run(["bash", "node/pick-disk.sh", "20"], text=True,
                          input="".join(d + "\n" for d in disks), capture_output=True)


@pytest.mark.parametrize("disks,expected", [
    ([disk("sda", 100)], "sda"),
    ([disk("nvme0n1", 500, tran="nvme")], "nvme0n1"),
    ([disk("vda", 40, tran="")], "vda"),
    ([disk("sda", 100), disk("sdb", 32, tran="usb")], "sda"),
    ([disk("sda", 100), disk("sdb", 64, rm=1)], "sda"),
    ([disk("sda", 100), disk("sdb", 64, ro=1)], "sda"),
    ([disk("sda", 100), disk("sdb", 8)], "sda"),            # under 20 GB
    ([disk("sda", 100), disk("zram0", 30, tran="")], "sda"),
    ([disk("vda", 40), disk("sr0", 12, type="rom")], "vda"),
    ([disk("sda", 20)], "sda"),                             # exactly the minimum
])
def test_picks_only_disk(disks, expected):
    r = pick(disks)
    assert (r.returncode, r.stdout.strip(), r.stderr) == (0, expected, "")


def test_two_disks_stop():
    r = pick([disk("sda", 100), disk("sdb", 200)])
    assert r.returncode == 1 and r.stdout == ""
    assert "sda" in r.stderr and "sdb" in r.stderr


@pytest.mark.parametrize("disks", [[], [disk("sda", 8)], [disk("sdb", 64, tran="usb")]])
def test_no_disk_stops(disks):
    r = pick(disks)
    assert r.returncode == 1 and r.stdout == ""
    assert "No usable disk" in r.stderr
