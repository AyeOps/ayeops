# NVMe temperature warning

An NVMe drive has held bit 1 of its critical warning (`smartctl_device_critical_warning`, value
2 or any value with that bit) for an hour: its sensor reads above the over-temperature threshold
or below the under-temperature one. The drive is not failing; a hot drive throttles and ages
faster, a cold reading is usually a wrong sensor. When the temperature bit is the only one, the
SMART health panel of `AyeOps / Hosts` shows the drive as «Temperature warning» and the portal's
Disks block as a yellow «SMART temperature warning», not as failing.

## What to do

1. `sudo smartctl -a /dev/<device>`: `Temperature`, `Warning Comp. Temperature Time` and the
   thresholds; `sudo nvme id-ctrl /dev/<device>` shows `wctemp`, `cctemp` and `mntmt` in kelvin
   (273 is 0 °C).
2. Compare with the rest of the box: `sensors` for the CPU and chipset, the room. A drive at
   or below 0 °C next to a CPU at 30 °C has a broken sensor, not a cold room.
3. Too hot: follow `disk-temperature-high` (airflow, heatsink, fan curve).
4. A sensor known to read wrong: add the drive's `device` label (for example `nvme0`) to
   `ignore_temperature` of the `smart` module of that host. Its temperature series then carry
   `temperature_sensor="ignored"`, and this alert and `disk-temperature-high` skip the drive.
   The other critical warning bits still page `smart-failing` (temperature together with
   another bit as well); only the temperature bit alone stays quiet. The trade-off is accepted:
   a drive listed in `ignore_temperature` that really overheats raises no alert at all, so list
   a drive only after step 2 showed its sensor wrong, and take it off the list when the drive is
   replaced.
