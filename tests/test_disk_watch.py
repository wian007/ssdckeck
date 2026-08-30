from ssdcheck.disk_watch import diff_disks


def test_detects_inserted_and_removed():
    events = diff_disks(previous={"sdb"}, current={"sda", "sdb"})
    assert ("inserted", "sda") in events
    events2 = diff_disks(previous={"sda", "sdb"}, current={"sdb"})
    assert ("removed", "sda") in events2
