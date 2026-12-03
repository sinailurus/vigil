# -*- coding: utf-8 -*-
from .emmc import (mask_serial, read_identity, read_life, read_partitions, read_zram,
                   LIFE_LABELS, PRE_EOL_LABELS)
from .blockio import read_boot_id, read_dirty, read_diskstats, read_swaps, read_uptime, read_vmstat
from .host import ROLE_LABELS, read_host, read_mounts, resolve_roles

__all__ = [
    "mask_serial", "read_identity", "read_life", "read_partitions", "read_zram",
    "read_boot_id", "read_dirty", "read_diskstats", "read_swaps", "read_uptime", "read_vmstat",
    "read_host", "read_mounts", "resolve_roles",
    "LIFE_LABELS", "PRE_EOL_LABELS", "ROLE_LABELS",
]
