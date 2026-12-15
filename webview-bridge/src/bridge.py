
# SPDX-License-Identifier: GPL-3.0-only
"""Single-use, private stdin/stdout IPC; never log browser or request data."""
import http.client
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit
import zlib

from gate import RESTRICTED, Stop, origin
from runtime import Browser, ParentGone, SandboxRequired, prepare, probe_browser_version
from webview import WebView, configure, resolve_user_agent


def _safe_url(raw):
    if not raw:
        return ''
    try:
        u = urlsplit(str(raw))
        if u.scheme and u.hostname:
            port = f':{u.port}' if u.port else ''
            return f'{u.scheme}://{u.hostname}{port}{u.path or "/"}'
        return u.path or ''
    except ValueError:
        return ''


def _open_event_log():
    log_path = (os.environ.get('LEGADO_EVENT_LOG') or '').strip()
    if not log_path:
        return None
    try:
        parent_dir = os.path.dirname(os.path.abspath(log_path))
        if parent_dir:
            os.makedirs(parent_dir, exist_ok=True)
        flags = os.O_CREAT | os.O_APPEND | os.O_WRONLY | getattr(os, 'O_CLOEXEC', 0)
        return os.open(log_path, flags, 0o600)
    except OSError:
        return None


def _make_emitter(interactive, mode, event_fd=None):
    log_path = (os.environ.get('LEGADO_EVENT_LOG') or '').strip()
    to_stderr = bool(interactive and (mode == 'live' or log_path or os.environ.get('LEGADO_VERBOSE_EVENTS') == '1'))

    def emit(event, **fields):
        if not to_stderr and event_fd is None and not log_path:
            return
        rec = {'ts': int(time.time() * 1000), 'source': 'bridge', 'event': event}
        for k, v in fields.items():
            if k == 'url':
                rec[k] = _safe_url(v)
            elif k == 'title' and isinstance(v, str):
                rec[k] = v.replace('\r', ' ').replace('\n', ' ').strip()[:120]
            else:
                rec[k] = v
        line = json.dumps(rec, ensure_ascii=False, separators=(',', ':')) + '\n'
        if to_stderr:
            try:
                sys.stderr.write(line)
                sys.stderr.flush()
            except OSError:
                pass
        if event_fd is not None:
            try:
                os.write(event_fd, line.encode('utf-8'))
            except OSError:
                pass
        elif log_path:
            try:
                parent_dir = os.path.dirname(os.path.abspath(log_path))
                if parent_dir:
                    os.makedirs(parent_dir, exist_ok=True)
                fd = os.open(log_path, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
                try:
                    os.write(fd, line.encode('utf-8'))
                finally:
                    os.close(fd)
            except OSError:
                pass

    return emit


def main():
    parent = os.getppid()
    start = time.monotonic()
    event_fd = _open_event_log()
    diagnostics = dict(navigations=0, admittedRequests=0, blockedRequests=0, redirectHops=0)
    result = dict(ok=False, status='ERROR', httpStatus=None, finalUrl=None, body=None,
                  jsResult=None, matchedSourceUrl=None, matchedOverrideUrl=None, cookies=[],
                  effectiveUserAgent=None, challenge=dict(detected=False, reason=None, signals=[]),
                  diagnostics=diagnostics)
    browser = None
    watchdog = None
    interactive = False
    emit = lambda *a, **kw: None
    phase = 'sandbox'
    try:
        binary, desktop = prepare(parent)
        phase = 'input'
        raw = sys.stdin.buffer.read()
        if not raw:
            return
        req = json.loads(raw)
        if req['op'] not in ('health', 'getWebViewUA', 'load'):
            raise Stop('ERROR')
        interactive = bool(req.get('interactive'))
        emit = _make_emitter(interactive, req.get('mode', 'offline'), event_fd=event_fd)
        if interactive and desktop is None:
            raise Stop('NO_DESKTOP_DISPLAY')
        timeout_ms = int(req.get('timeoutMs', 0 if interactive else 20000))
        if interactive and timeout_ms <= 0:
            timeout = None
            deadline = None
        else:
            timeout = timeout_ms / 1000
            if timeout <= 0:
                raise Stop('TIMEOUT')
            deadline = time.monotonic() + timeout
        phase = 'launch'
        allow_no_sandbox = False
        if os.environ.get('LEGADO_TEST_ALLOW_NO_SANDBOX') == '1':
            url = req.get('url') or req.get('baseUrl') or ''
            if req['op'] in ('health', 'getWebViewUA') or (url and origin(url)[1] in ('127.0.0.1', '::1')):
                allow_no_sandbox = True
        launch_ua, _, _ = resolve_user_agent(req)
        if not launch_ua:
            launch_ua, _, _ = resolve_user_agent(req, probe_browser_version(binary))
        browser = Browser(binary, desktop=desktop if interactive else None,
                          allow_no_sandbox=allow_no_sandbox, user_agent=launch_ua)
        browser.deadline = deadline
        if timeout is not None:
            if hasattr(signal, 'setitimer') and hasattr(signal, 'ITIMER_REAL'):
                signal.setitimer(signal.ITIMER_REAL, timeout)
            else:
                watchdog = threading.Timer(timeout + 1.0, browser.close)
                watchdog.daemon = True
                watchdog.start()
        version = browser.start(diagnostics)
        emit('browser_launched', pid=browser.proc.pid, display=diagnostics.get('display'),
             useFetch=not (interactive and req.get('mode', 'offline') != 'offline'), timeoutMs=timeout_ms)
        phase = 'profile'
        headers = configure(browser, req, result, version)
        if req['op'] == 'load':
            phase = 'load'
            WebView(browser, req, result, headers, deadline=deadline, emit=emit).load()
        result.update(ok=True, status='OK')
    except ParentGone:
        return
    except Stop as stop:
        result['status'] = stop.status
        if stop.http_status is not None:
            result['httpStatus'] = stop.http_status
        if stop.status in RESTRICTED:
            result['challenge'] = dict(detected=True, reason=stop.status, signals=stop.signals)
    except EOFError:
        if interactive and phase == 'load':
            result['status'] = 'CHALLENGE_REQUIRED'
            result['challenge'] = dict(detected=True, reason='CHALLENGE_REQUIRED', signals=['window_closed'])
        else:
            diagnostics.update(errorStage=phase, errorType='EOFError')
    except SandboxRequired:
        result['status'] = 'BROWSER_SANDBOX_REQUIRED'
    except TimeoutError:
        result['status'] = 'TIMEOUT'
    except (ValueError, LookupError, TypeError, AttributeError, RuntimeError, OSError,
            StopIteration, OverflowError, subprocess.SubprocessError, http.client.HTTPException,
            re.error, zlib.error) as exc:
        # Only static names: exception text may contain tokens, cookies or script output.
        diagnostics.update(errorStage=phase, errorType=type(exc).__name__)
    finally:
        if watchdog is not None:
            watchdog.cancel()
        if browser is not None:
            browser.close()
    diagnostics['durationMs'] = round((time.monotonic() - start) * 1000)
    if interactive:
        cookies = result.get('cookies') or []
        has_cf = any(c.get('name') == 'cf_clearance' and c.get('value') for c in cookies)
        ch = result.get('challenge') or {}
        reason = ch.get('reason') or ((ch.get('signals') or [None])[0])
        emit('interactive_exit', status=result.get('status'), reason=reason,
             errorStage=diagnostics.get('errorStage'), errorType=diagnostics.get('errorType'),
             cookieCount=len(cookies), hasCfClearance=has_cf)
    if event_fd is not None:
        try:
            os.close(event_fd)
        except OSError:
            pass
    try:
        sys.stdout.write(json.dumps(result, separators=(',', ':')) + '\n')
        sys.stdout.flush()
    except BrokenPipeError:
        os._exit(0)


if __name__ == '__main__':
    main()
