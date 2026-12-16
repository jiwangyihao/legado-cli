
# SPDX-License-Identifier: GPL-3.0-only
"""Sole network path for paused CDP requests. No proxy, retries or auto-redirect."""
import codecs
import base64
import http.client
import json
import re
import time
from urllib.parse import urlsplit
import zlib


class Stop(Exception):
    def __init__(self, status, *signals, http_status=None):
        self.status = status
        self.signals = list(signals)
        self.http_status = http_status


PASSIVE_WAIT_SIGNALS = {
    '_cf_chl_opt': r'_cf_chl_opt|/cdn-cgi/challenge-platform/',
    'challenges.css': r'challenges\.css',
    'just_a_moment': r'just a moment\s*(?:\.{3}|…)',
    'no_js': r'\bno-js\b',
    'somework': r'somework',
}
INTERACTIVE_CHALLENGE_SIGNALS = {
    'turnstile': r'turnstile|challenges\.cloudflare\.com',
    'captcha': r'captcha|geetest|人[机機][验驗][证證]|滑[块塊][验驗][证證]|搜[索尋][验驗][证證]|请输入图片中的验证码|请完成安全验证|verify (?:that )?you are human|search_challenge',
}
SIGNALS = {**PASSIVE_WAIT_SIGNALS, **INTERACTIVE_CHALLENGE_SIGNALS}
PASSIVE_PATTERNS = [(name, re.compile(pattern, re.I)) for name, pattern in PASSIVE_WAIT_SIGNALS.items()]
INTERACTIVE_PATTERNS = [(name, re.compile(pattern, re.I)) for name, pattern in INTERACTIVE_CHALLENGE_SIGNALS.items()]
PATTERNS = PASSIVE_PATTERNS + INTERACTIVE_PATTERNS
# Mask only the background URL. Other attributes, query parameters and nearby
# widgets must still be screened. The DOM observer uses this same expression.
_ATTRS = r'''(?:\s+[^\s"'<>/=]+(?:\s*=\s*(?:"[^"<>]*"|'[^'<>]*'|[^\s"'<>]+))?)*?'''
_ZERO = r'''\s*=\s*(?:"0"|'0'|0)(?=[\s/>])'''
_SRC = rf'''{_ATTRS}\s+src\s*=\s*["']?'''
_RECAPTCHA = r'(?:(?:https?:)?//(?:www\.)?(?:google\.com|recaptcha\.net))?/recaptcha'
_AFRAME = rf'''{_RECAPTCHA}/(?:[\w.-]+/)+aframe(?=[?#"'\s>])'''
BACKGROUND_AFRAME = re.compile(
    rf'(<iframe(?={_ATTRS}\s+width{_ZERO})(?={_ATTRS}\s+height{_ZERO}){_SRC}){_AFRAME}', re.I)
_OPEN_IFRAME = re.compile(r'<iframe\s[^<>]*\Z', re.I)
# While a tag is arriving, defer only a possible background src. Other markers
# (including a complete anchor/bframe URL) must stop a stalled stream immediately.
_PENDING_AFRAME = re.compile(
    rf'''(<iframe(?!{_ATTRS}\s+(?:width|height)\s*=\s*["']?[1-9]){_SRC})'''
    rf'''(?:{_AFRAME}|{_RECAPTCHA}(?=(?:/(?!anchor\b|bframe\b)[\w.-]*)*\Z)'''
    r'''|(?:https?:)?//(?:www\.)?recaptcha(?=[.\w-]*(?:/\w*)?\Z))''', re.I)
RESTRICTED_STATUSES = (401, 403, 407, 429)
LOGIN_LOCATION = re.compile(r'(?:^|/)(?:login|signin|sign-in|log-in)(?:[./?#;]|$)', re.I)
LOGIN_WALL = re.compile(
    r'<title[^>]*>\s*(?:(?:用户|用戶|会员|會員)?(?:登录|登入|登錄)|sign in|log[ -]?in)|'
    r"""<input\b[^>]{0,512}\btype\s*=\s*["']?password\b|"""
    r'(?:请|請|必须|必須|需要|需)(?:先)?(?:登录|登入|登錄)|login required|(?:log in|sign in) to (?:continue|read|view)', re.I)
TRANSIENT_ERROR_PAGE = re.compile(
    r'cf-error-details|cf-error-code|id=["\']cf-wrapper["\']|'
    r'origin is unreachable|web server is down|a timeout occurred|bad gateway|'
    r'\berror\s+52[0-6]\b|\b50[234]\s+(?:bad gateway|service (?:temporarily )?unavailable|gateway time-?out)\b',
    re.I,
)
RESTRICTED = {'CHALLENGE_REQUIRED', 'RESTRICTED_RESPONSE'}
DENIALS = RESTRICTED | {'OFFLINE_BLOCKED', 'BUDGET_EXCEEDED', 'TIMEOUT', 'ERROR', 'NO_DESKTOP_DISPLAY', 'BROWSER_SANDBOX_REQUIRED'}
MAX_BYTES = 16 * 1024 * 1024
HOP_HEADERS = {'connection', 'keep-alive', 'proxy-authorization', 'proxy-authenticate',
               'transfer-encoding', 'upgrade', 'trailer', 'te', 'content-length'}


def detect_passive(text):
    return [key for key, pattern in PASSIVE_PATTERNS if pattern.search(text)]


def _challenge_text(text):
    return BACKGROUND_AFRAME.sub(r'\1', text) if '/aframe' in text else text


def detect_interactive(text, status=None):
    if status not in RESTRICTED_STATUSES:
        text = _challenge_text(text)
    return [key for key, pattern in INTERACTIVE_PATTERNS if pattern.search(text)]


def is_challenged(text, status=None, url=''):
    if status in RESTRICTED_STATUSES:
        return True
    if url and LOGIN_LOCATION.search(url):
        return True
    if detect_interactive(text) or detect_passive(text) or LOGIN_WALL.search(text):
        return True
    return False


def is_transient_error_page(text, status=None, url=''):
    if status is not None and status >= 500:
        return True
    if url and str(url).lower().startswith(('chrome-error://', 'chrome://', 'edge://', 'about:blank')):
        return True
    if text and TRANSIENT_ERROR_PAGE.search(text):
        return True
    return False


def detect(text, status=None, allow_passive=False):
    interactive = detect_interactive(text, status)
    if interactive:
        signals = interactive + [key for key in detect_passive(text) if key not in interactive]
        raise Stop('CHALLENGE_REQUIRED', *signals, http_status=status)
    if LOGIN_WALL.search(text):
        raise Stop('RESTRICTED_RESPONSE', 'login_wall', http_status=status)
    if not allow_passive:
        passive = detect_passive(text)
        if passive:
            raise Stop('CHALLENGE_REQUIRED', *passive, http_status=status)


def origin(url):
    u = urlsplit(url)
    if u.scheme not in ('http', 'https') or not u.hostname or u.username is not None:
        raise Stop('OFFLINE_BLOCKED')
    return u.scheme, u.hostname, u.port if u.port is not None else (443 if u.scheme == 'https' else 80)


def _connection(url, timeout):
    scheme, host, port = origin(url)
    u = urlsplit(url)
    cls = http.client.HTTPSConnection if scheme == 'https' else http.client.HTTPConnection
    return cls(host, port, timeout=timeout), (u.path or '/') + ('?' + u.query if u.query else '')


def _response(response, encoding, interactive=False):
    code = response.status
    if code == 429 or (not interactive and code in (401, 403, 407)):
        raise Stop('RESTRICTED_RESPONSE', f'HTTP_{code}', http_status=code)
    if not interactive:
        if response.getheader('cf-mitigated', '').lower() == 'challenge':
            raise Stop('CHALLENGE_REQUIRED', 'cf-mitigated', http_status=code)
        detect(response.getheader('Location', ''), code, allow_passive=True)
        if 300 <= code < 400 and LOGIN_LOCATION.search(response.getheader('Location', '')):
            raise Stop('RESTRICTED_RESPONSE', 'login_redirect', http_status=code)
    content_type = response.headers.get_content_type()
    textual = (not interactive) and (content_type.startswith('text/') or any(s in content_type for s in ('html', 'json', 'xml', 'javascript')))
    if textual:
        decode = codecs.getincrementaldecoder(response.headers.get_content_charset() or encoding)('replace')
    compression = (response.getheader('Content-Encoding') or 'identity').strip().lower() or 'identity'
    wbits = {'gzip': 31, 'deflate': 15}.get(compression)
    inflate = None if wbits is None else zlib.decompressobj(wbits)
    data = bytearray()
    tail = ''
    # Don't wait for EOF or a full buffer after a challenge. Preserve split
    # multi-byte characters and markers spanning two HTTP chunks.
    while chunk := response.read1(65536):
        if inflate:
            chunk = inflate.decompress(chunk, MAX_BYTES + 1 - len(data))
        if len(data) + len(chunk) > MAX_BYTES:
            raise Stop('ERROR')
        if textual:
            text = tail + decode.decode(chunk)
            # Dimensions can follow src in the next chunk. Hold only a bounded
            # incomplete opening tag, and never re-scan a truncated background URL.
            frame = _OPEN_IFRAME.search(text, max(0, len(text) - 4096))
            if frame:
                tail = frame[0]
                text = text[:frame.start()] + _PENDING_AFRAME.sub(r'\1', tail)
            else:
                text = _challenge_text(text)
                tail = text[-128:]
            detect(text, code, allow_passive=True)
        data.extend(chunk)
    if textual and tail:
        detect(tail, code, allow_passive=True)
    if (inflate and not inflate.eof) or response.length:
        raise Stop('ERROR')
    headers = [{'name': k, 'value': v} for k, v in response.getheaders()
               if k.lower() not in HOP_HEADERS and not (inflate is not None and k.lower() == 'content-encoding')]
    return dict(responseCode=code, responseHeaders=headers, body=base64.b64encode(data).decode())


class Gate:
    def __init__(self, request, diagnostics):
        self.stats = diagnostics
        self.interactive = bool(request.get('interactive'))
        self.offline = request.get('mode', 'offline') == 'offline'
        self.allowed = {origin(url) for url in request.get('allowedOrigins', [])}
        budget = request.get('budget') or {}
        self.remaining = int(budget.get('remainingRequests', 10))
        self.interval = max(0, int(budget.get('minIntervalMs', 1500))) / 1000
        self.next_start = 0
        self.encoding = request.get('encoding') or 'UTF-8'
        self.callback = budget.get('admissionUrl')
        self.token = budget.get('admissionToken')
        if self.callback or self.token:
            if not self.token or not self.callback or origin(self.callback)[:2] != ('http', '127.0.0.1'):
                raise Stop('ERROR')
        if not self.offline and (request.get('mode') != 'live' or not self.callback):
            raise Stop('OFFLINE_BLOCKED')

    def check(self, url):
        endpoint = origin(url)
        if self.offline and (endpoint[1] not in ('127.0.0.1', '::1') or endpoint not in self.allowed):
            raise Stop('OFFLINE_BLOCKED')
        if self.callback and endpoint == origin(self.callback):
            raise Stop('OFFLINE_BLOCKED')
        if not self.interactive:
            detect(url, allow_passive=True)

    def _post(self, payload, timeout):
        conn, path = _connection(self.callback, timeout)
        try:
            conn.request('POST', path, json.dumps(payload).encode(),
                         {'Content-Type': 'application/json', 'Authorization': 'Bearer ' + self.token})
            with conn.getresponse() as response:
                reply = json.loads(response.read(8192))
                if response.status != 200 or reply.get('ok') is not True or reply.get('allowed') is False:
                    status = reply.get('status')
                    if status in RESTRICTED:
                        raise Stop(status, 'JVM_CIRCUIT_OPEN')
                    raise Stop(status if status in DENIALS else 'ERROR')
                return reply
        finally:
            conn.close()

    def _admit(self, url, method, kind, redirect):
        if self.callback:
            reply = self._post(dict(op='admit', url=url, method=method, resourceType=kind,
                                    redirect=redirect), 120)
            if reply.get('requestId') is None:
                raise Stop('ERROR')
            return reply['requestId']
        if self.remaining <= 0:
            raise Stop('BUDGET_EXCEEDED')
        wait = self.next_start - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self.remaining -= 1
        self.next_start = time.monotonic() + self.interval
        return None

    def exchange(self, request, headers, kind, redirect):
        url, method = request['url'], request['method']
        entries = request.get('postDataEntries')
        if entries:
            data = b''.join(base64.b64decode(e['bytes']) for e in entries)
        else:
            data = request['postData'].encode() if 'postData' in request else None
        conn, path = _connection(url, 25)
        lease = self._admit(url, method, kind, redirect)
        self.stats['admittedRequests'] += 1
        self.stats['redirectHops'] += int(redirect)
        status = 0
        reason = None
        req_headers = dict(headers)
        req_headers['accept-encoding'] = 'gzip, deflate'
        try:
            conn.request(method, path, data, req_headers)
            with conn.getresponse() as response:
                status = response.status
                return _response(response, self.encoding, interactive=self.interactive)
        except Stop as stop:
            if stop.status in RESTRICTED:
                reason = stop.status
            raise
        finally:
            conn.close()
            # Release before handing a redirect back to Chromium: the next hop may
            # need the same JVM single-flight lock. Never mask a challenge on release.
            if lease is not None:
                try:
                    self._post(dict(op='release', requestId=lease, status=status,
                                    challenge=reason is not None, reason=reason), 1)
                except (Stop, OSError, ValueError, http.client.HTTPException):
                    if reason is None:
                        raise
