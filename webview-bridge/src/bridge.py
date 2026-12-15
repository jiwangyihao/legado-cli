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
import zlib

from gate import RESTRICTED, Stop, origin
from runtime import Browser, ParentGone, SandboxRequired, prepare
from webview import WebView, configure


def main():
    parent = os.getppid()
    start = time.monotonic()
    diagnostics = dict(navigations=0, admittedRequests=0, blockedRequests=0, redirectHops=0)
    result = dict(ok=False, status='ERROR', httpStatus=None, finalUrl=None, body=None,
                  jsResult=None, matchedSourceUrl=None, matchedOverrideUrl=None, cookies=[],
                  effectiveUserAgent=None, challenge=dict(detected=False, reason=None, signals=[]),
                  diagnostics=diagnostics)
    browser = None
    watchdog = None
    interactive = False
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
        if interactive and desktop is None:
            raise Stop('NO_DESKTOP_DISPLAY')
        timeout = int(req.get('timeoutMs', 20000)) / 1000
        if timeout <= 0:
            raise Stop('TIMEOUT')
        phase = 'launch'
        allow_no_sandbox = False
        if os.environ.get('LEGADO_TEST_ALLOW_NO_SANDBOX') == '1':
            url = req.get('url') or req.get('baseUrl') or ''
            if req['op'] in ('health', 'getWebViewUA') or (url and origin(url)[1] in ('127.0.0.1', '::1')):
                allow_no_sandbox = True
        browser = Browser(binary, desktop=desktop if interactive else None, allow_no_sandbox=allow_no_sandbox)
        deadline = time.monotonic() + timeout
        browser.deadline = deadline
        if hasattr(signal, 'setitimer') and hasattr(signal, 'ITIMER_REAL'):
            signal.setitimer(signal.ITIMER_REAL, timeout)
        else:
            watchdog = threading.Timer(timeout + 1.0, browser.close)
            watchdog.daemon = True
            watchdog.start()
        version = browser.start(diagnostics)
        phase = 'profile'
        headers = configure(browser, req, result, version)
        if req['op'] == 'load':
            phase = 'load'
            WebView(browser, req, result, headers, deadline=deadline).load()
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
    try:
        sys.stdout.write(json.dumps(result, separators=(',', ':')) + '\n')
        sys.stdout.flush()
    except BrokenPipeError:
        os._exit(0)


if __name__ == '__main__':
    main()
