"""Small signed sessions and bounded failure buckets; no secrets in logs."""
import base64
import hashlib
import hmac
import time
from collections import OrderedDict
from fastapi import HTTPException


def same(a, b):
    return hmac.compare_digest(str(a).encode(), str(b).encode())


class Auth:
    def __init__(self, password, api_key, secret):
        if not password or not api_key or len(secret) < 32:
            raise RuntimeError('Set APP_PASSWORD, ESP_API_KEY and SESSION_SECRET (32+ characters).')
        if same(password, api_key):
            raise RuntimeError('APP_PASSWORD and ESP_API_KEY must be different.')
        self.password, self.api_key, self.secret = password, api_key, secret.encode()
        self.failures = OrderedDict()

    def check_limit(self, kind, ip):
        now = time.monotonic()
        key = (kind, ip)
        times = [t for t in self.failures.get(key, []) if now-t < 60]
        if len(times) >= 5:
            raise HTTPException(429, 'Too many failed attempts. Try again in one minute.', headers={'Retry-After':'60'})
        return key, times

    def credential(self, kind, ip, supplied):
        key, times = self.check_limit(kind, ip)
        expected = self.password if kind == 'login' else self.api_key
        if not same(supplied or '', expected):
            self.failures[key] = times+[time.monotonic()]
            self.failures.move_to_end(key)
            while len(self.failures) > 4096:
                self.failures.popitem(last=False)
            raise HTTPException(401, 'Invalid credentials.')
        self.failures.pop(key, None)

    def sign(self, text):
        return hmac.new(self.secret, text.encode(), hashlib.sha256).hexdigest()

    def cookie(self):
        # Binding to the password invalidates sessions when it is rotated.
        text = f'{int(time.time())+43200}:{self.sign('password-binding:'+self.password)}'
        payload = base64.urlsafe_b64encode(text.encode()).decode()
        return payload+'.'+self.sign(payload)

    def verify(self, value):
        try:
            payload, sig = value.split('.')
            if not same(sig, self.sign(payload)):
                return False
            expiry, password_digest = base64.urlsafe_b64decode(payload).decode().split(':')
            return int(expiry) > time.time() and same(password_digest, self.sign('password-binding:'+self.password))
        except (ValueError, TypeError, UnicodeError):
            return False
