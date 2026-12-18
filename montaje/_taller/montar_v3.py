#!/usr/bin/env python3
"""
CV Vivo · montaje v3 con la marca Et Marketing (placas de Julia calculadas + capa de texto).
Uso:  python3 montaje/_taller/montar_v3.py montaje/<token> [--preview] [--placas DIR] [--cuadros t1,t2,...]
Placas (en DIR, por defecto montaje/<token>/placas/): caos.mp4, portada.mp4, tobe.mp4 (1280x720, 30 fps).
--preview: sin voz, con tiempos estimados desde inicio_s/fin_s del guion (para revisar cuadros).
"""
import json, os, sys, asyncio, shutil, tempfile, subprocess, math
import numpy as np, cv2
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import montar as M

TALLER, REPO, OFF, FPS = M.TALLER, M.REPO, M.OFF, 30
W, H = 1280, 720
RF = int(os.environ.get('RENDER_FPS', '30'))

def pal_estimado(V):
    out = []
    for e in V['guion']['escenas']:
        ws = str(e['locucion']).replace('—', ' ').split(); a, b = float(e['inicio_s']), float(e['fin_s']) - 0.4
        step = (b - a) / max(1, len(ws)); out.append([[round(a + k * step, 3), round(a + (k + 0.8) * step, 3)] for k in range(len(ws))])
    return out

class Placa:
    """Lee una placa en orden; si piden un cuadro anterior, reabre."""
    def __init__(self, path): self.path, self.cap, self.idx, self.last = path, None, -1, None
    def get(self, t):
        if not os.path.exists(self.path): return None
        n = max(0, int(round(t * FPS)))
        if self.cap is None or n < self.idx:
            if self.cap: self.cap.release()
            self.cap = cv2.VideoCapture(self.path); self.idx = -1; self.last = None
        while self.idx < n:
            ok, fr = self.cap.read()
            if not ok: break
            self.idx += 1; self.last = fr
        return self.last

async def render(tmp, DUR, placas, salida, solo=None):
    from playwright.async_api import async_playwright
    P = {k: Placa(os.path.join(placas, k + '.mp4')) for k in ('caos', 'portada', 'tobe')}
    async with async_playwright() as p:
        b = await p.chromium.launch(); pg = await b.new_page(viewport={'width': W, 'height': H})
        await pg.goto('file://' + os.path.join(tmp, 'plantilla.html')); await pg.wait_for_function('ready()')
        ff = None
        if not solo:
            ff = subprocess.Popen(['ffmpeg', '-y', '-loglevel', 'error', '-f', 'rawvideo', '-pix_fmt', 'bgr24', '-s', f'{W}x{H}', '-r', str(RF), '-i', '-',
                                  '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-crf', '17', '-preset', 'medium', salida], stdin=subprocess.PIPE)
        ts = solo or [i / RF for i in range(int(RF * DUR))]
        for t in ts:
            pl = await pg.evaluate(f'(()=>{{draw({t});return plate({t})}})()')
            png = await pg.screenshot(type='png', omit_background=True)
            ov = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_UNCHANGED)
            base = None
            if pl: base = P[pl[0]].get(pl[1])
            if base is None: base = np.zeros((H, W, 3), np.uint8); base[:] = (14, 19, 22)
            a = ov[..., 3:4].astype(np.float32) / 255.0 if ov.shape[2] == 4 else np.ones((H, W, 1), np.float32)
            fr = (ov[..., :3].astype(np.float32) * a + base.astype(np.float32) * (1 - a)).astype(np.uint8)
            if solo: cv2.imwrite(os.path.join(tmp, f'cuadro-{t:06.2f}.jpg'), fr, [cv2.IMWRITE_JPEG_QUALITY, 88])
            else: ff.stdin.write(fr.tobytes())
        if ff: ff.stdin.close(); ff.wait()
        await b.close()

def mezcla(mudo, voz, D, DUR, salida):
    ins = ['-i', mudo, '-i', voz, '-stream_loop', '-1', '-i', os.path.join(TALLER, 'musica.mp3')]
    sfx = [('swipe', e['a'] - 0.15, 0.9) for e in D['escenas'][1:]] + [('bass', D['firma'], 0.6)]
    fil = [f'[1:a]adelay={int(OFF*1000)}|{int(OFF*1000)},apad,atrim=0:{DUR},asplit=2[v][vk]',
           f'[2:a]atrim=0:{DUR},volume=0.28,afade=t=out:st={DUR-2.4}:d=2.4[m0]',
           '[m0][vk]sidechaincompress=threshold=0.03:ratio=6:attack=20:release=400[m]']
    tags = ['[v]', '[m]']
    for k, (n, t, vol) in enumerate(sfx):
        ins += ['-i', os.path.join(TALLER, f'sfx-{n}.mp3')]; idx = 3 + k
        fil.append(f'[{idx}:a]adelay={max(0,int(t*1000))}|{max(0,int(t*1000))},volume={vol}[s{k}]'); tags.append(f'[s{k}]')
    fil.append(''.join(tags) + f'amix=inputs={len(tags)}:normalize=0:duration=first,atrim=0:{DUR},alimiter=limit=0.89[a]')
    M.sh('ffmpeg', '-y', '-loglevel', 'error', *ins, '-filter_complex', ';'.join(fil), '-map', '0:v', '-map', '[a]',
         '-c:v', 'copy', '-c:a', 'aac', '-b:a', '160k', '-shortest', '-movflags', '+faststart', salida)

def main():
    dir_ = os.path.abspath(sys.argv[1]); prev = '--preview' in sys.argv
    V = json.load(open(os.path.join(dir_, 'version.json'))); tok = V['token']
    extra = {**(V.get('video') or {})}
    placas = sys.argv[sys.argv.index('--placas') + 1] if '--placas' in sys.argv else os.path.join(dir_, 'placas')
    tmp = tempfile.mkdtemp(prefix='montaje3-')
    if prev:
        pal = pal_estimado(V); wav = None
    else:
        voz = next(os.path.join(dir_, n) for n in ('voz.wav', 'voz.mp3') if os.path.exists(os.path.join(dir_, n)))
        wav, _, _ = M.pcm24(voz, tmp); pal = M.cortes_palabras(dir_, V['guion']['escenas']) or pal_estimado(V)
    cuts = [[g[0][0], g[-1][1]] for g in pal]
    for i in range(len(cuts) - 1): cuts[i][1] = round((pal[i][-1][1] + pal[i + 1][0][0]) / 2, 3)
    D, _ = M.datos(V, cuts, 0, extra, pal)
    fin_voz = pal[-1][-1][1] + OFF
    D['firma'] = round(fin_voz + 0.9, 2); DUR = round(D['firma'] + 3.6, 2)
    D['escenas'][-1]['b'] = DUR
    for k, e in enumerate(D['escenas'][:-1]): e['b'] = D['escenas'][k + 1]['a']
    open(os.path.join(tmp, 'data.js'), 'w').write('window.D=' + json.dumps(D, ensure_ascii=False) + ';')
    shutil.copy(os.path.join(TALLER, 'plantilla-v3.html'), os.path.join(tmp, 'plantilla.html'))
    shutil.copytree(os.path.join(TALLER, 'fuentes-et'), os.path.join(tmp, 'fuentes-et'))
    if '--cuadros' in sys.argv:
        ts = [float(v) for v in sys.argv[sys.argv.index('--cuadros') + 1].split(',')]
        asyncio.run(render(tmp, DUR, placas, None, solo=ts)); print(tmp, DUR); return
    mudo = os.path.join(tmp, 'mudo.mp4'); asyncio.run(render(tmp, DUR, placas, mudo))
    if prev: print('preview', mudo, DUR); return
    out = os.path.join(REPO, 'v', tok + '.mp4'); mezcla(mudo, wav, D, DUR, out)
    M.sh('ffmpeg', '-y', '-loglevel', 'error', '-ss', '20', '-i', out, '-frames:v', '1', '-vf', 'scale=960:-1', '-q:v', '4', os.path.join(REPO, 'v', tok + '.jpg'))
    json.dump({'escenas': [{'a': e['a'], 'b': e['b']} for e in D['escenas']]}, open(os.path.join(REPO, 'v', tok + '.json'), 'w'))
    p = os.path.join(dir_, 'pedido.json'); pe = json.load(open(p)) if os.path.exists(p) else {}
    pe.update(estado='listo', video='v/' + tok + '.mp4', duracion_s=DUR); json.dump(pe, open(p, 'w'), ensure_ascii=False, indent=1)
    print('OK', out, DUR)

if __name__ == '__main__': main()
