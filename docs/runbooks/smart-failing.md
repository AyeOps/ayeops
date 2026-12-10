# SMART health check failing

The drive's own health self-assessment (`smartctl -H`) reports a failure. The drive predicts
that it will fail; treat its data as at risk now.

An NVMe drive whose only critical warning is the temperature one (`critical_warning = 2`, bit
1) does not raise this alert: `smartctl -H` fails on any critical warning bit, including a drive
that is merely too hot or too cold, or whose sensor reads wrong. That case goes to
`nvme-temperature-warning` and `disk-temperature-high` instead. The other bits (spare below
threshold, reliability degraded, read-only, volatile memory backup failed) still page here.

## What to do

1. Read the critical warning first: `sudo smartctl -a /dev/<device>` shows `Critical Warning`,
   or query `smartctl_device_critical_warning`. If the value is 2 together with another bit
   (6, 10, 18 and so on), treat it as a real failure; check the temperature as well
   (`nvme-temperature-warning`).
2. Check that the latest backup of everything on the drive is complete and restorable.
3. `sudo smartctl -a /dev/<device>`: read the failing attributes and the error log.
4. Copy the data off (`ddrescue` for a degraded drive) and replace the drive. On RAID or ZFS,
   replace the member and let it resilver.
5. Do not run long self-tests on a failing drive before the data is safe: they add wear.
