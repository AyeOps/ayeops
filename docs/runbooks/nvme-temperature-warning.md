# NVMe temperature warning

An NVMe drive has held bit 1 of its critical warning (`smartctl_device_critical_warning`, value
2 or any value with that bit) for an hour: its sensor reads above the over-temperature threshold
or below the under-temperature one. The drive is not failing; a hot drive throttles and ages
faster, a cold reading is usually a wrong sensor.

## What to do

1. `sudo smartctl -a /dev/<device>`: `Temperature`, `Warning Comp. Temperature Time` and the
   thresholds; `sudo nvme id-ctrl /dev/<device>` shows `wctemp`, `cctemp` and `mntmt` in kelvin
   (273 is 0 °C).
2. Compare with the rest of the box: `sensors` for the CPU and chipset, the room. A drive at
   or below 0 °C next to a CPU at 30 °C has a broken sensor, not a cold room.
3. Too hot: follow `disk-temperature-high` (airflow, heatsink, fan curve).
4. A sensor known to read wrong: add the drive's `device` label (for example `nvme0`) to
   `ignore_temperature` of the `smart` module of that host. Its temperature series then carry
   `temperature_sensor="ignored"`, and this alert and `disk-temperature-high` skip the drive;
   `smart-failing` still watches it.
