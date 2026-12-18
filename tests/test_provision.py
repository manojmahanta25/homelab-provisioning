import subprocess

import pytest

SUMS = """\
# Rocky-{v}-latest-x86_64-minimal.iso: 15918825472 bytes
SHA256 (Rocky-9-latest-x86_64-minimal.iso) = aa01
SHA256 (Rocky-9-latest-x86_64-minimal.torrent) = bb
SHA256 (Rocky-9.9-20261112.0-x86_64-minimal.iso) = cc
SHA256 (Rocky-9.9-x86_64-minimal.iso) = dd01
SHA256 (Rocky-9.9-x86_64-dvd.iso) = ee
SHA256 (Rocky-10.3-x86_64-minimal.iso) = ff01
SHA256 (Rocky-10-latest-x86_64-minimal.iso) = ff02
"""


@pytest.mark.parametrize("version,expected", [
    ("9", "aa01 Rocky-9-latest-x86_64-minimal.iso"),
    ("9.9", "dd01 Rocky-9.9-x86_64-minimal.iso"),
    ("10.3", "ff01 Rocky-10.3-x86_64-minimal.iso"),
    ("10", "ff02 Rocky-10-latest-x86_64-minimal.iso"),
    ("9.8", ""),
])
def test_finds_the_install_image(version, expected):
    r = subprocess.run(["bash", "-c", f". ./provision; find_iso {version}"],
                       input=SUMS, text=True, capture_output=True)
    assert r.stdout.strip() == expected, r.stderr
