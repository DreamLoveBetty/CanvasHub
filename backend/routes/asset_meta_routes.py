"""Existing gallery metadata update endpoint with an explicit storage dependency."""

import json

MAX_ASSET_META_BODY_BYTES = 256 * 1024


def handle_asset_meta(handler, *, update_meta):
    """更新图库资产人工元数据。"""
    try:
        try:
            content_length = int(handler.headers.get('Content-Length', 0) or 0)
        except (TypeError, ValueError) as exc:
            raise ValueError('Content-Length 无效') from exc
        if content_length < 0:
            raise ValueError('Content-Length 无效')
        if content_length > MAX_ASSET_META_BODY_BYTES:
            handler.send_json({"ok": False, "error": "请求体过大"}, 413)
            return
        body = handler.rfile.read(content_length)
        data = json.loads(body or b'{}')
        asset_id = data.get('asset_id') or data.get('id') or ''
        payload = {}
        for key in ('favorite', 'hidden', 'tags', 'rating', 'note'):
            if key in data:
                payload[key] = data.get(key)
        meta = update_meta(asset_id, **payload)
        handler.send_json({"ok": True, "asset": meta})
    except Exception as e:
        handler.send_json({"ok": False, "error": str(e)}, 400)
