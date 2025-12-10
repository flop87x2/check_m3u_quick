#!/usr/bin/env python3
"""
Szybkie sprawdzanie plików .m3u / .m3u8 (bez zapisywania).
Użycie:
  python check_m3u_quick.py file1.m3u file2.m3u8 ...
Opcje:
  --concurrency N     liczba równoległych sprawdzeń (domyślnie 20)
  --no-ffmpeg         nie używaj ffmpeg do testu odtwarzalności
  --no-streamlink     nie używaj streamlink
  --timeout S         timeout HTTP w sekundach (domyślnie 8)
Wyjście: krótkie podsumowanie dla każdego URL.
Wymagania: Python 3.8+, pip install aiohttp m3u8
Opcjonalnie: ffmpeg i/lub streamlink zainstalowane w systemie, jeśli chcesz testy odtwarzalności.
"""
import argparse
import asyncio
import aiohttp
import m3u8
import os
import sys
from urllib.parse import urljoin
import subprocess

async def gather_with_concurrency(n, tasks):
    semaphore = asyncio.Semaphore(n)
    async def sem_task(t):
        async with semaphore:
            return await t
    return await asyncio.gather(*(sem_task(t) for t in tasks))

def parse_m3u_file(path):
    urls = []
    try:
        text = open(path, 'r', encoding='utf-8', errors='ignore').read()
    except Exception as e:
        print(f"[ERROR] Nie mogę otworzyć {path}: {e}", file=sys.stderr)
        return urls
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    i = 0
    while i < len(lines):
        ln = lines[i]
        if ln.startswith('#EXTINF'):
            # next non-empty line is URL (if exists)
            if i+1 < len(lines):
                urls.append(lines[i+1])
                i += 2
            else:
                i += 1
        elif ln.startswith('#'):
            i += 1
        else:
            # plain URL line
            urls.append(ln)
            i += 1
    return urls

async def http_head_get(session, url, timeout):
    try:
        async with session.head(url, timeout=timeout, allow_redirects=True) as r:
            return r.status, r.headers.get('content-type',''), None, None
    except Exception:
        # fallback to GET (may return body)
        try:
            async with session.get(url, timeout=timeout, allow_redirects=True) as r:
                text = await r.text(errors='ignore')
                return r.status, r.headers.get('content-type',''), text, None
        except Exception as e:
            return None, None, None, str(e)

async def check_url_full(url, session, timeout, enable_ffmpeg, enable_streamlink):
    # returns dict {ok:bool, stage:str, detail:str}
    status, ct, text, err = await http_head_get(session, url, timeout)
    if err:
        # unreachable by HEAD/GET
        reason = f"HTTP err: {err}"
        # try playback tests below
    else:
        # quick ok for non-hls
        if (url.lower().endswith('.m3u8') or
            (ct and 'mpegurl' in ct.lower()) or
            (ct and 'application/vnd.apple.mpegurl' in ct.lower())):
            # HLS - parse playlist and try fetch 1-2 segments
            if not text:
                try:
                    async with session.get(url, timeout=timeout) as r:
                        text = await r.text(errors='ignore')
                except Exception as e:
                    return {'ok': False, 'stage': 'playlist_fetch', 'detail': str(e)}
            try:
                pl = m3u8.loads(text)
            except Exception as e:
                return {'ok': False, 'stage': 'playlist_parse', 'detail': str(e)}
            if not pl.segments:
                return {'ok': False, 'stage': 'playlist_empty', 'detail': 'no segments'}
            seg_ok = 0
            for seg in pl.segments[:2]:
                seg_url = urljoin(url, seg.uri)
                try:
                    async with session.get(seg_url, timeout=timeout) as rs:
                        if rs.status == 200:
                            seg_ok += 1
                except Exception:
                    pass
            if seg_ok > 0:
                return {'ok': True, 'stage': 'hls_segments', 'detail': f'{seg_ok} segments ok'}
            else:
                # fallthrough to playback tests
                reason = 'hls segments not reachable'
        else:
            # non-HLS: consider HTTP 2xx-3xx as OK
            if status and 200 <= status < 400:
                return {'ok': True, 'stage': 'http', 'detail': f'status {status}'}
            reason = f'status {status}' if status else 'no status'
    # If here: not ok by HTTP/HLS; try ffmpeg/streamlink if enabled
    if enable_ffmpeg:
        try:
            # run ffmpeg in thread to avoid blocking loop
            proc = await asyncio.to_thread(subprocess.run,
                                           ['ffmpeg','-hide_banner','-loglevel','error','-t','5','-i',url,'-f','null','-'],
                                           capture_output=True,
                                           timeout=30)
            if proc.returncode == 0:
                return {'ok': True, 'stage': 'ffmpeg', 'detail': 'ffmpeg playback ok'}
        except Exception as e:
            # ignore and try streamlink
            pass
    if enable_streamlink:
        try:
            proc = await asyncio.to_thread(subprocess.run,
                                           ['streamlink','--stream-url',url,'best'],
                                           capture_output=True,
                                           timeout=20)
            if proc.returncode == 0 and proc.stdout:
                return {'ok': True, 'stage': 'streamlink', 'detail': 'streamlink found stream'}
        except Exception:
            pass
    # final: not ok
    return {'ok': False, 'stage': 'final', 'detail': reason}

async def run_checks(urls, concurrency, timeout, enable_ffmpeg, enable_streamlink):
    results = {}
    connector = aiohttp.TCPConnector(limit_per_host=10)
    timeout_obj = aiohttp.ClientTimeout(total=None, sock_read=None, sock_connect=None)
    async with aiohttp.ClientSession(connector=connector, timeout=timeout_obj) as session:
        tasks = [check_url_full(u, session, timeout, enable_ffmpeg, enable_streamlink) for u in urls]
        outs = await gather_with_concurrency(concurrency, tasks)
        for u,res in zip(urls, outs):
            results[u] = res
    return results

def uniq_preserve_order(seq):
    seen = set()
    out = []
    for x in seq:
        if x not in seen:
            seen.add(x)
            out.append(x)
    return out

def main():
    ap = argparse.ArgumentParser(description="Quick check of M3U/M3U8 files (no DB).")
    ap.add_argument('files', nargs='+', help='m3u/m3u8 files or plain lists')
    ap.add_argument('--concurrency', type=int, default=20)
    ap.add_argument('--no-ffmpeg', dest='ff', action='store_false', help='disable ffmpeg test')
    ap.add_argument('--no-streamlink', dest='sl', action='store_false', help='disable streamlink test')
    ap.add_argument('--timeout', type=int, default=8)
    args = ap.parse_args()

    all_urls = []
    for p in args.files:
        if os.path.isfile(p):
            urls = parse_m3u_file(p)
            if not urls:
                print(f"[WARN] Brak URLi w {p} (albo plik nie jest rozpoznawany).")
            else:
                print(f"[INFO] Załadowano {len(urls)} URLi z {p}")
            all_urls.extend(urls)
        else:
            print(f"[WARN] Nie znaleziono pliku: {p}", file=sys.stderr)

    all_urls = uniq_preserve_order(all_urls)
    if not all_urls:
        print("Brak URLi do sprawdzenia. Koniec.")
        sys.exit(1)

    print(f"[INFO] Sprawdzam {len(all_urls)} URLi (concurrency={args.concurrency}) ...")
    results = asyncio.run(run_checks(all_urls, args.concurrency, args.timeout, args.ff, args.sl))

    ok = 0
    bad = 0
    for u,res in results.items():
        status = "OK" if res.get('ok') else "BAD"
        stage = res.get('stage','')
        detail = res.get('detail','')
        print(f"{status:4} | {stage:15} | {detail:30} | {u}")
        if res.get('ok'):
            ok += 1
        else:
            bad += 1
    print(f"\nSUMMARY: total={len(all_urls)} ok={ok} bad={bad}")

if __name__ == "__main__":
    main()