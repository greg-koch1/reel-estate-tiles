"""Step 1: check the external drive, make the folders and log what this PC has.  python -m aerial.setup"""
import os
import platform
import shutil
import sqlite3
import sys

from . import common


def file_system(drive):
    import ctypes
    fs, kind = ctypes.create_unicode_buffer(64), ctypes.create_unicode_buffer(261)
    if not ctypes.windll.kernel32.GetVolumeInformationW(f'{drive}\\', kind, 261, None, None, None, fs, 64):
        raise SystemExit(f'STOP: drive {drive} is not there.')
    return fs.value


def main():
    drive = common.ROOT.drive
    fs, usage = file_system(drive), shutil.disk_usage(f'{drive}\\')
    free = usage.free / 1e9
    if fs not in ('NTFS', 'exFAT'):
        raise SystemExit(f'STOP: {drive} is {fs}; it must be NTFS or exFAT.')
    if free < 50:
        raise SystemExit(f'STOP: {drive} has {free:.0f} GB free; the test needs at least 50 GB.')
    for f in common.FOLDERS:
        f.mkdir(parents=True, exist_ok=True)
    import psutil
    import rasterio
    log = common.get_log('setup')
    log.info('Drive %s: %s, %.0f GB free of %.0f GB', drive, fs, free, usage.total / 1e9)
    log.info('CPU: %s, %s cores, %s threads; memory %.1f GB', platform.processor(), psutil.cpu_count(False), os.cpu_count(),
             psutil.virtual_memory().total / 2 ** 30)
    log.info('Python %s; rasterio %s; GDAL %s; SQLite %s', sys.version.split()[0], rasterio.__version__, rasterio.__gdal_version__,
             sqlite3.sqlite_version)
    log.info('Folders are ready in %s', common.ROOT)


if __name__ == '__main__':
    main()
