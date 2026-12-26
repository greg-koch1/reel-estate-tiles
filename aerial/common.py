"""Folders, logging without secrets, downloads with retries, keeping the PC awake, and running a step in the background."""
import ctypes
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(os.environ.get('AERIAL_ROOT', r'E:\TopoTrout-Aerial'))
COUNTY = ROOT / 'larimer'
LIST, SOURCES, WORK, ARCHIVES, REPORT = (COUNTY / n for n in ('list', 'sources', 'work', 'archives', 'report'))
LOGS, VIEWER, TMP = ROOT / 'logs', ROOT / 'viewer', ROOT / 'tmp'
FOLDERS = [LIST, SOURCES, WORK, ARCHIVES, REPORT, LOGS, VIEWER, TMP]
# the WebP qualities to make: 75 unless a step gets --quality. Worker processes and the steps finish.py starts read it from the environment
QUALITIES = tuple(int(q) for q in os.environ.get('AERIAL_QUALITY', '75').split(','))
ZOOMS = (17, 18, 19)

# everything after "?" in a signed address is the access token; GDAL puts whole addresses in its error messages
_SIGNED = re.compile(r'(\.tiff?)\?[^\s\'"<>)]+', re.I)
_PARTS = re.compile(r'\b(sig|skoid|sktid|skt|ske|sks|skv|st|se|sp|sv|sr)=[^&\s\'"]+')


def redact(text):
    return _PARTS.sub(r'\1=...', _SIGNED.sub(r'\1?...', str(text)))


class _Redacting(logging.Formatter):
    def format(self, record):
        return redact(super().format(record))


def quality_option(ap):
    ap.add_argument('--quality', type=int, nargs='+', metavar='Q', help='WebP qualities to make, for example --quality 75 85 (default: 75)')


def use_quality(chosen):
    """Make these qualities, here and in the processes this one starts. Returns the arguments that ask another step for the same."""
    global QUALITIES
    if chosen:
        QUALITIES = tuple(dict.fromkeys(chosen))
        os.environ['AERIAL_QUALITY'] = ','.join(map(str, QUALITIES))
    return [] if QUALITIES == (75,) else ['--quality', *map(str, QUALITIES)]


def use_tmp():
    """Python's temporary files go to the external drive (the PMTiles writer makes one as large as the archive)."""
    TMP.mkdir(parents=True, exist_ok=True)
    os.environ['TMP'] = os.environ['TEMP'] = str(TMP)
    tempfile.tempdir = str(TMP)


def get_log(name):
    log = logging.getLogger(f'aerial.{name}')
    if not log.handlers:
        LOGS.mkdir(parents=True, exist_ok=True)
        fmt = _Redacting('%(asctime)s %(levelname)s %(message)s', '%Y-%m-%d %H:%M:%S')
        for h in (logging.StreamHandler(sys.stdout), logging.FileHandler(LOGS / f'{name}.log', encoding='utf-8')):
            h.setFormatter(fmt)
            log.addHandler(h)
        log.setLevel(logging.INFO)
        log.propagate = False
    return log


def write_json(path, data, indent=1):
    tmp = Path(f'{path}.part')
    tmp.write_text(json.dumps(data, indent=indent, ensure_ascii=False), encoding='utf-8')
    os.replace(tmp, path)


def read_json(path, default=None):
    path = Path(path)
    return json.loads(path.read_text(encoding='utf-8')) if path.exists() else default


def request(method, url, tries=6, sleep=time.sleep, session=None, **kw):
    """An HTTP request with retries. Waits longer after each failure, and as long as the server asks on 429 and 503."""
    import requests
    kw.setdefault('timeout', 90)
    wait = 2.0
    for n in range(tries):
        after = None
        try:
            r = (session or requests).request(method, url, **kw)
            if r.status_code < 400:
                return r
            err = f'HTTP {r.status_code}'
            if r.status_code not in (408, 429, 500, 502, 503, 504):
                raise RuntimeError(redact(f'{err} from {url}'))
            after = r.headers.get('Retry-After')
        except requests.RequestException as e:
            err = redact(e)
        if n + 1 < tries:
            sleep(min(120.0, float(after) if after and after.isdigit() else wait))
            wait *= 2
    raise RuntimeError(redact(f'{url}: {err} after {tries} tries'))


def cached(path, make):
    """The bytes in path, or make() saved there first. A half-written file never gets the final name."""
    path = Path(path)
    if not path.exists():
        data = make()
        path.parent.mkdir(parents=True, exist_ok=True)
        part = Path(f'{path}.part')
        part.write_bytes(data)
        os.replace(part, path)
    return path.read_bytes()


@contextmanager
def keep_awake():
    """The PC doesn't go to sleep inside this block. It changes no setting: the request ends with the process."""
    k = getattr(ctypes, 'windll', None)
    if k:
        k.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001)  # ES_CONTINUOUS | ES_SYSTEM_REQUIRED
    try:
        yield
    finally:
        if k:
            k.kernel32.SetThreadExecutionState(0x80000000)


def only_one(folder, module):
    """Stop if this step is already running, else note that this process runs it."""
    import psutil
    note = Path(folder) / 'running.txt'
    try:
        p = psutil.Process(int(note.read_text()))
        busy = p.pid != os.getpid() and module in p.cmdline()
    except (OSError, ValueError, psutil.Error):
        busy = False
    if busy:
        raise SystemExit(f'{module} is already running (process {p.pid}). Its progress is in {LOGS}.')
    note.write_text(str(os.getpid()))


def network_bytes():
    """Bytes received by each of the PC's real network adapters (all programs; WSL's virtual adapter would count twice)."""
    import psutil
    return {n: c.bytes_recv for n, c in psutil.net_io_counters(pernic=True).items()
            if not re.search(r'vEthernet|Loopback|Virtual|Bluetooth', n, re.I)}


class Received:
    """Call it for the bytes received since it was made. Windows starts an adapter's count again at 0 when the Wi-Fi drops,
    so this adds up the steps between calls instead of comparing the end with the start."""
    def __init__(self, read=network_bytes):
        self.read, self.last, self.total = read, read(), 0

    def __call__(self):
        now = self.read()
        for name, count in now.items():
            before = self.last.get(name, 0)
            self.total += count - before if count >= before else count
        self.last.update(now)
        return self.total


def background(module, args):
    """Run `python -m module args` on its own, so it keeps going when this window or conversation closes. Returns its process id."""
    LOGS.mkdir(parents=True, exist_ok=True)
    out = LOGS / f'{module.split(".")[-1]}.out.txt'
    code = Path(__file__).resolve().parent.parent
    inner = f'""{sys.executable}" -u -m {module} {" ".join(args)} > "{out}" 2>&1"'
    # Windows starts it for us (WMI), so it isn't a child of the program this ran in
    ps = ("$s = New-CimInstance -ClassName Win32_ProcessStartup -ClientOnly -Property @{ShowWindow=[uint16]0}; "
          "$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments "
          "@{CommandLine=$env:AERIAL_CMD; CurrentDirectory=$env:AERIAL_DIR; ProcessStartupInformation=$s}; "
          "if ($r.ReturnValue -ne 0) { exit 1 }; $r.ProcessId")
    env = dict(os.environ, AERIAL_CMD=f'cmd.exe /d /s /c {inner}', AERIAL_DIR=str(code))
    r = subprocess.run(['powershell.exe', '-NoProfile', '-Command', ps], env=env, capture_output=True, text=True, cwd=str(code))
    if r.returncode:
        raise SystemExit(f'Could not start it in the background: {r.stderr.strip()}')
    print(f'Started in the background (process {r.stdout.strip()}). Progress: {out}')
    return int(r.stdout.strip())
