
# SPDX-License-Identifier: GPL-3.0-only
"""Disposable browser launcher without bwrap. CDP travels over pipes, never a listening port."""
import ctypes
import glob
import json
import os
from pathlib import Path
import select
import shutil
import signal
import subprocess
import sys
import tempfile
from collections import deque


class ParentGone(BaseException):
    pass


class SandboxRequired(RuntimeError):
    pass


def _terminate(*_):
    raise ParentGone


def _timeout(*_):
    raise TimeoutError


def _prctl(option, value):
    if sys.platform.startswith('linux'):
        if ctypes.CDLL(None, use_errno=True).prctl(option, value, 0, 0, 0):
            raise OSError('prctl')


def _x11_desktop(display, allow_xauth=True):
    value = (display or '').strip()
    if not value.startswith(':'):
        return None
    num = value[1:].split('.')[0]
    if not num.isdigit():
        return None
    sock = f'/tmp/.X11-unix/X{num}'
    if not os.path.exists(sock):
        return None
    xauth = None
    if allow_xauth:
        cand = os.environ.get('XAUTHORITY') or str(Path.home() / '.Xauthority')
        if cand and os.path.isfile(cand) and os.access(cand, os.R_OK):
            xauth = cand
    return dict(kind='x11', display=value, num=num, socket=sock, xauth=xauth)


def detect_desktop():
    if sys.platform == 'darwin':
        return dict(kind='darwin', display='aqua')
    if os.name == 'nt':
        return dict(kind='windows', display='desktop')
    wayland = (os.environ.get('WAYLAND_DISPLAY') or '').strip()
    if wayland:
        if wayland.startswith('/'):
            sock = wayland
        else:
            xdg = (os.environ.get('XDG_RUNTIME_DIR') or '').strip()
            sock = os.path.join(xdg, wayland) if xdg else ''
        if sock and os.path.exists(sock):
            return dict(kind='wayland', display=wayland, socket=sock)
    x11 = _x11_desktop(os.environ.get('DISPLAY'), allow_xauth=True)
    if x11:
        return x11
    return _x11_desktop(os.environ.get('LEGADO_TEST_DESKTOP_DISPLAY'), allow_xauth=False)


def _browser_candidates():
    if os.environ.get('LEGADO_CHROMIUM'):
        yield Path(os.environ['LEGADO_CHROMIUM'])
        return
    if sys.platform == 'darwin':
        for p in (
            '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
            '/Applications/Chromium.app/Contents/MacOS/Chromium',
            '/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge',
        ):
            yield Path(p)
    elif os.name == 'nt':
        roots = [os.environ.get(k) for k in ('PROGRAMFILES', 'PROGRAMFILES(X86)', 'LOCALAPPDATA')]
        rels = (
            'Google/Chrome/Application/chrome.exe',
            'Microsoft/Edge/Application/msedge.exe',
            'Chromium/Application/chrome.exe',
        )
        for root in roots:
            if root:
                for rel in rels:
                    yield Path(root) / rel
    else:
        for name in ('google-chrome', 'google-chrome-stable', 'chromium', 'chromium-browser',
                     'microsoft-edge', 'microsoft-edge-stable'):
            found = shutil.which(name)
            if found:
                yield Path(found)
        for p in ('/usr/bin/google-chrome', '/usr/bin/google-chrome-stable', '/usr/bin/chromium',
                  '/usr/bin/chromium-browser', '/usr/bin/microsoft-edge', '/opt/google/chrome/chrome',
                  '/snap/bin/chromium'):
            yield Path(p)
    cache = Path(os.environ.get('PLAYWRIGHT_BROWSERS_PATH', Path.home() / '.cache/ms-playwright'))
    if cache.is_dir():
        patterns = ('chromium-*/chrome-linux64/chrome', 'chromium-*/chrome-linux/chrome',
                    'chromium-*/chrome-mac*/Chromium.app/Contents/MacOS/Chromium',
                    'chromium-*/chrome-win*/chrome.exe')
        hits = []
        for pat in patterns:
            hits.extend(glob.glob(str(cache / pat)))
        for hit in sorted(hits, reverse=True):
            yield Path(hit)


def find_browser():
    for cand in _browser_candidates():
        try:
            resolved = cand.resolve(strict=True)
        except OSError:
            continue
        if resolved.is_file() and os.access(resolved, os.X_OK):
            return resolved
    raise FileNotFoundError('Chromium/Chrome/Edge not found')


def prepare(parent):
    """Discover browser, detect desktop display, drop Linux root privileges without bwrap."""
    desktop = detect_desktop()
    binary = find_browser()
    if 'headless_shell' in binary.name:
        raise ValueError('full Chromium required')
    if sys.platform.startswith('linux'):
        os.chdir('/')
        if os.geteuid() == 0:
            # Drop root so the browser never runs with uid 0. If the binary lives under
            # a private root directory (e.g. Playwright cache), expose only its directory
            # read-only inside a private mount namespace (no bwrap required).
            dist = binary.parent
            if any((p.stat().st_mode & 0o001) == 0 for p in binary.parents):
                os.unshare(os.CLONE_NEWNS)
                for args in (['--make-rprivate', '/'], ['--bind', str(dist), '/mnt']):
                    subprocess.run(['/usr/bin/mount', '--no-mtab', *args], check=True,
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                binary = Path('/mnt') / binary.name
            os.setgroups([])
            os.setgid(65534)
            os.setuid(65534)
        if desktop and desktop.get('xauth') and not os.access(desktop['xauth'], os.R_OK):
            desktop['xauth'] = None
    if hasattr(signal, 'SIGTERM'):
        signal.signal(signal.SIGTERM, _terminate)
    if hasattr(signal, 'SIGINT'):
        signal.signal(signal.SIGINT, _terminate)
    if hasattr(signal, 'SIGALRM'):
        signal.signal(signal.SIGALRM, _timeout)
    _prctl(36, 1)  # PR_SET_CHILD_SUBREAPER: wait for helper children too.
    _prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG is reset by setuid, so arm it last.
    if os.name != 'nt' and (os.getppid() != parent or parent == 1):
        raise ParentGone
    return binary, desktop


def _launch_spec(binary, profile_dir, desktop=None, no_sandbox=False):
    chrome = [
        str(binary), '--remote-debugging-pipe', f'--user-data-dir={profile_dir}',
        '--no-first-run', '--no-default-browser-check', '--disable-extensions',
        '--disable-background-networking', '--disable-component-update', '--disable-sync',
        '--disable-dev-shm-usage', '--disable-gpu',
    ]
    if no_sandbox:
        chrome.append('--no-sandbox')
    env = {'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'LANG': 'C.UTF-8', 'HOME': profile_dir}
    if sys.platform.startswith('linux'):
        if desktop is None:
            xvfb = shutil.which('xvfb-run') or '/usr/bin/xvfb-run'
            cmd = [
                xvfb, '-s', '-screen 0 1280x1200x24 -nolisten tcp',
                '/bin/sh', '-ec', 'printf "%s\\n" "$DISPLAY"; exec "$@" 3<&0 4>&1 </dev/null >/dev/null',
                'webview', *chrome, '--ozone-platform=x11', '--enable-automation', 'about:blank',
            ]
            return cmd, env, True
        if desktop['kind'] == 'x11':
            env['DISPLAY'] = desktop['display']
            if desktop.get('xauth'):
                env['XAUTHORITY'] = desktop['xauth']
            cmd = [
                '/bin/sh', '-ec', 'printf "%s\\n" "$DISPLAY"; exec "$@" 3<&0 4>&1 </dev/null >/dev/null',
                'webview', *chrome, '--ozone-platform=x11', '--window-size=460,960', 'about:blank',
            ]
            return cmd, env, True
        env['XDG_RUNTIME_DIR'] = os.path.dirname(desktop['socket'])
        env['WAYLAND_DISPLAY'] = os.path.basename(desktop['socket'])
        cmd = [
            '/bin/sh', '-ec', 'printf "%s\\n" "$WAYLAND_DISPLAY"; exec "$@" 3<&0 4>&1 </dev/null >/dev/null',
            'webview', *chrome, '--ozone-platform=wayland', '--window-size=460,960', 'about:blank',
        ]
        return cmd, env, True
    if desktop is not None:
        chrome.append('--window-size=460,960')
    else:
        chrome.append('--enable-automation')
    chrome.append('about:blank')
    cmd = ['/bin/sh', '-ec', 'printf "desktop\\n"; exec "$@" 3<&0 4>&1 </dev/null >/dev/null', 'webview', *chrome]
    return cmd, env, False


class Browser:
    def __init__(self, binary, desktop=None, allow_no_sandbox=False):
        if allow_no_sandbox and os.name != 'nt' and os.geteuid() == 0:
            raise SandboxRequired('refusing --no-sandbox as root')
        self.sequence = 0
        self.session = None
        self.target_id = None
        self.desktop = desktop
        self.no_sandbox = bool(allow_no_sandbox)
        self.buffer = bytearray()
        self.pending = deque()
        self.profile_dir = tempfile.mkdtemp(prefix='legado-wv-')
        os.chmod(self.profile_dir, 0o700)
        self.stderr_path = os.path.join(self.profile_dir, 'stderr.log')
        self._stderr_file = open(self.stderr_path, 'wb')
        cmd, env, self.is_linux = _launch_spec(binary, self.profile_dir, desktop=desktop, no_sandbox=self.no_sandbox)
        self.proc = subprocess.Popen(cmd, start_new_session=True, env=env,
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=self._stderr_file, bufsize=0)

    def _check_sandbox_failure(self):
        if self.no_sandbox or not self.is_linux:
            return
        try:
            self.proc.wait(timeout=1)
        except subprocess.TimeoutExpired:
            pass
        rc = self.proc.returncode
        text = ''
        try:
            text = Path(self.stderr_path).read_text(errors='replace').lower()
        except OSError:
            pass
        if (rc in (-5, 133, 1) or 'sandbox' in text or 'namespace' in text or 'crashpad' in text
                or Path('/proc/sys/kernel/apparmor_restrict_unprivileged_userns').exists()):
            raise SandboxRequired('browser sandbox unavailable')

    def start(self, diagnostics):
        try:
            display = self.proc.stdout.readline(64).decode().strip()
            wayland = self.desktop is not None and self.desktop['kind'] == 'wayland'
            if not display or (self.is_linux and not wayland and not display.startswith(':')):
                self._check_sandbox_failure()
                raise RuntimeError('display')
            diagnostics['display'] = display
            version = self.call('Browser.getVersion')
        except EOFError:
            self._check_sandbox_failure()
            raise
        if 'Headless' in version['product']:
            raise RuntimeError('headed Chromium required')
        if self.desktop is None:
            args = self.call('Browser.getBrowserCommandLine')['arguments']
            if any(a.startswith('--headless') for a in args):
                raise RuntimeError('headed Chromium required')
            if self.is_linux and '--ozone-platform=x11' not in args:
                raise RuntimeError('headed Chromium required')
        targets = self.call('Target.getTargets')['targetInfos']
        target = next(t['targetId'] for t in targets if t['type'] == 'page')
        self.target_id = target
        window = self.call('Browser.getWindowForTarget', targetId=target)
        diagnostics.update(
            headless=False,
            interactive=self.desktop is not None,
            browser=version['product'],
            windowId=window['windowId'],
            uid=os.getuid() if hasattr(os, 'getuid') else None,
            sandbox='none-test' if self.no_sandbox else 'chromium',
            profileMode=oct(os.stat(self.profile_dir).st_mode & 0o777),
        )
        self.session = self.call('Target.attachToTarget', targetId=target, flatten=True)['sessionId']
        return version['product'].split('/')[1]

    def send(self, method, **params):
        self.sequence += 1
        data = {'id': self.sequence, 'method': method, 'params': params}
        if self.session and not method.startswith('Browser.'):
            data['sessionId'] = self.session
        packet = memoryview(json.dumps(data, ensure_ascii=False).encode() + b'\0')
        while packet:
            packet = packet[self.proc.stdin.write(packet):]
        return self.sequence

    def _read(self, timeout=None):
        while True:
            end = self.buffer.find(0)
            if end >= 0:
                message = json.loads(self.buffer[:end])
                del self.buffer[:end + 1]
                return message
            if not select.select([self.proc.stdout], [], [], timeout)[0]:
                return None
            part = os.read(self.proc.stdout.fileno(), 65536)
            if not part:
                raise EOFError('CDP')
            self.buffer.extend(part)

    def call(self, method, **params):
        seq = self.send(method, **params)
        while True:
            message = self._read()
            if message.get('id') == seq:
                if 'error' in message:
                    raise RuntimeError(method)
                return message['result']
            self.pending.append(message)

    def event(self, timeout):
        return self.pending.popleft() if self.pending else self._read(timeout)

    def close(self):
        if hasattr(signal, 'setitimer'):
            signal.setitimer(signal.ITIMER_REAL, 0)
        if hasattr(signal, 'SIGTERM'):
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
        if hasattr(signal, 'SIGINT'):
            signal.signal(signal.SIGINT, signal.SIG_IGN)
        try:
            os.killpg(self.proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        for stream in (self.proc.stdin, self.proc.stdout, self._stderr_file):
            try:
                stream.close()
            except OSError:
                pass
        try:
            self.proc.wait()
        except OSError:
            pass
        if os.name != 'nt':
            try:
                while True:
                    os.waitpid(-1, 0)
            except ChildProcessError:
                pass
        shutil.rmtree(self.profile_dir, ignore_errors=True)
