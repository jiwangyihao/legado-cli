# SPDX-License-Identifier: GPL-3.0-only
"""One disposable, networkless X11 browser. CDP is a pipe, never a listening port."""
import ctypes
import json
import os
from pathlib import Path
import select
import signal
import subprocess
from collections import deque


class ParentGone(BaseException):
    pass


def _terminate(*_):
    raise ParentGone


def _timeout(*_):
    raise TimeoutError


def _prctl(option, value):
    if ctypes.CDLL(None, use_errno=True).prctl(option, value, 0, 0, 0):
        raise OSError('prctl')


def prepare(parent):
    """Make the Playwright distribution visible without exposing a private home."""
    cache = Path(os.environ.get('PLAYWRIGHT_BROWSERS_PATH', Path.home() / '.cache/ms-playwright'))
    binary = Path(os.environ.get('LEGADO_CHROMIUM', cache / 'chromium-1255/chrome-linux64/chrome')).resolve(strict=True)
    if binary.name != 'chrome' or not os.access(binary, os.X_OK):
        raise ValueError('full Chromium required')
    distribution = binary.parent
    os.chdir('/')
    if os.getuid() == 0:
        # Only this process sees the temporary mount. No chmod, staging copy or host mount.
        os.unshare(os.CLONE_NEWNS)
        for args in (['--make-rprivate', '/'], ['--bind', distribution, '/mnt']):
            subprocess.run(['/usr/bin/mount', '--no-mtab', *args], check=True,
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        distribution = Path('/mnt')
        os.setgroups([])
        os.setgid(65534)
        os.setuid(65534)
    signal.signal(signal.SIGTERM, _terminate)
    signal.signal(signal.SIGINT, _terminate)
    signal.signal(signal.SIGALRM, _timeout)
    _prctl(36, 1)  # PR_SET_CHILD_SUBREAPER: wait for namespace helpers too.
    _prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG is reset by setuid, so arm it last.
    if os.getppid() != parent or parent == 1:
        raise ParentGone
    return distribution


def command(distribution):
    # Ubuntu restricts nested user namespaces. Use a *mandatory* outer sandbox:
    # no host networking, capabilities, nested userns, home, X server or writable binds.
    return [
        '/usr/bin/bwrap', '--unshare-all', '--unshare-user', '--disable-userns',
        '--cap-drop', 'ALL', '--die-with-parent', '--hostname', 'webview',
        '--ro-bind', '/usr', '/usr', '--symlink', 'usr/bin', '/bin',
        '--symlink', 'usr/lib', '/lib', '--symlink', 'usr/lib64', '/lib64',
        '--ro-bind', '/etc/fonts', '/etc/fonts', '--ro-bind', '/etc/passwd', '/etc/passwd',
        '--ro-bind', '/etc/group', '/etc/group', '--ro-bind-try', '/etc/ld.so.cache', '/etc/ld.so.cache',
        '--ro-bind', distribution, '/chromium', '--proc', '/proc', '--dev', '/dev',
        '--tmpfs', '/tmp', '--chdir', '/tmp', '--',
        '/usr/bin/xvfb-run', '-s', '-screen 0 1280x1200x24 -nolisten tcp',
        '/bin/sh', '-ec', 'printf "%s\\n" "$DISPLAY"; exec "$@" 3<&0 4>&1 </dev/null >/dev/null',
        'webview', '/chromium/chrome', '--ozone-platform=x11', '--remote-debugging-pipe',
        '--enable-automation', '--user-data-dir=/tmp/profile', '--no-sandbox',
        '--no-first-run', '--no-default-browser-check', '--disable-extensions',
        '--disable-background-networking', '--disable-component-update', '--disable-sync',
        '--disable-dev-shm-usage', '--disable-gpu', 'about:blank',
    ]


class Browser:
    def __init__(self, distribution):
        self.sequence = 0
        self.session = None
        self.buffer = bytearray()
        self.pending = deque()
        self.proc = subprocess.Popen(command(distribution), start_new_session=True,
                                     env={'HOME': '/tmp', 'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'},
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, bufsize=0)

    def start(self, diagnostics):
        display = self.proc.stdout.readline(32).decode().strip()
        if not display.startswith(':'):
            raise RuntimeError('display')
        diagnostics['display'] = display
        version = self.call('Browser.getVersion')
        args = self.call('Browser.getBrowserCommandLine')['arguments']
        if (any(a.startswith('--headless') for a in args) or 'Headless' in version['product']
                or args[0] != '/chromium/chrome' or '--ozone-platform=x11' not in args):
            raise RuntimeError('headed Chromium required')
        targets = self.call('Target.getTargets')['targetInfos']
        target = next(t['targetId'] for t in targets if t['type'] == 'page')
        window = self.call('Browser.getWindowForTarget', targetId=target)
        diagnostics.update(headless=False, browser=version['product'], windowId=window['windowId'],
                           uid=os.getuid(), sandbox='bubblewrap')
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
        # Kill only our fresh process namespace, including Xvfb and detached renderers.
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        try:
            os.killpg(self.proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        self.proc.stdin.close()
        self.proc.stdout.close()
        self.proc.wait()
        try:
            while True:
                os.waitpid(-1, 0)
        except ChildProcessError:
            pass
