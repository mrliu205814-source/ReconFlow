"""Publish only entry-referenced static files to immutable version directories."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import uuid

from .layout_lifecycle import reject_links, reject_single_link

ASSET_REFERENCE = re.compile(r'(?P<prefix>(?:src|href)=["\'])/uic/assets/(?P<name>[A-Za-z0-9_.-]+)(?:\?[^"\']*)?(?P<quote>["\'])')
RELEASE_ID = re.compile(r'[0-9a-f]{64}')
ASSET_NAME = re.compile(r'[A-Za-z0-9_-][A-Za-z0-9_.-]*\.(?:js|css|svg|png|jpg|jpeg|gif|ico|webp|woff|woff2|ttf)')


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _atomic_json(path: Path, value: dict) -> None:
    temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        with temporary.open('x', encoding='utf-8') as stream:
            json.dump(value, stream, sort_keys=True, separators=(',', ':'))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


class StaticReleases:
    def __init__(self, root: Path):
        self.root = reject_links(root).resolve()

    def manifest(self, release_id: str, *, verify: bool = False) -> dict:
        if not RELEASE_ID.fullmatch(str(release_id)):
            raise ValueError('Invalid static release ID')
        directory = reject_links(self.root / 'releases' / release_id)
        record = json.loads(reject_links(directory / 'manifest.json').read_text(encoding='utf-8'))
        files = record.get('files')
        if (record.get('version') != 1 or record.get('release_id') != release_id
                or not isinstance(files, dict) or 'index.html' not in files):
            raise ValueError('Invalid static release manifest')
        for name, checksum in files.items():
            if name != 'index.html' and (not name.startswith('assets/') or not ASSET_NAME.fullmatch(name[7:])):
                raise ValueError('Unsafe static manifest path')
            if not RELEASE_ID.fullmatch(str(checksum)):
                raise ValueError('Invalid static file checksum')
            path = reject_links(directory / name)
            if verify and (not path.is_file() or _digest(path.read_bytes()) != checksum):
                raise ValueError('Static release content differs from manifest')
        return record

    def current(self) -> dict:
        pointer = json.loads(reject_links(self.root / 'current.json').read_text(encoding='utf-8'))
        return self.manifest(pointer.get('release_id', ''))

    def asset(self, release_id: str, name: str) -> Path | None:
        try:
            record = self.manifest(release_id)
            if name not in record['files']:
                return None
            path = reject_links(self.root / 'releases' / release_id / name)
            return path if path.is_file() else None
        except (OSError, ValueError, TypeError):
            return None


def prepare_release(source: Path, root: Path) -> dict:
    source = reject_links(source).resolve()
    root = reject_links(root).resolve()
    entry = reject_links(source / 'index.html').read_text(encoding='utf-8-sig')
    names = sorted({match['name'] for match in ASSET_REFERENCE.finditer(entry)})
    if not names or any(not ASSET_NAME.fullmatch(name) for name in names):
        raise ValueError('Entry has no valid static asset references')
    payloads = {name: reject_links(source / name).read_bytes() for name in names}
    source_hashes = {'index.html': _digest(entry.encode()), **{name: _digest(data) for name, data in payloads.items()}}
    release_id = _digest(json.dumps({'version': 1, 'source': source_hashes}, sort_keys=True).encode())
    entry = ASSET_REFERENCE.sub(lambda match: match['prefix'] + '/uic/releases/' + release_id + '/assets/' + match['name'] + match['quote'], entry)
    directory = root / 'releases' / release_id
    root.mkdir(parents=True, exist_ok=True)
    (root / 'releases').mkdir(exist_ok=True)
    reject_links(root / 'releases')
    if directory.exists():
        return StaticReleases(root).manifest(release_id, verify=True)
    stage = root / 'releases' / ('prepare-' + uuid.uuid4().hex)
    stage.mkdir()
    try:
        (stage / 'assets').mkdir()
        files = {}
        for name, data in {'index.html': entry.encode('utf-8'), **{'assets/' + name: data for name, data in payloads.items()}}.items():
            with (stage / name).open('xb') as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            files[name] = _digest(data)
        record = {'version': 1, 'release_id': release_id, 'files': files, 'source_files': source_hashes}
        _atomic_json(stage / 'manifest.json', record)
        stage.rename(directory)
    finally:
        if stage.exists():
            # This directory was just created here; never clean the release root.
            checked_stage = reject_links(stage).resolve()
            if checked_stage.parent != reject_links(root / 'releases').resolve():
                raise ValueError('Prepared directory escaped the release root')
            shutil.rmtree(checked_stage)
    return StaticReleases(root).manifest(release_id, verify=True)


def activate_release(root: Path, release_id: str) -> dict:
    releases = StaticReleases(root)
    record = releases.manifest(release_id, verify=True)
    _atomic_json(releases.root / 'current.json', {'version': 1, 'release_id': release_id})
    return record


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['prepare', 'activate'])
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--source', type=Path)
    parser.add_argument('--release-id')
    args = parser.parse_args()
    if args.action == 'prepare':
        if args.source is None: parser.error('--source is required')
        result = prepare_release(args.source, args.root)
    else:
        if args.release_id is None: parser.error('--release-id is required')
        result = activate_release(args.root, args.release_id)
    print(json.dumps(result, sort_keys=True))


if __name__ == '__main__':
    main()
