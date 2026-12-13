# SPDX-License-Identifier: GPL-3.0-only
"""Single-use, private stdin/stdout IPC; never log browser or request data."""
import http.client
import json
import os
import re
import signal
import subprocess
import sys
import time
import zlib

from gate import RESTRICTED, Stop
from runtime import Browser, ParentGone, prepare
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
    phase = 'sandbox'
    try:
        distribution = prepare(parent)
        phase = 'input'
        raw = sys.stdin.buffer.read()
        if not raw:
            return
        req = json.loads(raw)
        if req['op'] not in ('health', 'getWebViewUA', 'load'):
            raise Stop('ERROR')
        timeout = int(req.get('timeoutMs', 20000)) / 1000
        if timeout <= 0:
            raise Stop('TIMEOUT')
        phase = 'launch'
        browser = Browser(distribution)
        deadline = time.monotonic() + timeout
        signal.setitimer(signal.ITIMER_REAL, timeout)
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
    except TimeoutError:
        result['status'] = 'TIMEOUT'
    except (ValueError, LookupError, TypeError, AttributeError, RuntimeError, OSError, EOFError,
            StopIteration, OverflowError, subprocess.SubprocessError, http.client.HTTPException,
            re.error, zlib.error) as exc:
        # Only static names: exception text may contain tokens, cookies or script output.
        diagnostics.update(errorStage=phase, errorType=type(exc).__name__)
    finally:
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
