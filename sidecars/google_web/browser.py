"""Optional macOS Chrome importer. Never invoked implicitly by a request/session."""
import importlib.util
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from .errors import WebError
from .store import cookie_source_stats, normalize_cookies

CHROME_ROOT = Path.home() / 'Library/Application Support/Google/Chrome'
GEMINI_APP_URL = 'https://gemini.google.com/app'
_PERMISSION_ERROR_MSG = (
    'macOS 阻止账号服务读取 Chrome 目录。请在服务端电脑的'
    '「系统设置 → 隐私与安全性 → 完全磁盘访问权限」中为账号服务 Python 授权，再重启账号服务。'
)


def available():
    return sys.platform == 'darwin' and importlib.util.find_spec('browser_cookie3') is not None and CHROME_ROOT.is_dir()


def profiles():
    try:
        if not available():
            raise WebError('当前服务端不支持本机 Chrome 导入，请导入 Cookie JSON', 409, 'browser_unavailable')
        return [{'id': p.name, 'label': p.name} for p in sorted(CHROME_ROOT.iterdir())
                if p.is_dir() and not p.is_symlink() and (p.name == 'Default' or p.name.startswith('Profile '))
                and any((p / name).is_file() for name in ('Cookies', 'Network/Cookies'))]
    except PermissionError:
        raise WebError(_PERMISSION_ERROR_MSG, 409, 'browser_permission_required') from None


def _copy_cookie_snapshot(cookie_file: Path, dest_dir: Path) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(dest_dir, 0o700)
    snap_path = dest_dir / 'Cookies'
    shutil.copy2(cookie_file, snap_path)
    for suffix in ('-wal', '-shm'):
        side_file = cookie_file.with_name(cookie_file.name + suffix)
        try:
            shutil.copy2(side_file, dest_dir / ('Cookies' + suffix))
        except FileNotFoundError:
            continue
    con = None
    try:
        con = sqlite3.connect(str(snap_path), timeout=5)
        con.execute('PRAGMA wal_checkpoint(TRUNCATE)')
    except sqlite3.Error:
        pass
    finally:
        if con is not None:
            try:
                con.close()
            except sqlite3.Error:
                pass
    return snap_path


def _is_expired_cookie(expiry, now: float) -> bool:
    if expiry is None:
        return False
    try:
        val = float(expiry)
    except (ValueError, TypeError):
        return False
    return 0 < val < now


def import_profile(profile):
    if profile not in {item['id'] for item in profiles()}:
        raise WebError('请选择服务端可用的 Chrome Profile', 400, 'invalid_profile')
    import browser_cookie3
    directory = CHROME_ROOT / profile
    cookie_file = next(p for p in (directory / 'Cookies', directory / 'Network/Cookies') if p.is_file())
    try:
        with tempfile.TemporaryDirectory(prefix='canvashub-chrome-') as tmp:
            os.chmod(tmp, 0o700)
            snap_path = _copy_cookie_snapshot(cookie_file, Path(tmp))
            jar = browser_cookie3.chrome(cookie_file=str(snap_path), domain_name='google.com')
            now = time.time()
            raw = []
            for c in jar:
                exp = getattr(c, 'expires', None)
                if _is_expired_cookie(exp, now):
                    continue
                raw.append({'name': c.name, 'value': c.value, 'domain': c.domain, 'expires': exp,
                            'path': getattr(c, 'path', None) or '/'})
            stats = cookie_source_stats(raw)
            cookies = normalize_cookies(raw)
    except WebError:
        raise
    except PermissionError:
        raise WebError(_PERMISSION_ERROR_MSG, 409, 'browser_permission_required') from None
    except Exception:
        raise WebError('无法读取服务端 Chrome 登录态，请在服务端电脑完成系统授权或改用 JSON 导入', 409, 'browser_permission_required') from None
    return {'label': 'Chrome · ' + profile, 'source_profile': profile, 'cookies': cookies,
            'cookie_records': raw, 'cookie_stats': stats}


def open_profile_login(profile):
    if sys.platform != 'darwin' or not available():
        raise WebError('当前服务端不支持拉起本机 Chrome，请手动打开 Gemini 完成登录', 409, 'browser_unavailable')
    if (not isinstance(profile, str) or not profile or profile.startswith('-')
            or profile not in {item['id'] for item in profiles()}):
        raise WebError('请选择服务端可用的 Chrome Profile', 400, 'invalid_profile')
    try:
        proc = subprocess.run(
            ['open', '-na', 'Google Chrome', '--args', f'--profile-directory={profile}', GEMINI_APP_URL],
            check=False,
            capture_output=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise WebError('无法在本机拉起 Chrome，请手动在对应 Chrome 用户中打开 Gemini 完成登录', 409, 'browser_open_failed') from None
    if proc.returncode != 0:
        raise WebError('无法在本机拉起 Chrome，请手动在对应 Chrome 用户中打开 Gemini 完成登录', 409, 'browser_open_failed')
    return {'ok': True, 'profile': profile, 'url': GEMINI_APP_URL}
