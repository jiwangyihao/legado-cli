# SPDX-License-Identifier: GPL-3.0-only
"""Android WebView device settings and BackstageWebView page lifecycle."""
import base64
import json
import re
import time
from urllib.parse import urlsplit

from gate import (BACKGROUND_AFRAME, Gate, HOP_HEADERS, INTERACTIVE_CHALLENGE_SIGNALS, Stop,
                  detect, detect_passive, is_challenged, is_transient_error_page, origin)


OUTER_HTML = 'document.documentElement ? document.documentElement.outerHTML : ""'
COOKIE_FIELDS = ('name', 'value', 'domain', 'path', 'expires', 'httpOnly', 'secure', 'sameSite')


def _platform_version(ver):
    parts = [p for p in str(ver).split('.') if p]
    while len(parts) < 3:
        parts.append('0')
    return '.'.join(parts[:3])


def _ua_metadata(ua, chrome, android, mobile):
    major = chrome.split('.')[0]
    edge_m = re.search(r'(?:EdgA|Edg)/(\d+(?:\.\d+)*)', ua)
    if edge_m:
        edge_ver = edge_m.group(1)
        edge_major = edge_ver.split('.')[0]
        brands = [
            dict(brand='Chromium', version=major),
            dict(brand='Microsoft Edge', version=edge_major),
            dict(brand='Not-A.Brand', version='99'),
        ]
        full_list = [
            dict(brand='Chromium', version=chrome),
            dict(brand='Microsoft Edge', version=edge_ver),
            dict(brand='Not-A.Brand', version='99.0.0.0'),
        ]
    elif '; wv)' in ua or 'Version/' in ua:
        brands = [
            dict(brand='Chromium', version=major),
            dict(brand='Android WebView', version=major),
            dict(brand='Not-A.Brand', version='99'),
        ]
        full_list = [
            dict(brand='Chromium', version=chrome),
            dict(brand='Android WebView', version=chrome),
            dict(brand='Not-A.Brand', version='99.0.0.0'),
        ]
    else:
        brands = [
            dict(brand='Chromium', version=major),
            dict(brand='Google Chrome', version=major),
            dict(brand='Not-A.Brand', version='99'),
        ]
        full_list = [
            dict(brand='Chromium', version=chrome),
            dict(brand='Google Chrome', version=chrome),
            dict(brand='Not-A.Brand', version='99.0.0.0'),
        ]
    model = 'Pixel 8'
    model_m = re.search(r'Android\s+[\d.]+;\s*([^;)]+?)(?:\s+Build/|\s*;\s*wv\)|\))', ua)
    if model_m:
        parsed_model = model_m.group(1).strip()
        model = '' if parsed_model == 'K' else parsed_model
    return brands, dict(
        brands=brands,
        fullVersionList=full_list,
        fullVersion=chrome,
        platform='Android',
        platformVersion=_platform_version(android),
        architecture='',
        model=model,
        mobile=mobile,
        bitness='64',
        wow64=False,
    )


def _cdp_accept_language(raw, locale):
    if raw and str(raw).strip():
        # CDP Emulation.setUserAgentOverride appends ;q= weights automatically.
        langs = [part.split(';', 1)[0].strip() for part in str(raw).split(',')]
        langs = [lang for lang in langs if lang]
        if langs:
            return ','.join(langs)
    return 'zh-CN,zh,en-US,en' if locale == 'zh-CN' else locale


def resolve_user_agent(request, version=None):
    profile = request.get('deviceProfile') or {}
    headers = {k.lower(): v for k, v in (request.get('headers') or {}).items()}
    explicit_ua = (headers.get('user-agent') or '').strip()
    android = str(profile.get('androidVersion', '14'))
    if explicit_ua:
        chrome_m = re.search(r'Chrome/(\d+(?:\.\d+)*)', explicit_ua)
        android_m = re.search(r'Android\s+(\d+(?:\.\d+)*)', explicit_ua)
        chrome = chrome_m.group(1) if chrome_m else (profile.get('chromeVersion') or version)
        if android_m:
            android = android_m.group(1)
        return explicit_ua, chrome, android
    chrome = profile.get('chromeVersion') or version
    if not chrome:
        return None, None, android
    ua = (
        f'Mozilla/5.0 (Linux; Android {android}; Pixel 8 Build/UQ1A.240205.002; wv) '
        f'AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/{chrome} Mobile Safari/537.36')
    return ua, chrome, android


def build_emulation_profile(request, version=None):
    profile = request.get('deviceProfile') or {}
    viewport = profile.get('viewport') or {'width': 412, 'height': 915}
    locale = profile.get('locale', 'zh-CN')
    headers = {k.lower(): v for k, v in (request.get('headers') or {}).items()}
    ua, chrome, android = resolve_user_agent(request, version)
    if not ua:
        return headers, None
    mobile = profile.get('isMobile', True)
    brands, metadata = _ua_metadata(ua, chrome or version or '0.0.0.0', android, mobile)
    accept_lang = _cdp_accept_language(headers.get('accept-language'), locale)
    emulation = dict(
        ua=ua,
        brands=brands,
        metadata=metadata,
        accept_lang=accept_lang,
        platform='Linux armv8l',
        viewport=viewport,
        mobile=mobile,
        device_scale_factor=profile.get('deviceScaleFactor', 2.75),
        has_touch=profile.get('hasTouch', True),
        max_touch_points=5,
        timezone_id=profile.get('timezoneId', 'Asia/Shanghai'),
        locale=locale,
    )
    return headers, emulation


def apply_emulation(cdp, emulation, target_type='page', session_id=None, async_send=False):
    def invoke(method, **params):
        fn = cdp.send if async_send else cdp.call
        try:
            if session_id is not None:
                fn(method, session_id=session_id, **params)
            else:
                fn(method, **params)
        except (RuntimeError, OSError):
            if not async_send:
                raise

    viewport = emulation['viewport']
    if target_type == 'page':
        invoke('Emulation.setDeviceMetricsOverride', **viewport, screenWidth=viewport['width'],
               screenHeight=viewport['height'], mobile=emulation['mobile'],
               deviceScaleFactor=emulation['device_scale_factor'])
    if target_type in ('page', 'iframe'):
        invoke('Emulation.setTouchEmulationEnabled', enabled=emulation['has_touch'],
               maxTouchPoints=emulation['max_touch_points'])
    invoke('Emulation.setTimezoneOverride', timezoneId=emulation['timezone_id'])
    if target_type in ('page', 'iframe'):
        invoke('Emulation.setLocaleOverride', locale=emulation['locale'])
    invoke('Emulation.setUserAgentOverride', userAgent=emulation['ua'],
           userAgentMetadata=emulation['metadata'], acceptLanguage=emulation['accept_lang'],
           platform=emulation['platform'])


def configure(cdp, request, response, version):
    headers, emulation = build_emulation_profile(request, version)
    apply_emulation(cdp, emulation, target_type='page')
    try:
        cdp._emulation = emulation
    except AttributeError:
        pass
    response['effectiveUserAgent'] = emulation['ua']
    response['clientHints'] = {
        'Sec-CH-UA': ', '.join(f'"{b["brand"]}";v="{b["version"]}"' for b in emulation['brands']),
        'Sec-CH-UA-Mobile': '?1' if emulation['mobile'] else '?0', 'Sec-CH-UA-Platform': '"Android"',
    }
    return headers


def _pattern(value):
    return re.compile(value) if value and value.strip() else None


def _cookie(c):
    return {key: c[key] for key in COOKIE_FIELDS if c.get(key) is not None}


def _cookie_rank(c, index, now):
    value = c.get('value')
    valid_val = 1 if value else 0
    exp = c.get('expires')
    try:
        exp_num = float(exp) if exp is not None else -1.0
    except (TypeError, ValueError):
        exp_num = -1.0
    not_expired = 0 if (exp_num > 0 and exp_num <= now) else 1
    exp_score = exp_num if exp_num > 0 else 0.0
    has_partition = 1 if c.get('partitionKey') else 0
    return (valid_val, not_expired, exp_score, has_partition, index)


def _dedupe_cookies(cookies, now=None):
    now = time.time() if now is None else now
    winners = {}
    order = []
    for idx, raw in enumerate(cookies or []):
        name = raw.get('name') or ''
        if not name:
            continue
        domain = (raw.get('domain') or '').lstrip('.').lower()
        path = raw.get('path') or '/'
        key = (domain, path, name)
        rank = _cookie_rank(raw, idx, now)
        prev = winners.get(key)
        if prev is None:
            order.append(key)
            winners[key] = (rank, raw)
        elif rank > prev[0]:
            winners[key] = (rank, raw)
    return [_cookie(winners[key][1]) for key in order]


# Passive DOM observer in an isolated world. No input events, page overrides or
# access to the admission token. Send only a constant signal name to the host.
OBSERVER = '''(() => {
  const signals = Object.entries(%s).map(([name, src]) => [name, new RegExp(src, 'i')]);
  const backgroundFrame = new RegExp(%s, 'gi');
  const check = node => {
    const text = (node.outerHTML || node.textContent || '').replace(backgroundFrame, '$1');
    for (const [name, re] of signals) if (re.test(text)) { reportChallenge(name); break; }
  };
  new MutationObserver(changes => {
    for (const m of changes) {
      if (m.type === 'childList') m.addedNodes.forEach(check);
      else check(m.target);
    }
  }).observe(document, {childList: true, subtree: true, attributes: true, characterData: true});
})();''' % (json.dumps(INTERACTIVE_CHALLENGE_SIGNALS), json.dumps(BACKGROUND_AFRAME.pattern))


class RequestPairing:
    """Join ambiguous Fetch pauses with Network metadata, in either CDP event order."""

    def __init__(self):
        self.types = {}
        self.waiting = {}

    def receive(self, method, event):
        if method == 'Network.requestWillBeSent':
            key = event['requestId']
            kind = event.get('type')
            if kind not in ('XHR', 'Fetch'):
                return None
            pause = self.waiting.pop(key, None)
            if pause is None:
                self.types[key] = kind
                return None
        else:
            pause = event
            key = pause.get('networkId')
            # Fetch.requestPaused can report both fetch() and XMLHttpRequest as XHR.
            if not key or pause['resourceType'] != 'XHR':
                return pause
            kind = self.types.pop(key, None)
            if kind is None:
                self.waiting[key] = pause
                return None
        pause['resourceType'] = kind
        return pause

    def discard(self, key):
        self.types.pop(key, None)
        self.waiting.pop(key, None)


class WebView:
    def __init__(self, cdp, req, response, headers, deadline=None, emit=None, emulation=None):
        self.cdp = cdp
        self.result = response
        self.stats = response['diagnostics']
        self.interactive = bool(req.get('interactive'))
        self.emit = emit or (lambda *a, **kw: None)
        self.emulation = emulation or getattr(cdp, '_emulation', None)
        if self.emulation is None:
            fallback_req = dict(req)
            if response.get('effectiveUserAgent'):
                merged_hdrs = dict(req.get('headers') or {})
                merged_hdrs.setdefault('User-Agent', response['effectiveUserAgent'])
                fallback_req['headers'] = merged_hdrs
            _, self.emulation = build_emulation_profile(fallback_req)
        self.child_sessions = set()
        self._last_nav_state = None
        self._last_title = ''
        self.clear_since = None
        self.gate = Gate(req, self.stats)
        self.use_fetch = not (self.interactive and not self.gate.offline)
        self.html = req.get('html')
        self.url = ((req.get('baseUrl') or req.get('url') or 'http://127.0.0.1/')
                    if self.html else req['url'])
        self.headers = headers
        self.source = _pattern(req.get('sourceRegex'))
        self.override = _pattern(req.get('overrideUrlRegex'))
        self.sniff = bool(self.source or self.override)
        self.js = req.get('javaScript')
        delay = max(0, int(req.get('delayTimeMs') or 0))
        if self.js is None and delay == 0:
            delay = 900
        self.delay = (100 + delay) / 1000
        raw_timeout_ms = int(req.get('timeoutMs', 0 if self.interactive else 20000))
        self.timeout_s = max(0.5, raw_timeout_ms / 1000) if raw_timeout_ms > 0 else 0.0
        if self.interactive and deadline is None and raw_timeout_ms <= 0:
            self.deadline = None
        else:
            self.deadline = deadline if deadline is not None else (time.monotonic() + max(0.5, self.timeout_s))
        self.passive_window = min(self.timeout_s or 10.0, max(delay / 1000, 10.0))
        self.passive_deadline = None
        self.passive_signals = []
        self.due = self.evaluation = self.loader = None
        self.retry = 0
        self.first = True
        self.requests = RequestPairing()
        self.inject(req.get('cookies') or [])

    def inject(self, cookies):
        params = []
        for cookie in cookies:
            item = _cookie(cookie)
            if not item.get('domain'):
                item['url'] = self.url
            item.setdefault('path', '/')
            params.append(item)
        for pair in self.headers.pop('cookie', '').split(';'):
            name, sep, value = pair.strip().partition('=')
            if name and sep:
                params.append(dict(name=name.strip(), value=value.strip(), url=self.url, path='/'))
        if params:
            self.cdp.call('Network.setCookies', cookies=params)

    def outgoing(self, request, initial):
        headers = {k.lower(): v for k, v in request['headers'].items()}
        if initial:
            headers.update(self.headers)
        for key in HOP_HEADERS | {'host', 'cookie', 'accept-encoding'}:
            headers.pop(key, None)
        headers['user-agent'] = self.result['effectiveUserAgent']
        headers.update({k.lower(): v for k, v in self.result['clientHints'].items()})
        # Fetch pauses before the network service appends cookies. Use Chromium's
        # path/domain/expiry/HttpOnly filtering, never a raw Cookie header replay.
        if origin(request['url']) == origin(self.result['finalUrl'] or self.url):
            cookies = _dedupe_cookies(self.cdp.call('Network.getCookies', urls=[request['url']])['cookies'])
            if cookies:
                headers['cookie'] = '; '.join(c['name'] + '=' + c['value'] for c in cookies)
        return headers

    def paused(self, event):
        req, kind = event['request'], event['resourceType']
        url, rid = req['url'], event['requestId']
        main = kind == 'Document' and event['frameId'] == self.frame
        first = main and self.first
        if main:
            self.first = False
        if first and self.html:
            if not self.interactive:
                detect(self.html, allow_passive=True)
            data = self.html.encode(self.gate.encoding)
            reply = dict(responseCode=200, responseHeaders=[dict(name='Content-Type',
                         value='text/html; charset=' + self.gate.encoding)], body=base64.b64encode(data).decode())
        else:
            self.gate.check(url)
            if not first and kind == 'Document' and self.override and self.override.fullmatch(url):
                self.result['matchedOverrideUrl'] = url
                return True
            if not first and self.source and self.source.fullmatch(url):
                self.result['matchedSourceUrl'] = url
                return True
            if (not self.interactive and kind == 'Image') or (kind == 'Other' and urlsplit(url).path == '/favicon.ico'):
                self.cdp.call('Fetch.failRequest', requestId=rid, errorReason='BlockedByClient')
                return False
            headers = self.outgoing(req, first)
            try:
                reply = self.gate.exchange(req, headers, kind, bool(event.get('redirectedRequestId')))
            except Stop:
                raise
            except TimeoutError:
                if not self.interactive or (self.deadline is not None and time.monotonic() >= self.deadline):
                    raise
                self.cdp.call('Fetch.failRequest', requestId=rid, errorReason='Failed')
                return False
            except Exception:
                if not self.interactive:
                    raise
                self.cdp.call('Fetch.failRequest', requestId=rid, errorReason='Failed')
                return False
        if main:
            self.stats['navigations'] += 1
            self.result.update(httpStatus=reply['responseCode'], finalUrl=url)
        self.cdp.call('Fetch.fulfillRequest', requestId=rid, **reply)
        return False

    def _has_cf_clearance(self):
        try:
            now = time.time()
            cookies = self.cdp.call('Network.getAllCookies').get('cookies') or []
            return any(
                c.get('name') == 'cf_clearance' and c.get('value')
                and not (isinstance(c.get('expires'), (int, float)) and 0 < c['expires'] <= now)
                for c in cookies
            )
        except RuntimeError:
            return False

    def _emit_nav_state(self, status, url, title, has_cf=None, transient_error=False):
        if not self.interactive:
            return
        if has_cf is None:
            has_cf = self._has_cf_clearance()
        key = (status, url, title, bool(has_cf), bool(transient_error))
        if key != self._last_nav_state:
            self._last_nav_state = key
            extra = {'transientError': True} if transient_error else {}
            self.emit('nav_state', httpStatus=status, url=url, title=title, hasCfClearance=bool(has_cf), **extra)

    def document(self, allow_passive=False):
        if not self.use_fetch:
            try:
                root = self.cdp.call('DOM.getDocument', depth=0).get('root') or {}
                node_id = root.get('nodeId')
                if not node_id:
                    return ''
                return self.cdp.call('DOM.getOuterHTML', nodeId=node_id).get('outerHTML') or ''
            except (RuntimeError, KeyError, TypeError):
                return ''
        value = self.cdp.call('Runtime.evaluate', expression=OUTER_HTML, returnByValue=True)['result'].get('value') or ''
        if not self.interactive:
            detect(value, allow_passive=allow_passive)
        return value

    def evaluate(self):
        self.due = None
        if self.interactive:
            if hasattr(self.cdp, 'is_alive') and not self.cdp.is_alive():
                raise Stop('CHALLENGE_REQUIRED', 'window_closed')
            url = self.result.get('finalUrl') or self.url
            status = self.result.get('httpStatus')
            title = self._last_title
            if not self.use_fetch:
                try:
                    info = self.cdp.call('Target.getTargetInfo', targetId=self.cdp.target_id).get('targetInfo') or {}
                    if info.get('url'):
                        url = info['url']
                        self.result['finalUrl'] = url
                    title = info.get('title') or ''
                    self._last_title = title
                except RuntimeError:
                    pass
                transient = is_transient_error_page(f'<title>{title}</title>' if title else '', status, url)
                self._emit_nav_state(status, url, title, transient_error=transient)
                if status in (401, 403, 407, 429) or transient:
                    self.clear_since = None
                    self.due = time.monotonic() + (0.5 if transient else 0.35)
                    return False
                if title and (re.search(r'(?i)just a moment|请稍候|請稍候|attention required|checking your browser', title)
                              or is_challenged(f'<title>{title}</title>', status, url)):
                    self.clear_since = None
                    self.due = time.monotonic() + 0.35
                    return False
            else:
                transient = is_transient_error_page('', status, url)
                self._emit_nav_state(status, url, title, transient_error=transient)
                if transient:
                    self.clear_since = None
                    self.due = time.monotonic() + 0.5
                    return False
            body = self.document(allow_passive=True)
            body_transient = is_transient_error_page(body, status, url)
            if body_transient and not transient:
                self._emit_nav_state(status, url, title, transient_error=True)
            if not body.strip() or is_challenged(body, status, url) or body_transient:
                self.clear_since = None
                self.due = time.monotonic() + (0.5 if body_transient else (0.35 if not self.use_fetch else 0.25))
                return False
            now = time.monotonic()
            stable = max(0.35, min(self.delay, 1.5))
            if self.clear_since is None:
                self.clear_since = now
                self.due = now + stable
                return False
            if now < self.clear_since + stable:
                self.due = self.clear_since + stable
                return False
        else:
            body = self.document(allow_passive=True)
            passive = detect_passive(body)
            if passive:
                self.passive_signals = passive
                now = time.monotonic()
                hard = self.deadline - 0.35
                if self.passive_deadline is None:
                    self.passive_deadline = min(now + self.passive_window, hard)
                if now < self.passive_deadline:
                    self.due = min(now + 0.2, self.passive_deadline)
                    return False
                raise Stop('CHALLENGE_REQUIRED', *passive)
            self.passive_deadline = None
            self.passive_signals = []
        if not self.js or self.js == 'document.documentElement.outerHTML':
            self.result.update(body=body, jsResult=body if self.js else None)
            return not self.sniff
        # Do not block the event pump: an awaited fetch or a sniffer-triggered
        # navigation must itself pass through Fetch.requestPaused.
        self.evaluation = self.cdp.send('Runtime.evaluate', expression=self.js, returnByValue=True,
                                        awaitPromise=True, userGesture=False)
        return False

    def evaluated(self, message):
        self.evaluation = None
        if self.sniff:
            return False
        if 'error' in message or 'exceptionDetails' in message['result']:
            raise Stop('ERROR')
        value = message['result']['result'].get('value')
        if value is None:
            if self.retry > 30:
                raise Stop('TIMEOUT')
            self.retry += 1
            self.due = time.monotonic() + min(self.retry, 5) * .2
            return False
        self.result['body'] = self.document()
        self.result['jsResult'] = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, separators=(',', ':'))
        return True

    def _send_child(self, session_id, method, **params):
        try:
            self.cdp.send(method, session_id=session_id, **params)
        except (RuntimeError, OSError):
            pass

    def _attach_child(self, params):
        sid = params.get('sessionId')
        if not sid or sid == getattr(self.cdp, 'session', None):
            return
        ttype = (params.get('targetInfo') or {}).get('type') or ''
        self.child_sessions.add(sid)
        if self.emulation:
            apply_emulation(self.cdp, self.emulation, target_type=ttype, session_id=sid, async_send=True)
        if ttype in ('iframe', 'page'):
            self._send_child(sid, 'Target.setAutoAttach', autoAttach=True,
                             waitForDebuggerOnStart=True, flatten=True)
        if params.get('waitingForDebugger'):
            self._send_child(sid, 'Runtime.runIfWaitingForDebugger')

    def _on_target_event(self, message):
        method = message.get('method')
        if method == 'Target.attachedToTarget':
            self._attach_child(message.get('params') or {})
            return True
        if method == 'Target.detachedFromTarget':
            self.child_sessions.discard((message.get('params') or {}).get('sessionId'))
            return True
        return False

    def handle(self, message):
        method, p = message.get('method'), message.get('params', {})
        if self._on_target_event(message):
            return False
        msg_sid = message.get('sessionId')
        main_sid = getattr(self.cdp, 'session', None)
        if msg_sid is not None and ((main_sid is not None and msg_sid != main_sid) or msg_sid in self.child_sessions):
            return False
        if self.evaluation and message.get('id') == self.evaluation:
            return self.evaluated(message)
        if message.get('id') == self.navigation and ('error' in message or message['result'].get('errorText')):
            raise Stop('ERROR')
        if method in ('Network.loadingFinished', 'Network.loadingFailed'):
            self.requests.discard(p['requestId'])
        if method == 'Network.responseReceived' and not self.use_fetch:
            if p.get('type') == 'Document' and p.get('frameId') == self.frame:
                resp = p.get('response') or {}
                status = resp.get('status')
                if status is not None:
                    self.stats['navigations'] += 1
                    self.result['httpStatus'] = status
                    if resp.get('url'):
                        self.result['finalUrl'] = resp['url']
                    if status == 429 and not self.interactive:
                        raise Stop('RESTRICTED_RESPONSE', 'HTTP_429', http_status=429)
            return False
        if method in ('Network.requestWillBeSent', 'Fetch.requestPaused'):
            if not self.use_fetch:
                return False
            p = self.requests.receive(method, p)
            if p is None:
                return False
            try:
                return self.paused(p)
            except Stop:
                self.stats['blockedRequests'] += 1
                # Do not resume the renderer on denial, even for one event loop turn.
                raise
        if method == 'Page.frameNavigated' and p['frame']['id'] == self.frame:
            self.loader = p['frame']['loaderId']
            self.result['finalUrl'] = p['frame']['url']
        elif method == 'Page.frameStartedLoading' and p['frameId'] == self.frame:
            self.due = self.evaluation = None
            self.clear_since = None
        elif method == 'Page.lifecycleEvent' and p['name'] == 'load' and p['loaderId'] == self.loader:
            if self.interactive:
                self.clear_since = None
                self.due = time.monotonic() + 0.2
            else:
                body = self.document(allow_passive=True)
                passive = detect_passive(body)
                if passive:
                    self.passive_signals = passive
                    now = time.monotonic()
                    hard = self.deadline - 0.35
                    if self.passive_deadline is None:
                        self.passive_deadline = min(now + self.passive_window, hard)
                    if now >= self.passive_deadline:
                        raise Stop('CHALLENGE_REQUIRED', *passive)
                    self.due = min(now + 0.2, self.passive_deadline)
                else:
                    self.passive_deadline = None
                    self.passive_signals = []
                    self.due = time.monotonic() + self.delay
        elif method == 'Runtime.bindingCalled' and p['name'] == 'reportChallenge' and p['payload'] in INTERACTIVE_CHALLENGE_SIGNALS:
            if not self.interactive:
                raise Stop('CHALLENGE_REQUIRED', p['payload'])
        elif method == 'Page.javascriptDialogOpening':
            if not self.interactive:
                detect(p['message'])
                self.cdp.call('Page.handleJavaScriptDialog', accept=False)
        elif method == 'Network.webSocketCreated':
            if self.gate.offline:
                raise Stop('OFFLINE_BLOCKED')
        elif method == 'Inspector.detached' or (method == 'Target.targetDestroyed' and p.get('targetId') == self.cdp.target_id):
            if self.interactive:
                raise Stop('CHALLENGE_REQUIRED', 'window_closed')
            raise Stop('ERROR')
        elif method == 'Inspector.targetCrashed':
            raise Stop('ERROR')
        return False

    def load(self):
        cdp = self.cdp
        origin(self.url)
        cdp.call('Page.enable')
        cdp.call('Network.enable')
        if self.use_fetch:
            cdp.call('Network.setBypassServiceWorker', bypass=True)
            cdp.call('Network.setCacheDisabled', cacheDisabled=True)
            cdp.call('Runtime.enable')
        else:
            try:
                cdp.call('DOM.enable')
            except RuntimeError:
                pass
        if self.interactive:
            cdp.call('Target.setDiscoverTargets', discover=True)
        else:
            cdp.call('Runtime.addBinding', name='reportChallenge', executionContextName='challenge-monitor')
            cdp.call('Page.addScriptToEvaluateOnNewDocument', source=OBSERVER, worldName='challenge-monitor')
        cdp.call('Page.setLifecycleEventsEnabled', enabled=True)
        self.frame = cdp.call('Page.getFrameTree')['frameTree']['frame']['id']
        prev_on_event = getattr(cdp, 'on_event', None)
        has_on_event = False
        try:
            cdp.on_event = self._on_target_event
            has_on_event = True
        except AttributeError:
            pass
        try:
            try:
                cdp.call('Target.setAutoAttach', autoAttach=True, waitForDebuggerOnStart=True, flatten=True)
            except RuntimeError:
                pass
            if self.use_fetch:
                cdp.call('Fetch.enable', patterns=[dict(urlPattern='*', requestStage='Request')])
            nav = {'url': self.url}
            if not self.use_fetch and self.headers.get('referer'):
                nav['referrer'] = self.headers['referer']
            self.navigation = cdp.send('Page.navigate', **nav)
            while True:
                if self.deadline is not None:
                    remaining = self.deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError()
                    wait = remaining if self.due is None else min(remaining, max(0, self.due - time.monotonic()))
                else:
                    wait = 0.5 if self.due is None else min(0.5, max(0, self.due - time.monotonic()))
                message = cdp.event(wait)
                if message is None:
                    if self.deadline is not None and time.monotonic() >= self.deadline:
                        raise TimeoutError()
                    if self.deadline is None and self.due is None:
                        if hasattr(cdp, 'is_alive') and not cdp.is_alive():
                            raise Stop('CHALLENGE_REQUIRED', 'window_closed')
                        finished = False
                    elif self.due is not None and time.monotonic() < self.due:
                        finished = False
                    else:
                        finished = self.evaluate()
                else:
                    finished = self.handle(message)
                if finished:
                    break
            cookies = _dedupe_cookies(cdp.call('Network.getAllCookies')['cookies'])
            self.result['cookies'] = cookies
            if self.interactive:
                has_cf = any(c.get('name') == 'cf_clearance' and c.get('value') for c in cookies)
                self.emit('verification_passed', url=self.result.get('finalUrl') or self.url,
                          httpStatus=self.result.get('httpStatus'), title=self._last_title,
                          cookieCount=len(cookies), hasCfClearance=has_cf)
        finally:
            if has_on_event:
                cdp.on_event = prev_on_event
