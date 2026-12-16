
# SPDX-License-Identifier: GPL-3.0-only
"""Disposable browser launcher without bwrap. CDP travels over pipes, never a listening port."""
import base64
import ctypes
import glob
import hashlib
import json
import os
from pathlib import Path
import re
import select
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time
from collections import deque


def _is_windows():
    return os.name == 'nt' or sys.platform == 'win32'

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
    if os.environ.get('LEGADO_TEST_NO_DESKTOP') == '1':
        return None
    if sys.platform == 'darwin':
        return dict(kind='darwin', display='aqua')
    if _is_windows():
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
    elif _is_windows():
        for name in ('chrome.exe', 'msedge.exe', 'chromium.exe'):
            found = shutil.which(name)
            if found:
                yield Path(found)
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
    cache_dirs = []
    if os.environ.get('PLAYWRIGHT_BROWSERS_PATH'):
        cache_dirs.append(Path(os.environ['PLAYWRIGHT_BROWSERS_PATH']))
    if _is_windows() and os.environ.get('LOCALAPPDATA'):
        cache_dirs.append(Path(os.environ['LOCALAPPDATA']) / 'ms-playwright')
    cache_dirs.append(Path.home() / '.cache/ms-playwright')
    patterns = ('chromium-*/chrome-linux64/chrome', 'chromium-*/chrome-linux/chrome',
                'chromium-*/chrome-mac*/Chromium.app/Contents/MacOS/Chromium',
                'chromium-*/chrome-win*/chrome.exe')
    hits = []
    for cache in cache_dirs:
        if cache.is_dir():
            for pat in patterns:
                hits.extend(glob.glob(str(cache / pat)))
    for hit in sorted(set(hits), reverse=True):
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


def _win_file_version(binary):
    try:
        ver = ctypes.windll.version
        path = str(binary)
        size = ver.GetFileVersionInfoSizeW(path, None)
        if not size:
            return None
        buf = ctypes.create_string_buffer(size)
        if not ver.GetFileVersionInfoW(path, 0, size, buf):
            return None
        ptr = ctypes.c_void_p()
        length = ctypes.c_uint()
        if not ver.VerQueryValueW(buf, '\\', ctypes.byref(ptr), ctypes.byref(length)):
            return None
        if not ptr.value or length.value < 16:
            return None
        sig, _, ms, ls = struct.unpack('<IIII', ctypes.string_at(ptr.value, 16))
        if sig != 0xFEEF04BD:
            return None
        parts = (ms >> 16, ms & 0xFFFF, ls >> 16, ls & 0xFFFF)
        return '.'.join(str(p) for p in parts) if any(parts) else None
    except Exception:
        return None


def probe_browser_version(binary):
    """Return host Chromium/Chrome/Edge version string before launch, or None."""
    if _is_windows():
        ver = _win_file_version(binary)
        if ver:
            return ver
        try:
            parent = Path(binary).parent
            versions = []
            for entry in parent.iterdir():
                if entry.is_dir() and re.fullmatch(r'\d+\.\d+\.\d+\.\d+', entry.name):
                    versions.append((tuple(int(p) for p in entry.name.split('.')), entry.name))
            if versions:
                return max(versions)[1]
        except OSError:
            pass
        return None
    try:
        proc = subprocess.run([str(binary), '--version'], stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              text=True, timeout=3)
        if proc.returncode == 0 and proc.stdout:
            m = re.search(r'(\d+\.\d+\.\d+\.\d+)', proc.stdout)
            if m:
                return m.group(1)
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def prepare(parent):
    """Discover browser, detect desktop display, drop Linux root privileges without bwrap."""
    desktop = detect_desktop()
    binary = find_browser()
    if 'headless_shell' in binary.name:
        raise ValueError('full Chromium required')
    if sys.platform.startswith('linux'):
        os.chdir('/')
        if hasattr(os, 'geteuid') and os.geteuid() == 0:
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
    if not _is_windows() and (os.getppid() != parent or parent == 1):
        raise ParentGone
    return binary, desktop


def _windows_env(profile_dir):
    keep = ('SYSTEMROOT', 'WINDIR', 'COMSPEC', 'PATH', 'PATHEXT', 'PROGRAMFILES', 'PROGRAMFILES(X86)',
            'COMMONPROGRAMFILES', 'LOCALAPPDATA', 'APPDATA', 'USERPROFILE', 'HOMEDRIVE', 'HOMEPATH',
            'TEMP', 'TMP', 'OS', 'NUMBER_OF_PROCESSORS', 'PROCESSOR_ARCHITECTURE', 'SESSIONNAME')
    env = {k: os.environ[k] for k in keep if k in os.environ}
    env.setdefault('PATH', os.environ.get('PATH', ''))
    env['HOME'] = profile_dir
    return env


def _launch_spec(binary, profile_dir, desktop=None, no_sandbox=False, user_agent=None):
    use_ws = _is_windows()
    chrome = [
        str(binary), '--remote-debugging-port=0' if use_ws else '--remote-debugging-pipe',
        f'--user-data-dir={profile_dir}',
        '--no-first-run', '--no-default-browser-check',
        '--disable-blink-features=AutomationControlled',
    ]
    if user_agent and str(user_agent).strip():
        chrome.append(f'--user-agent={str(user_agent).strip()}')
    if desktop is None:
        chrome.extend([
            '--disable-extensions', '--disable-background-networking',
            '--disable-component-update', '--disable-sync',
            '--disable-dev-shm-usage', '--disable-gpu',
        ])
    if no_sandbox:
        chrome.append('--no-sandbox')
    if use_ws:
        chrome.append('--do-not-de-elevate')
        if desktop is not None:
            chrome.append('--window-size=480,920')
        else:
            chrome.append('--enable-automation')
        chrome.append('about:blank')
        return chrome, _windows_env(profile_dir), False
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
                'webview', *chrome, '--ozone-platform=x11', '--window-size=480,920', 'about:blank',
            ]
            return cmd, env, True
        env['XDG_RUNTIME_DIR'] = os.path.dirname(desktop['socket'])
        env['WAYLAND_DISPLAY'] = os.path.basename(desktop['socket'])
        cmd = [
            '/bin/sh', '-ec', 'printf "%s\\n" "$WAYLAND_DISPLAY"; exec "$@" 3<&0 4>&1 </dev/null >/dev/null',
            'webview', *chrome, '--ozone-platform=wayland', '--window-size=480,920', 'about:blank',
        ]
        return cmd, env, True
    if desktop is not None:
        chrome.append('--window-size=480,920')
    else:
        chrome.append('--enable-automation')
    chrome.append('about:blank')
    cmd = ['/bin/sh', '-ec', 'printf "desktop\\n"; exec "$@" 3<&0 4>&1 </dev/null >/dev/null', 'webview', *chrome]
    return cmd, env, False


class _LocalCdpWebSocket:
    """Minimal RFC 6455 client over 127.0.0.1 for Windows --remote-debugging-port=0."""

    GUID = '258EAFA5-E914-47DA-95CA-C5AB0DC85B11'

    def __init__(self, port, path, timeout=10.0):
        self.sock = socket.create_connection(('127.0.0.1', int(port)), timeout=timeout)
        self.rx = bytearray()
        key = base64.b64encode(os.urandom(16)).decode('ascii')
        req = (
            f'GET {path} HTTP/1.1\r\n'
            f'Host: 127.0.0.1:{port}\r\n'
            'Upgrade: websocket\r\n'
            'Connection: Upgrade\r\n'
            f'Sec-WebSocket-Key: {key}\r\n'
            'Sec-WebSocket-Version: 13\r\n\r\n'
        ).encode('ascii')
        self.sock.sendall(req)
        buf = bytearray()
        while b'\r\n\r\n' not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise EOFError('CDP')
            buf.extend(chunk)
        head, rest = bytes(buf).split(b'\r\n\r\n', 1)
        self.rx.extend(rest)
        lines = head.decode('latin1').split('\r\n')
        if not lines or ' 101 ' not in lines[0]:
            raise RuntimeError('CDP handshake')
        hdrs = {k.lower().strip(): v.strip() for ln in lines[1:] if ':' in ln for k, v in [ln.split(':', 1)]}
        expected = base64.b64encode(hashlib.sha1((key + self.GUID).encode('ascii')).digest()).decode('ascii')
        if hdrs.get('sec-websocket-accept') != expected:
            raise RuntimeError('CDP handshake')
        self.sock.settimeout(timeout)

    def _send_frame(self, opcode, payload):
        mask = os.urandom(4)
        n = len(payload)
        header = bytearray([0x80 | (opcode & 0x0F)])
        if n < 126:
            header.append(0x80 | n)
        elif n < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack('!H', n))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack('!Q', n))
        header.extend(mask)
        masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
        self.sock.settimeout(10.0)
        self.sock.sendall(bytes(header) + masked)

    def send_text(self, text):
        self._send_frame(0x1, text.encode('utf-8'))

    def _fill(self, timeout, deadline):
        wait = timeout
        if deadline is not None:
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise TimeoutError()
            wait = rem if wait is None else min(wait, rem)
        self.sock.settimeout(wait)
        try:
            chunk = self.sock.recv(65536)
        except (TimeoutError, BlockingIOError):
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError()
            return False
        if not chunk:
            raise EOFError('CDP')
        self.rx.extend(chunk)
        return True

    def _pop_frame(self):
        if len(self.rx) < 2:
            return None
        b0, b1 = self.rx[0], self.rx[1]
        fin = bool(b0 & 0x80)
        opcode = b0 & 0x0F
        masked = bool(b1 & 0x80)
        length = b1 & 0x7F
        pos = 2
        if length == 126:
            if len(self.rx) < pos + 2:
                return None
            length = struct.unpack('!H', self.rx[pos:pos + 2])[0]
            pos += 2
        elif length == 127:
            if len(self.rx) < pos + 8:
                return None
            length = struct.unpack('!Q', self.rx[pos:pos + 8])[0]
            pos += 8
        mask = None
        if masked:
            if len(self.rx) < pos + 4:
                return None
            mask = bytes(self.rx[pos:pos + 4])
            pos += 4
        if len(self.rx) < pos + length:
            return None
        payload = bytes(self.rx[pos:pos + length])
        del self.rx[:pos + length]
        if mask:
            payload = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
        return fin, opcode, payload

    def recv_text(self, timeout=None, deadline=None):
        fragments = []
        while True:
            frame = self._pop_frame()
            if frame is None:
                if not self._fill(timeout, deadline):
                    return None
                continue
            fin, opcode, payload = frame
            if opcode == 0x8:
                raise EOFError('CDP')
            if opcode == 0x9:
                self._send_frame(0xA, payload)
                continue
            if opcode == 0xA:
                continue
            if opcode in (0x1, 0x0):
                fragments.append(payload)
                if fin:
                    return b''.join(fragments).decode('utf-8')

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


class Browser:
    def __init__(self, binary, desktop=None, allow_no_sandbox=False, user_agent=None):
        if allow_no_sandbox and not _is_windows() and hasattr(os, 'geteuid') and os.geteuid() == 0:
            raise SandboxRequired('refusing --no-sandbox as root')
        self.sequence = 0
        self.session = None
        self.target_id = None
        self.desktop = desktop
        self.no_sandbox = bool(allow_no_sandbox)
        self.deadline = None
        self.ws = None
        self.buffer = bytearray()
        self.pending = deque()
        self.on_event = None
        self.profile_dir = tempfile.mkdtemp(prefix='legado-wv-')
        try:
            os.chmod(self.profile_dir, 0o700)
        except OSError:
            pass
        self.stderr_path = os.path.join(self.profile_dir, 'stderr.log')
        self._stderr_file = open(self.stderr_path, 'wb')
        cmd, env, self.is_linux = _launch_spec(binary, self.profile_dir, desktop=desktop,
                                               no_sandbox=self.no_sandbox, user_agent=user_agent)
        self.use_ws = _is_windows()
        if self.use_ws:
            flags = getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)
            self.proc = subprocess.Popen(cmd, creationflags=flags, env=env,
                                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                         stderr=self._stderr_file)
        else:
            self.proc = subprocess.Popen(cmd, start_new_session=True, env=env,
                                         stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=self._stderr_file, bufsize=0)
    def _wait_ws_endpoint(self):
        active_port = Path(self.profile_dir) / 'DevToolsActivePort'
        limit = self.deadline if self.deadline is not None else (time.monotonic() + 15.0)
        while time.monotonic() < limit:
            try:
                if active_port.is_file():
                    lines = [ln.strip() for ln in active_port.read_text(errors='replace').splitlines() if ln.strip()]
                    if len(lines) >= 2 and lines[0].isdigit() and lines[1].startswith('/'):
                        return int(lines[0]), lines[1]
            except OSError:
                pass
            try:
                text = Path(self.stderr_path).read_text(errors='replace')
                m = re.search(r'DevTools listening on ws://127\.0\.0\.1:(\d+)(/devtools/\S+)', text)
                if m:
                    return int(m.group(1)), m.group(2)
            except OSError:
                pass
            rc = self.proc.poll()
            if rc is not None and rc != 0:
                raise EOFError('CDP')
            time.sleep(0.05)
        raise TimeoutError()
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

    def _focus_windows_browser(self, width=480, height=920):
        if os.name != 'nt':
            return
        try:
            user32 = ctypes.windll.user32
            user32.IsWindowVisible.argtypes = [ctypes.c_void_p]
            user32.GetClassNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
            user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
            user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
            user32.SetWindowPos.argtypes = [
                ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint
            ]
            user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
            wnd_enum_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
            matches = []

            def _cb(hwnd, _lparam):
                if not user32.IsWindowVisible(hwnd):
                    return True
                cls_buf = ctypes.create_unicode_buffer(256)
                user32.GetClassNameW(hwnd, cls_buf, 256)
                if cls_buf.value != 'Chrome_WidgetWin_1':
                    return True
                wpid = ctypes.c_ulong()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(wpid))
                if wpid.value == self.proc.pid:
                    matches.append(hwnd)
                return True

            cb = wnd_enum_proc(_cb)
            for _ in range(10):
                matches.clear()
                user32.EnumWindows(cb, 0)
                if matches:
                    break
                time.sleep(0.05)
            if not matches:
                return
            hwnd = matches[0]
            sw = user32.GetSystemMetrics(0)
            sh = user32.GetSystemMetrics(1)
            w = min(width, sw) if sw > 0 else width
            h = min(height, sh) if sh > 0 else height
            x = max(0, (sw - w) // 2) if sw > 0 else 100
            y = max(0, (sh - h) // 2) if sh > 0 else 50
            user32.ShowWindow(hwnd, 9)
            user32.SetWindowPos(hwnd, ctypes.c_void_p(-1), x, y, w, h, 0x0040)
            user32.SetWindowPos(hwnd, ctypes.c_void_p(-2), x, y, w, h, 0x0040)
            user32.SetForegroundWindow(hwnd)
        except Exception:
            pass

    def start(self, diagnostics):
        try:
            if self.use_ws:
                port, ws_path = self._wait_ws_endpoint()
                rem = max(0.5, (self.deadline - time.monotonic()) if self.deadline is not None else 10.0)
                self.ws = _LocalCdpWebSocket(port, ws_path, timeout=rem)
                display = 'desktop'
            else:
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
        if os.name == 'nt' and self.desktop is not None:
            self._focus_windows_browser()
        return version['product'].split('/')[1]
    def is_alive(self):
        if self.ws is not None:
            return True
        return self.proc.poll() is None

    def send(self, method, session_id=None, **params):
        self.sequence += 1
        data = {'id': self.sequence, 'method': method, 'params': params}
        sid = self.session if session_id is None else session_id
        if sid and not method.startswith('Browser.'):
            data['sessionId'] = sid
        text = json.dumps(data, ensure_ascii=False)
        if self.ws is not None:
            self.ws.send_text(text)
            return self.sequence
        packet = memoryview(text.encode() + b'\0')
        while packet:
            packet = packet[self.proc.stdin.write(packet):]
        return self.sequence

    def _read(self, timeout=None):
        if self.ws is not None:
            raw = self.ws.recv_text(timeout=timeout, deadline=self.deadline)
            return None if raw is None else json.loads(raw)
        while True:
            end = self.buffer.find(0)
            if end >= 0:
                message = json.loads(self.buffer[:end])
                del self.buffer[:end + 1]
                return message
            wait = timeout
            if self.deadline is not None:
                rem = self.deadline - time.monotonic()
                if rem <= 0:
                    raise TimeoutError()
                wait = rem if wait is None else min(wait, rem)
            if not select.select([self.proc.stdout], [], [], wait)[0]:
                if self.deadline is not None and time.monotonic() >= self.deadline:
                    raise TimeoutError()
                return None
            part = os.read(self.proc.stdout.fileno(), 65536)
            if not part:
                raise EOFError('CDP')
            self.buffer.extend(part)
    def call(self, method, session_id=None, **params):
        seq = self.send(method, session_id=session_id, **params)
        while True:
            message = self._read()
            if message.get('id') == seq:
                if 'error' in message:
                    raise RuntimeError(method)
                return message['result']
            cb = getattr(self, 'on_event', None)
            if cb is not None and cb(message):
                continue
            self.pending.append(message)

    def event(self, timeout):
        return self.pending.popleft() if self.pending else self._read(timeout)

    def close(self):
        if hasattr(signal, 'setitimer') and hasattr(signal, 'ITIMER_REAL'):
            signal.setitimer(signal.ITIMER_REAL, 0)
        if hasattr(signal, 'SIGTERM'):
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
        if hasattr(signal, 'SIGINT'):
            signal.signal(signal.SIGINT, signal.SIG_IGN)
        if self.ws is not None:
            try:
                self.send('Browser.close')
                self.ws.recv_text(timeout=0.15)
            except Exception:
                pass
            self.ws.close()
            self.ws = None
        if _is_windows() or not hasattr(os, 'killpg') or not hasattr(signal, 'SIGKILL'):
            if self.proc.poll() is None:
                try:
                    subprocess.run(['taskkill', '/F', '/T', '/PID', str(self.proc.pid)],
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, timeout=5)
                except (OSError, subprocess.SubprocessError):
                    try:
                        self.proc.terminate()
                        self.proc.kill()
                    except OSError:
                        pass
        else:
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        for stream in (self.proc.stdin, self.proc.stdout, self._stderr_file):
            if stream is None:
                continue
            try:
                stream.close()
            except OSError:
                pass
        try:
            self.proc.wait(timeout=5)
        except (OSError, subprocess.SubprocessError):
            pass
        if not _is_windows():
            try:
                while True:
                    os.waitpid(-1, 0)
            except ChildProcessError:
                pass
        shutil.rmtree(self.profile_dir, ignore_errors=True)
