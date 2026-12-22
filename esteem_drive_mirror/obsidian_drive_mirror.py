#!/usr/bin/env python3
"""Read-only-to-source Obsidian Markdown -> Google Drive for desktop mirror.

- Copies only explicit configured source trees and .md files.
- Never deletes or modifies source notes.
- Never deletes existing Google Drive content; reports previously copied missing files.
- Does not read credentials, browser profiles, or make API requests.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import os
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONFIG = HERE / 'drive_mirror_config.json'
VAULT_DEFAULT = ''
EXCLUDED = {'.obsidian', '.git', '.trash', 'snapshots', 'archived notes', 'course files', 'attachments', 'private', 'confidential', 'restricted', 'granola transcripts'}
SOURCES = [
    {'source': '02. ICL/Canvas', 'target': 'Canvas Coursework', 'enabled': True},
    {'source': '06. Knowledge Library', 'target': 'Knowledge Library', 'enabled': True},
]

def make_default():
    return {
        'obsidian_vault': VAULT_DEFAULT,
        'drive_mirror_root': '',
        'sources': SOURCES,
        'max_markdown_size_mb': 5,
        'excluded_directories': sorted(EXCLUDED),
    }

def configure():
    if CONFIG.exists():
        config = json.loads(CONFIG.read_text(encoding='utf-8-sig'))
        print('Editing existing configuration:', CONFIG)
    else:
        config = make_default()
    print('Obsidian vault:', config['obsidian_vault'])
    vault = Path(config['obsidian_vault'])
    if not config['obsidian_vault'] or not vault.is_dir():
        typed = input('Enter the full path to the root of your Obsidian vault: ').strip().strip('"')
        vault = Path(typed)
        if not typed or not vault.is_dir():
            raise RuntimeError('Vault folder does not exist; no configuration saved.')
        config['obsidian_vault'] = str(vault)
    print('\nChoose the existing ICL AI Knowledge Mirror folder under the PERSONAL Google Drive account.')
    print('Choose a location outside your Obsidian vault.')
    chosen = None
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.attributes('-topmost', True)
        chosen = filedialog.askdirectory(title='Select personal Google Drive > My Drive > ICL AI Knowledge Mirror', mustexist=True)
        root.destroy()
    except Exception as exc:
        print('Folder chooser unavailable:', str(exc))
    if not chosen:
        chosen = input('Paste its File Explorer path (not a drive.google.com URL): ').strip().strip('"')
    dest = Path(chosen)
    if not dest.is_dir():
        raise RuntimeError('Destination folder does not exist; no configuration saved.')
    if dest.name.casefold() != 'icl ai knowledge mirror':
        entered = input(f'This folder is named {dest.name!r}, not "ICL AI Knowledge Mirror". Use it anyway? Type YES: ')
        if entered != 'YES':
            print('Cancelled.'); return
    if dest.resolve() == vault.resolve() or dest.resolve().is_relative_to(vault.resolve()):
        raise RuntimeError('Destination must not be inside your Obsidian vault.')
    if vault.resolve().is_relative_to(dest.resolve()):
        raise RuntimeError('Destination must not contain your Obsidian vault.')
    config['drive_mirror_root'] = str(dest)
    CONFIG.write_text(json.dumps(config, indent=2, ensure_ascii=False)+'\n', encoding='utf-8')
    print('\nSaved:', CONFIG)
    print('Canvas and Knowledge Library are enabled by default.')
    print('Review drive_mirror_config.json before enabling other sources.')


def hash_file(path: Path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()

def sync():
    if not CONFIG.exists():
        raise RuntimeError('First run configure_drive_mirror_windows.bat')
    config = json.loads(CONFIG.read_text(encoding='utf-8-sig'))
    vault = Path(config['obsidian_vault']).expanduser().resolve()
    dest = Path(config['drive_mirror_root']).expanduser().resolve()
    if not vault.is_dir():
        raise RuntimeError('Obsidian vault not accessible: ' + str(vault))
    if not dest.is_dir():
        raise RuntimeError('Google Drive mirror folder not accessible: ' + str(dest))
    if dest == vault or dest.is_relative_to(vault) or vault.is_relative_to(dest):
        raise RuntimeError('Source and destination overlap; refusing to sync.')
    exclusions = {x.casefold() for x in config.get('excluded_directories', sorted(EXCLUDED))}
    size_limit = int(float(config.get('max_markdown_size_mb', 5)) * 1024 * 1024)
    stats = {'checked':0, 'copied':0, 'unchanged':0, 'skipped':0, 'missing_sources':[], 'source_folders':[]}
    for srcdef in config['sources']:
        if not srcdef.get('enabled', False):
            continue
        source_rel = Path(srcdef['source'])
        target_rel = Path(srcdef['target'])
        if source_rel.is_absolute() or target_rel.is_absolute() or '..' in source_rel.parts or '..' in target_rel.parts:
            raise RuntimeError('Configured source and target paths must be safe relative paths')
        source = (vault / source_rel).resolve()
        target = (dest / target_rel).resolve()
        if not source.is_relative_to(vault) or not target.is_relative_to(dest):
            raise RuntimeError('Unsafe configured path')
        if not source.is_dir():
            stats['missing_sources'].append(str(source))
            continue
        stats['source_folders'].append(str(source_rel))
        for dirpath, dirs, files in os.walk(source, followlinks=False):
            here = Path(dirpath)
            dirs[:] = [d for d in dirs if d.casefold() not in exclusions and not (here / d).is_symlink()]
            for name in files:
                if not name.lower().endswith('.md'):
                    continue
                item = here / name
                stats['checked'] += 1
                if item.is_symlink() or item.stat().st_size > size_limit:
                    stats['skipped'] += 1; continue
                rel = item.relative_to(source)
                out = target / rel
                if out.is_symlink() or (out.exists() and not out.is_file()):
                    stats['skipped'] += 1; continue
                if not out.resolve().is_relative_to(dest):
                    raise RuntimeError('Unsafe destination path: ' + str(out))
                if out.exists() and item.stat().st_size == out.stat().st_size and hash_file(item) == hash_file(out):
                    stats['unchanged'] += 1; continue
                out.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(item, out)
                stats['copied'] += 1
    stamp = datetime.now().astimezone().isoformat(timespec='seconds')
    stats['time'] = stamp
    (HERE / 'latest_mirror_sync.json').write_text(json.dumps(stats, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    print('\nICL Drive Mirror:', stamp)
    print('Source files checked:', stats['checked'])
    print('New/updated Markdown files copied:', stats['copied'])
    print('Unchanged:', stats['unchanged'], '| skipped:', stats['skipped'])
    if stats['missing_sources']:
        print('Missing source folders (check spelling):')
        for s in stats['missing_sources']: print(' -', s)
    print('Mirror:', dest)
    print('No source files were modified and no cloud files were deleted.')
    print('Note: Missing/renamed source notes are NOT automatically removed from the mirror.')
    return stats

def test():
    with tempfile.TemporaryDirectory() as d:
        p = Path(d)
        source = p/'vault'; target = p/'drive'/'ICL AI Knowledge Mirror'; source.mkdir(); target.mkdir(parents=True)
        (source/'02. ICL'/'Canvas'/'Finance').mkdir(parents=True)
        (source/'02. ICL'/'Canvas'/'Finance'/'Assignments.md').write_text('WACC [[DCF]]',encoding='utf-8')
        (source/'02. ICL'/'Canvas'/'Finance'/'Snapshots').mkdir()
        (source/'02. ICL'/'Canvas'/'Finance'/'Snapshots'/'old.md').write_text('excluded')
        # Isolate config for the test by substituting the module path and restoring it afterwards.
        global CONFIG
        old = CONFIG
        try:
            CONFIG=p/'config.json'
            c=make_default(); c['obsidian_vault']=str(source); c['drive_mirror_root']=str(target)
            CONFIG.write_text(json.dumps(c),encoding='utf-8')
            r=sync(); assert r['copied']==1
            copied=target/'Canvas Coursework'/'Finance'/'Assignments.md'
            assert copied.read_text()=='WACC [[DCF]]'
            assert not (target/'Canvas Coursework'/'Finance'/'Snapshots'/'old.md').exists()
            r=sync(); assert r['copied']==0 and r['unchanged']==1
            assert (source/'02. ICL'/'Canvas'/'Finance'/'Assignments.md').read_text()=='WACC [[DCF]]'
            print('PASS: copied, idempotent, excluded snapshots, source unchanged.')
        finally:
            CONFIG=old

if __name__ == '__main__':
    parser=argparse.ArgumentParser()
    x=parser.add_mutually_exclusive_group(required=True)
    x.add_argument('--configure',action='store_true')
    x.add_argument('--sync',action='store_true')
    x.add_argument('--self-test',action='store_true')
    a=parser.parse_args()
    try:
        if a.configure: configure()
        elif a.sync: sync()
        else: test()
    except Exception as exc:
        print('ERROR:',str(exc),file=sys.stderr)
        sys.exit(1)
