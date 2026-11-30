"""工作台独立的结果缓存，按实际请求依赖键值命中。"""

from __future__ import annotations

import json
import re
import tempfile
import threading
import time
from pathlib import Path

from app import paths
from app.ai_studio.script import sha256_data
from app.logging_setup import get_logger

_CACHE_FILE_RE = re.compile(r'^[a-f0-9]{64}\.json$')
_MAX_FILES = 32
_MAX_AGE_SECONDS = 30 * 24 * 3600
_CACHE_LOCK = threading.Lock()


def cache_dir() -> Path:
    return paths.DATA_DIR / 'cache' / 'ai_studio'


class StudioCache:
    """按文稿身份隔离读写读法推荐、分批优化结果与草稿状态。"""

    def __init__(self, identity: str, *, root: Path | None = None):
        self.identity = str(identity or '').strip()
        self.root = Path(root) if root is not None else cache_dir()
        with _CACHE_LOCK:
            self._data: dict = self._load()

    def _target_path(self) -> Path | None:
        if not self.identity:
            return None
        return self.root / f'{sha256_data(self.identity)}.json'

    def _load(self) -> dict:
        target = self._target_path()
        if target is None:
            return {'version': 1, 'readings': {}, 'batches': {}}
        try:
            raw = json.loads(target.read_text(encoding='utf-8'))
            if isinstance(raw, dict) and raw.get('version') == 1:
                for key in ('readings', 'batches'):
                    if not isinstance(raw.get(key), dict):
                        raw[key] = {}
                return raw
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            get_logger().warning('无法读取 AI 工作台缓存：%s', target.name, exc_info=True)
        return {'version': 1, 'readings': {}, 'batches': {}}

    def _refresh_unlocked(self) -> None:
        if self._target_path() is not None:
            self._data = self._load()

    def get_readings(self, key: str) -> dict | None:
        with _CACHE_LOCK:
            self._refresh_unlocked()
            value = self._data.get('readings', {}).get(key)
            return value if isinstance(value, dict) else None

    def put_readings(self, key: str, payload: dict) -> None:
        with _CACHE_LOCK:
            self._refresh_unlocked()
            readings = self._data.setdefault('readings', {})
            readings[key] = payload
            if len(readings) > 100:
                oldest = next(iter(readings))
                readings.pop(oldest, None)
            self._save()

    def get_batch(self, key: str) -> dict | None:
        with _CACHE_LOCK:
            self._refresh_unlocked()
            value = self._data.get('batches', {}).get(key)
            return value if isinstance(value, dict) else None

    def put_batch(self, key: str, payload: dict) -> None:
        with _CACHE_LOCK:
            self._refresh_unlocked()
            batches = self._data.setdefault('batches', {})
            batches[key] = payload
            if len(batches) > 120:
                oldest = next(iter(batches))
                batches.pop(oldest, None)
            self._save()

    def get_draft(self) -> dict | None:
        with _CACHE_LOCK:
            self._refresh_unlocked()
            value = self._data.get('draft')
            return value if isinstance(value, dict) else None

    def put_draft(self, payload: dict) -> None:
        with _CACHE_LOCK:
            self._refresh_unlocked()
            self._data['draft'] = payload
            self._save()

    def _save(self) -> None:
        target = self._target_path()
        if target is None:
            return
        temporary = None
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode='w', encoding='utf-8', dir=self.root, suffix='.tmp', delete=False,
            ) as stream:
                temporary = stream.name
                json.dump(self._data, stream, ensure_ascii=False)
            Path(temporary).replace(target)
            entries = sorted(
                (p for p in self.root.glob('*.json') if _CACHE_FILE_RE.fullmatch(p.name)),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            cutoff = time.time() - _MAX_AGE_SECONDS
            for idx, path in enumerate(entries):
                if path != target and (idx >= _MAX_FILES or path.stat().st_mtime < cutoff):
                    path.unlink(missing_ok=True)
        except (OSError, TypeError, ValueError):
            get_logger().warning('无法保存 AI 工作台缓存', exc_info=True)
        finally:
            if temporary is not None:
                try:
                    Path(temporary).unlink(missing_ok=True)
                except OSError:
                    pass
