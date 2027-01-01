#!/usr/bin/env python3
"""Remove only completed qBittorrent jobs hardlinked into Radarr's library."""
import argparse
import os
from pathlib import Path
import re
import runpy

ROOT = Path(__file__).resolve().parents[1]
worker = runpy.run_path(str(ROOT / 'scripts/verify-movie-audio.py'))
MEDIA = worker['MEDIA']


def imported(q, t, library):
    h = t['hash']
    if not re.fullmatch('[0-9a-f]{40}', h) or t['progress'] != 1 or t['amount_left'] != 0:
        return False
    if t['state'] not in ('uploading','forcedUP','queuedUP','stalledUP','stoppedUP'):
        return False
    save = t['save_path'].rstrip('/')
    if t['category'] == 'radarr' and save == '/downloads':
        folder = MEDIA / 'downloads'
    elif (not t['category'] and worker['TAG'] in t['tags'].split(', ')
          and re.fullmatch('/incomplete/audio-check/[0-9]+/' + h, save)):
        folder = MEDIA / save.lstrip('/')
    else:
        return False
    if folder.resolve() != folder:
        return False
    found = False
    for f in q('torrents/files?hash=' + h):
        path = folder / f['name']
        if not path.is_relative_to(folder) or path.resolve() != path or f['progress'] != 1:
            return False
        if not path.is_file() or path.stat().st_size != f['size']:
            return False
        if path.suffix.lower() in ('.jpg','.jpeg','.png','.txt','.nfo','.srt','.sub','.ass') and f['size'] < 32*1024**2:
            continue
        if (path.suffix.lower() in ('.mkv','.mp4','.avi','.m4v','.ts')
                and re.search(r'(^|[ ._-])sample([ ._-]|$)', path.stem, re.I)
                and f['size'] < 512*1024**2):
            continue
        if path.suffix.lower() not in ('.mkv','.mp4','.avi','.m4v','.ts'):
            return False
        st = path.stat()
        dest = library.get((st.st_dev, st.st_ino))
        if (not dest or not dest.is_relative_to(MEDIA / 'movies') or dest == path
                or st.st_nlink < 2 or not path.samefile(dest) or dest.resolve() != dest):
            return False
        found = True
    return found


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    os.chdir(ROOT)
    if not os.path.ismount(MEDIA.parent):
        raise SystemExit('Media mount unavailable')
    q = worker['login']()
    library = {}
    for movie in worker['api']('movie'):
        if not movie['hasFile']:
            continue
        base = Path(movie['path'])
        if base.parent != Path('/media/movies') or base.name == '..':
            continue
        file = movie['movieFile']
        dest = MEDIA / 'movies' / base.name / file['relativePath']
        if not dest.is_relative_to(MEDIA/'movies'/base.name) or dest.resolve() != dest or not dest.is_file():
            continue
        st = dest.stat()
        if st.st_size == file['size'] and st.st_size > 0:
            library[st.st_dev, st.st_ino] = dest
    for t in q('torrents/info'):
        if not imported(q,t,library):
            continue
        if not args.apply:
            print('Verified:',t['name'][:55])
            continue
        rows = q('torrents/info?hashes='+t['hash'])
        if len(rows)==1 and rows[0]['hash']==t['hash'] and imported(q,rows[0],library):
            q('torrents/delete',hashes=t['hash'],deleteFiles='true')
            print('Requested removal:',t['hash'][:8])


if __name__ == '__main__':
    main()
