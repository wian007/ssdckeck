import json
from pathlib import Path

import pytest

from ssdcheck.disk_guard import UnsafeDeviceError, assert_safe_to_wipe

FIX = Path(__file__).parent / "fixtures"


def _tree(name):
    return json.loads((FIX / name).read_text())


def test_usb_unmounted_is_safe():
    assert_safe_to_wipe(
        "/dev/sda", tree=_tree("lsblk_usb.json"), denylist={"nvme0n1"}
    )  # geen exception


def test_boot_disk_refused():
    with pytest.raises(UnsafeDeviceError):
        assert_safe_to_wipe("/dev/nvme0n1", tree=_tree("lsblk_boot.json"), denylist={"nvme0n1"})


def test_non_usb_refused():
    tree = {
        "blockdevices": [{"name": "sdb", "tran": "sata", "mountpoints": [None], "children": []}]
    }
    with pytest.raises(UnsafeDeviceError):
        assert_safe_to_wipe("/dev/sdb", tree=tree, denylist=set())


def test_mounted_partition_refused():
    tree = {
        "blockdevices": [
            {
                "name": "sdc",
                "tran": "usb",
                "mountpoints": [None],
                "children": [{"name": "sdc1", "mountpoints": ["/mnt/x"]}],
            }
        ]
    }
    with pytest.raises(UnsafeDeviceError):
        assert_safe_to_wipe("/dev/sdc", tree=tree, denylist=set())
