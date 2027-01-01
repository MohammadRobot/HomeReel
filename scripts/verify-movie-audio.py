#!/usr/bin/env python3
"""Stage Radarr candidates separately and verify local video streams before import."""
import argparse, os, re, time, subprocess, shutil, fcntl
from pathlib import Path
import xml.etree.ElementTree as ET
import urllib.request as u,urllib.parse as P,http.cookiejar,json,sqlite3
def login():
    db=sqlite3.connect('file:config/radarr/radarr.db?mode=ro',uri=True)
    cfg=json.loads(db.execute("select Settings from DownloadClients where Implementation='QBittorrent' and Enable=1").fetchone()[0])
    db.close()
    cfg={k.lower():v for k,v in cfg.items()}
    op=u.build_opener(u.HTTPCookieProcessor(http.cookiejar.CookieJar()),u.ProxyHandler({}))
    def qb(path,**args):
        body=P.urlencode(args).encode() if args else None
        with op.open(u.Request(base+'/api/v2/'+path,data=body,headers={'Referer':base+'/','Origin':base}),timeout=15) as r:
            data=r.read()
            return json.loads(data) if data.startswith((b'[',b'{')) else data.strip()
    if qb('auth/login',username=cfg['username'],password=cfg['password'])==b'Fails.':
        raise RuntimeError('qBittorrent authentication failed')
    qb("app/version")
    return qb

ROOT = Path(__file__).resolve().parents[1]
MEDIA = Path('/mnt/data/media')
STAGE = MEDIA / 'incomplete' / 'audio-check'
TAG = 'homereel-audio-check'
G = 1024**3
base = os.getenv('QBT_URL', 'http://192.168.2.10:8080')
rad = os.getenv('RADARR_URL', 'http://192.168.2.10:7878')

def api(path, data=None):
    key = ET.parse('config/radarr/config.xml').findtext('ApiKey')
    req = u.Request(rad+'/api/v3/'+path, headers={'X-Api-Key': key,'Content-Type':'application/json'},
                    data=json.dumps(data).encode() if data else None)
    with u.build_opener(u.ProxyHandler({})).open(req,timeout=90) as r:
        return json.load(r)

def eligible(r):
    reasons = r['rejections']
    return (len(reasons)==1 and reasons[0].startswith('Custom Formats Reject missing Dolby 5.1 label have score ')
            and r['quality']['quality']['resolution']==2160 and (r.get('seeders') or 0)>=1
            and not re.search(r'\bmp4\b',r['title'],re.I) and 0<r['size']<=80*G
            and re.fullmatch('[0-9a-fA-F]{40}',r.get('infoHash') or '')
            and ('xt=urn:btih:'+r['infoHash']).lower() in (r.get('magnetUrl') or '').lower())

def probe(path):
    with path.open('rb') as src:
        p=subprocess.run(['docker','compose','exec','-T','jellyfin','/usr/lib/jellyfin-ffmpeg/ffprobe',
            '-v','quiet','-protocol_whitelist','pipe','-f','matroska','-show_streams','-of','json','pipe:0'],
            input=src.read(12*1024**2),capture_output=True,timeout=25)
    if p.returncode: return None
    streams=json.loads(p.stdout).get('streams',[])
    if not any(s.get('width',0)>=3840 and s.get('height',0)>=1600 and not s.get('disposition',{}).get('attached_pic') for s in streams if s['codec_type']=='video'):
        return None
    tracks=[s for s in streams if s['codec_type']=='audio']
    if not tracks: return None
    return next((s['codec_name'] for s in tracks if s.get('codec_name') in ('ac3','eac3')
                 and s.get('channels')==6 and s.get('channel_layout') in ('5.1','5.1(side)')
                 and not re.search('commentary|descriptive',s.get('tags',{}).get('title',''),re.I)),False)

def inspect(q,h,mid):
    target='/incomplete/audio-check/'+str(mid)+'/'+h
    rows=q('torrents/info?hashes='+h)
    if not rows:return None
    t=rows[0]
    if TAG not in t['tags'].split(', ') or t['save_path'].rstrip('/')!=target or t['category']:
        raise RuntimeError('Unrelated torrent')
    if t['state'] in ('error','missingFiles'):return False
    if t['total_size']<=0:return None
    files=q('torrents/files?hash='+h)
    main=[f for f in files if f['size']>G]
    if len(main)!=1 or not main[0]['name'].lower().endswith('.mkv') or t['total_size']>80*G:return False
    f=main[0]
    folder=STAGE/str(mid)/h
    path=folder/f['name']
    if not path.is_relative_to(folder) or path.resolve()!=path:return False
    if not path.is_file():return None
    start,end=f['piece_range']
    pieces=q('torrents/pieceStates?hash='+h)
    count=1+(12*1024**2)//q('torrents/properties?hash='+h)['piece_size']
    stop=min(end+1,start+count+1)
    if start<0 or stop<=start or len(pieces)<stop or not all(i==2 for i in pieces[start:stop]):return None
    codec=probe(path)
    if not codec:return False
    if t['progress']<1 or f['progress']<1:return 'verified'
    movie=api('movie/'+str(mid))
    dest=Path(movie['path'])
    if movie['hasFile']:return 'done'
    if dest.parent!=Path('/media/movies') or dest.name=='..':return 'review'
    directory=MEDIA/'movies'/dest.name
    if directory.resolve()!=directory or (directory.exists() and any(directory.iterdir())):return 'review'
    directory.mkdir(exist_ok=True)
    label='DDP5.1' if codec=='eac3' else 'DD5.1'
    os.link(path,directory/(dest.name+' 2160p '+label+'.mkv'))
    api('command',{'name':'RescanMovie','movieId':mid})
    return 'done'

def main(ids):
    os.chdir(ROOT)
    lock=open('config/audio-check.lock','a')
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    if not os.path.ismount('/mnt/data'):raise RuntimeError('Media volume unavailable')
    q=login()
    if STAGE.resolve()!=STAGE:raise RuntimeError('Unexpected staging path')
    STAGE.mkdir(mode=0o700,exist_ok=True)
    pending={}
    for t in q('torrents/info?tag='+TAG):
        if t['state'].startswith('stopped'):continue
        if re.fullmatch('/incomplete/audio-check/[0-9]+/'+t['hash'],t['save_path'].rstrip('/')):
            pending[int(t['save_path'].rstrip('/').split('/')[-2])]=t['hash']
    def poll():
        for mid,h in list(pending.items()):
            result=inspect(q,h,mid)
            if result in ('done','review',False):
                q('torrents/stop',hashes=h)
                print(mid,'finished:',result)
                del pending[mid]
    poll()
    for mid in ids:
        movie=api('movie/'+str(mid))
        if mid in pending or movie['hasFile'] or not movie['isAvailable'] or not movie['monitored']:continue
        if any(x['movieId']==mid for x in api('queue?pageSize=500')['records']):continue
        choices=sorted(filter(eligible,api('release?movieId='+str(mid))),key=lambda r:-r['seeders'])
        print(mid,'eligible candidates:',len(choices))
        for r in choices:
            poll()
            h=r['infoHash'].lower()
            existing=q('torrents/info?hashes='+h)
            if existing and (TAG not in existing[0]['tags'].split(', ') or existing[0]['total_size']>0):continue
            reserve=sum(t['amount_left'] for t in q('torrents/info') if t['amount_left']>0)
            if shutil.disk_usage(STAGE).free-reserve-r['size']<180*G:continue
            target='/incomplete/audio-check/'+str(mid)+'/'+h
            if existing and existing[0]['save_path'].rstrip('/')!=target:continue
            stage_dir=STAGE/str(mid)/h
            if stage_dir.resolve()!=stage_dir or (not existing and stage_dir.exists()):continue
            magnet='magnet:?xt=urn:btih:'+h
            if existing:
                q('torrents/start',hashes=h)
            else:
                q('torrents/add',urls=magnet,savepath=target,tags=TAG,autoTMM='false',
                  sequentialDownload='true',firstLastPiecePrio='true',stopped='false')
            print(mid,'staged',r['size']//G,'GiB')
            result=None
            try:
                for tick in range(36):
                    time.sleep(5)
                    result=inspect(q,h,mid)
                    if result is not None:break
                    if tick==0 and q('torrents/info?hashes='+h):
                        q('torrents/setForceStart',hashes=h,value='true')
            finally:
                rows=q('torrents/info?hashes='+h)
                if rows and TAG in rows[0]['tags'].split(', ') and rows[0]['save_path'].rstrip('/')==target:
                    q('torrents/setForceStart',hashes=h,value='false')
                    if result!='verified':q('torrents/stop',hashes=h)
            print(mid,'probe:',result)
            if result=='verified':pending[mid]=h
            if result:break
    for _ in range(1440):
        if not pending:break
        time.sleep(60)
        poll()

if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('ids',nargs='+',type=int)
    main(parser.parse_args().ids)
