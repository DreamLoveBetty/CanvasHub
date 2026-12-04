"""Google pool management transport. Host injects service URL/auth configuration.

No dependency on GPT account storage, OAuth or generation modules.
"""

from __future__ import annotations
import requests


class GooglePoolError(RuntimeError):
    """Sanitized upstream account-service error carrying structured error metadata."""

    def __init__(self, message, *, status_code=502, error_code='', details=None):
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code
        self.details = details


class GooglePoolClient:
    def __init__(self, get_transport, session_factory=requests.Session, *, domain='google-pool'):
        self.get_transport = get_transport
        self.session_factory = session_factory
        if domain not in ('google-pool', 'google-web'):
            raise ValueError('未知 Google 账号服务')
        self.domain = domain

    def connection(self):
        cfg = self.get_transport()
        base = str(cfg.get('base_url') or 'http://127.0.0.1:18080').rstrip('/')
        key = str(cfg.get('auth_key') or '')
        if not key:
            raise RuntimeError('账号服务认证未配置，请先配置 sidecar')
        return base, {'Authorization': 'Bearer ' + key}

    def request(self, action='status', body=None):
        allowed = {
            'status',
            'config',
            'oauth-start',
            'oauth-finish',
            'accounts-import',
            'account-refresh',
            'account-update',
            'account-delete',
        }
        if self.domain == 'google-web':
            allowed = {'status', 'config', 'accounts-import', 'account-check',
                       'account-update', 'account-delete', 'account-expand', 'browser-profiles',
                       'browser-import', 'browser-open'}
        if action not in allowed:
            raise ValueError('未知 Google 账号池操作')
        base, headers = self.connection()
        try:
            with self.session_factory() as s:
                s.trust_env = False
                with s.request(
                    'GET' if body is None else 'POST',
                    base + '/api/' + self.domain + '/' + action,
                    headers=headers,
                    json=body,
                    timeout=(5, 150),
                    allow_redirects=False,
                ) as r:
                    data = r.json()
                    if not 200 <= r.status_code < 300:
                        message = data.get('error') if isinstance(data, dict) else None
                        error_code = str(data.get('error_code') or '') if isinstance(data, dict) else ''
                        details = (
                            data.get('details')
                            if isinstance(data, dict) and isinstance(data.get('details'), dict)
                            else None
                        )
                        raise GooglePoolError(
                            message or f'Google账号服务返回HTTP {r.status_code}',
                            status_code=r.status_code,
                            error_code=error_code,
                            details=details,
                        )
                    if not isinstance(data, dict):
                        raise ValueError()
                    return data
        except requests.RequestException:
            raise RuntimeError(
                'Google账号服务无法连接，请检查组合sidecar是否已启动'
            ) from None
        except ValueError:
            raise RuntimeError('Google账号服务返回无效响应') from None
