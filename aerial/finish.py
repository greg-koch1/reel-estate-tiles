"""Everything from here to the report: cut what is left, pack, check, report.  python -m aerial.finish --background

It waits for a cutting run that is already going. After a restart, run it again: every part skips what is done."""
import argparse
import subprocess
import sys
import time

import psutil

from . import common

AGAIN = r'cd $HOME\topotrout-aerial\code; ..\venv\Scripts\python.exe -m aerial.finish --background'


def running(folder, module):
    """True while the process noted in folder is running that step."""
    try:
        return module in psutil.Process(int((folder / 'running.txt').read_text())).cmdline()
    except (OSError, ValueError, psutil.Error):
        return False


def finish(step, busy, log, sleep=time.sleep, tries=6):
    """step(module) runs one step and returns its exit code; busy() is True while another cutting run is going."""
    while busy():
        sleep(30)
    for n in range(tries):  # the internet or the drive may be away for a while
        if step('aerial.cut') == 0:
            break
        log.warning('Cutting stopped early (try %d of %d).', n + 1, tries)
        if n + 1 == tries:
            return 'aerial.cut'
        sleep(600)
    for module in ('aerial.pack', 'aerial.report'):
        if step(module):
            return module
    return None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--background', action='store_true', help='run on its own, so this window can close')
    common.quality_option(ap)
    a = ap.parse_args(argv)
    same = common.use_quality(a.quality)
    if a.background:
        common.background('aerial.finish', same)
        print(f'To carry on after a restart or a stop:\n  {AGAIN}')
        return 0
    common.only_one(common.LOGS, 'aerial.finish')
    log = common.get_log('finish')

    def step(module):
        log.info('Starting %s', module)
        t = time.time()
        code = subprocess.call([sys.executable, '-u', '-m', module])
        log.info('%s ended with code %d after %.0f minutes', module, code, (time.time() - t) / 60)
        return code
    with common.keep_awake():
        log.info('Waiting for the cutting to end')
        stuck = finish(step, lambda: running(common.WORK, 'aerial.cut'), log)
    if stuck:
        log.error('STOPPED at %s. See its log. To carry on:  %s', stuck, AGAIN)
        return 1
    log.info('ALL DONE. The report is %s', common.REPORT / 'report.md')
    return 0


if __name__ == '__main__':
    sys.exit(main())
