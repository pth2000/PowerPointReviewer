"""导出和导入可跨设备播放的 PowerPointReviewer 工程包。

普通会话记录只含缓存键，离开原设备后无法定位音频。工程包将清单和音频写入同一 ZIP；
导入后按原缓存键恢复文件并生成本地会话记录，因而无需重新合成或配置远端服务。
"""

import json
import re
import tempfile
import zipfile
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from app import paths
from app.audio import segments as segment_audio
from app.presentation import link as presentation_link

PACKAGE_SUFFIX = '.pprpkg'
PACKAGE_FILTER = f'讲稿工程包 (*{PACKAGE_SUFFIX})'
MANIFEST_NAME = 'manifest.json'
AUDIO_DIR = 'audio'

PACKAGE_FORMAT = 'powerpointreviewer-package'
PACKAGE_VERSION = 1

_ZIP_CHUNK_SIZE = 64 * 1024
_MAX_MANIFEST_BYTES = 16 * 1024 * 1024
_MAX_AUDIO_ENTRY_BYTES = 256 * 1024 * 1024
_MAX_PRESENTATION_BYTES = 512 * 1024 * 1024
_MAX_TOTAL_EXTRACT_BYTES = 2 * 1024 * 1024 * 1024
_WINDOWS_RESERVED_STEM_RE = re.compile(r'^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])$', re.IGNORECASE)


def _read_zip_bytes(archive, entry, max_bytes: int) -> bytes:
    """按字节上限流式读取 ZIP 条目，防止异常高压缩比数据耗尽内存。"""
    chunks = []
    total = 0
    with archive.open(entry) as source:
        while chunk := source.read(_ZIP_CHUNK_SIZE):
            total += len(chunk)
            if total > max_bytes:
                raise RuntimeError('工程包内容过大或已损坏，请重新导出后再导入。')
            chunks.append(chunk)
    return b''.join(chunks)


def _safe_presentation_filename(raw_name, suffix: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', str(raw_name or 'presentation'))
    stem = Path(cleaned).stem.strip(' .')[:100].rstrip(' .')
    base = stem.split('.', 1)[0].rstrip(' ')
    if not stem or _WINDOWS_RESERVED_STEM_RE.fullmatch(base):
        stem = 'presentation'
    return stem + suffix


def _audio_source(cache_key: str, cache_ext: str, fallback):
    """解析可打包的音频源，优先缓存文件，其次使用本次生成副本。"""
    if cache_key:
        candidate = segment_audio.cache_path(
            paths.AUDIO_CACHE_DIR, {'key': cache_key, 'ext': cache_ext or 'wav'})
        if candidate.exists() and candidate.stat().st_size > 0:
            return candidate

    if fallback:
        path = Path(fallback)
        if path.exists() and path.stat().st_size > 0:
            return path
    return None


def _copy_limited(source, stream, *, max_bytes: int, budget=None):
    written = 0
    while chunk := source.read(_ZIP_CHUNK_SIZE):
        written += len(chunk)
        if written > max_bytes:
            raise ValueError('工程包内容过大或已损坏，请重新导出后再导入。')
        if budget is not None:
            budget[0] -= len(chunk)
            if budget[0] < 0:
                raise ValueError('工程包内容过大或已损坏，请重新导出后再导入。')
        stream.write(chunk)


@contextmanager
def _extracted_entry(archive, entry, directory, *, max_bytes: int, budget=None):
    """流式解压到旁路文件并限制解压字节数，读取、校验或替换失败时清理残留。"""
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=directory, suffix='.tmp', delete=False) as stream:
            temporary = Path(stream.name)
            with archive.open(entry) as source:
                _copy_limited(source, stream, max_bytes=max_bytes, budget=budget)
        yield temporary
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def build_items(notes_list, durations, cache_keys, cache_exts, media_paths, *, audio_edits=None):
    """将同索引的讲稿、时长和缓存元数据合并为清单条目。"""
    items = []
    for index, note in enumerate(notes_list):
        items.append({
            'index': index,
            'page': int(note.get('page', 0)),
            'text': str(note.get('text', '')),
            'duration': float(durations[index]) if index < len(durations) else 0.0,
            'cache_key': str(cache_keys[index]) if index < len(cache_keys) else '',
            'cache_ext': str(cache_exts[index]) if index < len(cache_exts) else 'wav',
            'media': str(media_paths[index]) if index < len(media_paths) else '',
        })
        if audio_edits and index in audio_edits:
            items[-1]['audio_edit'] = segment_audio.public_profile(audio_edits[index])
    return items


def _audio_entries(items):
    for item in items:
        for position, ref in enumerate(segment_audio.references(item)):
            yield ref, item.get('media') if position == 0 else None, item


def estimate_size(items) -> int:
    """估算去重后的音频总字节数，供导出前确认。"""
    total = 0
    seen = set()
    for ref, fallback, _item in _audio_entries(items):
        identity = ref['key'], ref.get('ext', 'wav')
        if identity in seen:
            continue
        seen.add(identity)
        source = _audio_source(ref['key'], ref.get('ext', 'wav'), fallback)
        if source is not None:
            total += source.stat().st_size
    return total


def export_package(target_path, *, items, notes, mark, source_name,
                   generation_profile, speaker, app_version='',
                   include_audio: bool = True, presentation=None,
                   presentation_path=None, script_comments_enabled=False) -> dict:
    """写出工程包，并返回音频数量、缺失项和最终文件大小。"""
    target = Path(target_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    link = dict(presentation or {})
    if presentation_path and Path(presentation_path).is_file():
        link = presentation_link.describe(presentation_path)
    # 跨设备传递内容身份，不将原设备的绝对路径写入工程包。
    portable_link = {key: link[key] for key in ('name', 'sha256', 'slide_count') if key in link}

    manifest = {
        'format': PACKAGE_FORMAT,
        'version': PACKAGE_VERSION,
        'created_at': datetime.now().isoformat(timespec='seconds'),
        'app_version': app_version,
        'source_name': source_name,
        'mark': mark,
        'script_comments_enabled': bool(script_comments_enabled),
        'speaker': speaker,
        'generation_profile': segment_audio.public_profile(generation_profile or {}),
        'has_audio': bool(include_audio),
        'notes': {str(k): v for k, v in dict(notes or {}).items()},
        'items': [segment_audio.public_profile({k: v for k, v in item.items() if k != 'media'}) for item in items],
        'presentation': portable_link,
    }

    packed = 0
    missing = []
    with tempfile.NamedTemporaryFile(dir=target.parent, suffix='.tmp', delete=False) as stream:
        temporary = Path(stream.name)
    try:
        with zipfile.ZipFile(temporary, 'w', zipfile.ZIP_DEFLATED) as archive:
            if include_audio:
                written = set()
                for ref, fallback, item in _audio_entries(items):
                    key = ref['key']
                    ext = ref.get('ext', 'wav') or 'wav'
                    name = f'{key}.{ext}'
                    if not key or name in written:
                        continue

                    source = _audio_source(key, ext, fallback)
                    if source is None:
                        missing.append(f'第{item.get("page")}页-第{item.get("index", 0) + 1}条')
                        continue

                    archive.write(source, f'{AUDIO_DIR}/{name}')
                    written.add(name)
                    packed += 1

            manifest['missing_audio'] = missing
            archive.writestr(MANIFEST_NAME, json.dumps(manifest, ensure_ascii=False, indent=2))
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)

    return {'audio_count': packed, 'missing': missing, 'size': target.stat().st_size}


def read_manifest(package_path) -> dict:
    """读取并校验工程包清单，拒绝损坏或更高版本的包。"""
    try:
        with zipfile.ZipFile(package_path) as archive:
            raw = _read_zip_bytes(archive, MANIFEST_NAME, _MAX_MANIFEST_BYTES).decode('utf-8')
    except KeyError as e:
        raise RuntimeError('工程包内容不完整，请重新导出后再导入。') from e
    except zipfile.BadZipFile as e:
        raise RuntimeError('文件不是有效的工程包') from e

    try:
        manifest = json.loads(raw)
    except Exception as e:
        raise RuntimeError('无法读取工程包内容，请重新导出后再导入。') from e

    if not isinstance(manifest, dict) or manifest.get('format') != PACKAGE_FORMAT:
        raise RuntimeError('该文件不是本软件导出的工程包')
    try:
        version = int(manifest.get('version', 0))
    except (TypeError, ValueError) as e:
        raise RuntimeError('工程包版本信息不正确，请重新导出后再导入。') from e
    if version > PACKAGE_VERSION:
        raise RuntimeError('工程包由更高版本导出，请升级本软件后再试')
    items = manifest.get('items')
    if not items:
        raise RuntimeError('工程包中没有讲稿内容')
    if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
        raise RuntimeError('工程包讲稿格式不正确，请重新导出后再导入。')
    presentation = manifest.get('presentation')
    if presentation is not None and not isinstance(presentation, dict):
        raise RuntimeError('工程包演示文稿信息格式不正确，请重新导出后再导入。')
    notes = manifest.get('notes')
    if notes is not None and not isinstance(notes, dict):
        raise RuntimeError('工程包讲稿目录格式不正确，请重新导出后再导入。')
    profile = manifest.get('generation_profile')
    if profile is not None and not isinstance(profile, dict):
        raise RuntimeError('工程包配置格式不正确，请重新导出后再导入。')
    for ref, _fallback, _item in _audio_entries(items):
        segment_audio.cache_path(Path('.'), {'key': ref['key'], 'ext': ref.get('ext') or 'wav'})

    return manifest


def import_package(package_path) -> dict:
    """恢复工程包中的音频，并创建可由现有流程加载的历史记录。

    音频按原缓存键落盘；已存在且非空的同名文件直接复用，不重复写入。
    """
    manifest = read_manifest(package_path)
    paths.ensure_runtime_dirs()

    restored = 0
    skipped = 0
    link = dict(manifest.get('presentation') or {})
    # 工程包的本地路径只能由接收端重建，忽略外部清单中的路径。
    link.pop('path', None)
    with zipfile.ZipFile(package_path) as archive:
        # 在写入任何文件之前验证全部音频条目，拒绝目录、盘符与非音频扩展名。
        audio_entries = []
        for info in archive.infolist():
            if not info.filename.startswith(f'{AUDIO_DIR}/') or info.is_dir():
                continue
            name = info.filename.removeprefix(f'{AUDIO_DIR}/')
            key, _dot, ext = name.rpartition('.')
            target = segment_audio.cache_path(paths.AUDIO_CACHE_DIR, {'key': key, 'ext': ext})
            audio_entries.append((info, target))

        budget = [_MAX_TOTAL_EXTRACT_BYTES]
        entry = link.pop('entry', None)
        if entry:
            # 仅兼容此前导出的包；新工程包只携带文稿身份信息。
            if entry not in ('presentation/document.pptx', 'presentation/document.ppt'):
                raise ValueError('工程包中的 PPT 无法读取，请重新导出工程包。')
            try:
                archive.getinfo(entry)
            except KeyError:
                raise ValueError('工程包中的 PPT 文件缺失，请重新导出工程包。') from None
            expected = str(link.get('sha256', ''))
            if not re.fullmatch(r'[a-f0-9]{64}', expected):
                raise ValueError('工程包中的 PPT 信息不完整，请重新导出工程包。')
            directory = paths.PRESENTATION_DIR / expected
            suffix = Path(entry).suffix
            target = directory / _safe_presentation_filename(link.get('name'), suffix)
            if target.resolve().parent != directory.resolve():
                raise ValueError('工程包中的 PPT 名称无效，请重新导出工程包。')
            created_dir = not directory.exists()
            directory.mkdir(parents=True, exist_ok=True)
            try:
                with _extracted_entry(
                    archive, entry, directory, max_bytes=_MAX_PRESENTATION_BYTES, budget=budget
                ) as temp:
                    if presentation_link.fingerprint(temp) != expected:
                        raise ValueError('工程包中的 PPT 文件已损坏，校验未通过。')
                    # 同一工程再次导入时复用已恢复的文稿，兼容它正被演示软件打开。
                    if not target.is_file() or presentation_link.fingerprint(target) != expected:
                        temp.replace(target)
            except BaseException:
                if created_dir:
                    try:
                        directory.rmdir()
                    except OSError:
                        pass
                raise
            link.update(path=str(target.resolve()), name=target.name)
        elif link.get('sha256'):
            matched = presentation_link.resolve(link, presentation_link.nearby_files(Path(package_path).parent))
            if matched:
                link = presentation_link.describe(matched)
        for info, target in audio_entries:
            if target.is_file() and target.stat().st_size > 0:
                skipped += 1
                continue
            with _extracted_entry(
                archive, info, paths.AUDIO_CACHE_DIR, max_bytes=_MAX_AUDIO_ENTRY_BYTES, budget=budget
            ) as temp:
                if temp.stat().st_size == 0:
                    continue
                temp.replace(target)
            restored += 1

    record = {
        'version': 1,
        'session_id': datetime.now().strftime('%Y%m%d_%H%M%S_%f'),
        'created_at': datetime.now().isoformat(timespec='seconds'),
        'source_file': '',
        'source_name': str(manifest.get('source_name', '') or '导入的工程包'),
        'presentation': link,
        'mark': str(manifest.get('mark', '') or '●'),
        'script_comments_enabled': bool(manifest.get('script_comments_enabled', False)),
        'speaker': str(manifest.get('speaker', '')),
        'generation_profile': segment_audio.public_profile(manifest.get('generation_profile') or {}),
        'notes': {str(k): v for k, v in (manifest.get('notes') or {}).items()},
        'items': [
            segment_audio.public_profile({k: v for k, v in item.items() if k != 'media'})
            for item in manifest.get('items', [])
        ],
        'imported_from_package': True,
    }

    record_path = paths.SESSION_DIR / f'{record["session_id"]}.json'
    temp_record = None
    try:
        with tempfile.NamedTemporaryFile(
            mode='w', encoding='utf-8', dir=record_path.parent,
            prefix=record['session_id'] + '-', suffix='.tmp', delete=False,
        ) as f:
            temp_record = Path(f.name)
            json.dump(record, f, ensure_ascii=False, indent=2)
        temp_record.replace(record_path)
    finally:
        if temp_record is not None:
            temp_record.unlink(missing_ok=True)

    return {
        'record_path': record_path,
        'manifest': manifest,
        'restored': restored,
        'skipped': skipped,
        'has_audio': bool(manifest.get('has_audio', True)),
    }
