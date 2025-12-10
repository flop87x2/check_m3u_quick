import asyncio
import aiohttp
import m3u8
from urllib.parse import urljoin
import os
import subprocess

MAX_CONCURRENT = int(os.environ.get('CHECK_CONCURRENCY','20'))
TIMEOUT = int(os.environ.get('CHECK_TIMEOUT','8'))
ENABLE_FFTEST = os.environ.get('ENABLE_FFTEST','1') == '1'
ENABLE_STREAMLINK = os.environ.get('ENABLE_STREAMLINK','1') == '1'

async def check_url(session, url):
    try:
        async with session.head(url, timeout=TIMEOUT, allow_redirects=True) as r:
            status = r.status
            ct = r.headers.get('content-type','')
            return {'status': status, 'content-type': ct}
    except Exception:
        # fallback to GET
        try:
            async with session.get(url, timeout=TIMEOUT, allow_redirects=True) as r:
                status = r.status
                ct = r.headers.get('content-type','')
                text = await r.text()
                return {'status': status, 'content-type': ct, 'text': text}
        except Exception as e:
            return {'error': str(e)}

async def check_url_full(url):
    sem = asyncio.Semaphore(MAX_CONCURRENT)
    async with aiohttp.ClientSession() as session:
        async with sem:
            res = await check_url(session, url)
            ok = False
            err = None
            if res.get('error'):
                err = res['error']
            else:
                ct = res.get('content-type','')
                text = res.get('text','')
                if url.endswith('.m3u8') or 'mpegurl' in ct or 'application/vnd.apple.mpegurl' in ct:
                    # try to parse playlist
                    if not text:
                        try:
                            async with session.get(url, timeout=TIMEOUT) as r:
                                text = await r.text()
                        except Exception as e:
                            err = str(e)
                    try:
                        pl = m3u8.loads(text)
                        if pl.segments:
                            # fetch up to 2 segments
                            seg_ok = 0
                            for seg in pl.segments[:2]:
                                seg_url = urljoin(url, seg.uri)
                                try:
                                    async with session.get(seg_url, timeout=TIMEOUT) as rs:
                                        if rs.status == 200:
                                            seg_ok +=1
                                except Exception:
                                    pass
                            ok = seg_ok>0
                        else:
                            ok = False
                    except Exception as e:
                        err = str(e)
                else:
                    ok = res.get('status') and 200 <= res['status'] < 400
            # optionally run ffmpeg or streamlink for a short playback test
            if not ok and ENABLE_FFTEST:
                try:
                    p = subprocess.run(['ffmpeg','-t','5','-i',url,'-f','null','-'], capture_output=True, timeout=20)
                    if p.returncode == 0:
                        ok = True
                except Exception:
                    pass
            if not ok and ENABLE_STREAMLINK:
                try:
                    p = subprocess.run(['streamlink','--stream-url',url,'best'], capture_output=True, timeout=15)
                    if p.returncode == 0 and p.stdout:
                        ok = True
                except Exception:
                    pass
            return {'ok': ok, 'error': err}

async def check_many(urls):
    sem = asyncio.Semaphore(MAX_CONCURRENT)
    async with aiohttp.ClientSession() as session:
        async def _chk(u):
            async with sem:
                return await check_url_full(u)
        tasks = [asyncio.create_task(_chk(u)) for u in urls]
        return await asyncio.gather(*tasks)