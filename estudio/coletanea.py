"""Coletânea longa (mix) por canal: junta as músicas já lançadas que ainda não entraram em nenhum mix e sobe um
vídeo horizontal com capítulos. É a maior alavanca de horas de exibição dos canais de música (meta do YPP:
4.000 h públicas em vídeos longos; horas de Shorts não contam). Grátis: só ffmpeg, Pillow, requests e Gemini.

uso: python estudio/coletanea.py <canal|todos> [--forcar] [--sem-enviar]
ambiente: GEMINI_API_KEY, CANAIS_DIR (channel.json + .env de cada canal), GH_TOKEN, GITHUB_REPOSITORY.

Regras:
- Só músicas cujo vídeo já foi ao ar (data <= hoje) e que nunca entraram em mix ("Vol." novo a cada vez, sem repetir).
- Canal com telefone verificado (longUploadsStatus "allowed"): mix de 8 ou mais músicas, até 90 min.
  Sem verificação o YouTube recusa vídeo acima de 15 min: mix de 4 ou mais músicas, até 14 min 30 s.
- No máximo 1 mix por canal a cada 7 dias, e cada canal só no seu dia da semana (espalha a cota de envios).
- Liga/desliga: "coletanea" em estudio/modo.json.
"""
from __future__ import annotations
import datetime as dt, json, os, re, subprocess, sys, time
from pathlib import Path

import requests

AQUI = Path(__file__).resolve().parent
RAIZ = AQUI.parent
sys.path.insert(0, str(AQUI))
MODO = json.loads((AQUI / "modo.json").read_text())
CANAIS = json.loads((AQUI / "canais.json").read_text())
REPO = os.environ.get("GITHUB_REPOSITORY", "victorarcoslab/music-studio")
TRAB = Path(os.environ.get("COLETANEA_DIR", "/tmp/coletanea"))
AVISO = "Original songs, written and produced with the help of AI tools."
INTERVALO_DIAS = 7
W, H, FPS = 1920, 1080, 6


def log(*a):
    print(time.strftime("[%H:%M:%S]"), *a, flush=True)


def sh(cmd):
    subprocess.run(cmd, check=True)


def dur(p: Path) -> float:
    return float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(p)],
                                capture_output=True, text=True, check=True).stdout.strip())


def ts(s: float) -> str:
    s = int(s)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def dia_do_canal(slug: str) -> int:
    """Dia da semana (0 = segunda) do canal: "dia_mix" fixo em canais.json (não muda quando um canal sai da lista);
    sem ele, a ordem em canais.json, para espalhar ~3 mixes por dia."""
    return CANAIS[slug].get("dia_mix", list(CANAIS).index(slug) % 7)


# ------------------------------------------------------------------ acervo (Release acervo-<canal>)
def acervo(slug: str) -> dict[str, dict]:
    """{data: {"json": url, "mp3": url, "jpg": url}} das músicas guardadas na Release do canal."""
    h = {"Authorization": f"Bearer {os.environ['GH_TOKEN']}"} if os.environ.get("GH_TOKEN") else {}
    r = requests.get(f"https://api.github.com/repos/{REPO}/releases/tags/acervo-{slug}", headers=h, timeout=30)
    if r.status_code == 404:
        return {}
    r.raise_for_status()
    out: dict[str, dict] = {}
    for a in r.json().get("assets", []):
        m = re.fullmatch(r"(\d{4}-\d{2}-\d{2})\.(json|mp3|jpg)", a["name"])
        if m:
            out.setdefault(m[1], {})[m[2]] = a["browser_download_url"]
    return {d: v for d, v in out.items() if {"json", "mp3", "jpg"} <= v.keys()}


def baixar(url: str, dest: Path) -> Path:
    if not dest.exists():
        with requests.get(url, stream=True, timeout=120) as r:
            r.raise_for_status()
            with dest.open("wb") as f:
                for b in r.iter_content(1 << 20):
                    f.write(b)
    return dest


# ------------------------------------------------------------------ título (Gemini, com reserva sem IA)
def titulo_mix(c: dict, faixas: list[dict], minutos: int, vol: int, usados: list[str]) -> dict:
    reserva = {"title": f"{c['nome']} Mix Vol. {vol} | {minutos} Minutes of {c['tags'][0].title()}",
               "hook": f"{minutos} minutes of original {c['tags'][0]} from {c['nome']}, back to back."}
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        return reserva
    import letra
    prompt = f"""Name a {minutos}-minute YouTube music compilation (Vol. {vol}) of ORIGINAL songs by the fictional
music project "{c['nome']}". Its world: {c['mundo']}
Genre keywords: {', '.join(c['tags'])}. Songs in it: {', '.join(f['title'] for f in faixas)}.
Write the title the way popular mix videos are named: a mood or moment the listener is in plus the genre, e.g.
"late night drive", "rainy evening", "tavern at closing time". 45 to 90 characters, Title Case, no emojis,
no ALL CAPS words, never name a real artist, band, film, brand or copyrighted character. It must differ from:
{json.dumps(usados[-20:])}
Answer ONLY JSON: {{"title": str, "hook": "one inviting sentence for the description"}}"""
    try:
        body = {"contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": {"temperature": 1.0, "responseMimeType": "application/json"}}
        for model in letra.MODELS:
            r = requests.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                              params={"key": key}, json=body, timeout=120)
            if r.status_code != 200:
                time.sleep(2)
                continue
            text = "".join(p.get("text", "") for p in r.json()["candidates"][0]["content"]["parts"])
            d = json.loads(re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M))
            t = re.sub(r"\s+", " ", str(d.get("title", ""))).strip()
            if 20 <= len(t) <= 95 and t.lower() not in {u.lower() for u in usados}:
                return {"title": t, "hook": str(d.get("hook", reserva["hook"])).strip()[:300]}
    except Exception as e:  # noqa: BLE001
        log("título pelo Gemini falhou, usando o de reserva:", type(e).__name__)
    return reserva


# ------------------------------------------------------------------ imagens
def quadro(capa: Path, titulo: str, n: int, total: int, nome: str, fonte: Path, saida: Path):
    from PIL import Image, ImageDraw, ImageFilter, ImageFont
    im = Image.open(capa).convert("RGB")
    fundo = im.resize((W, int(W * im.height / im.width))).crop((0, 0, W, H)).filter(ImageFilter.GaussianBlur(28))
    fundo = Image.blend(fundo, Image.new("RGB", (W, H), (0, 0, 0)), 0.45)
    lado = 640
    fr = im.resize((lado, lado)) if im.width == im.height else im.resize((int(lado * im.width / im.height), lado))
    x = (W - fr.width) // 2
    fundo.paste(fr, (x, 150))
    d = ImageDraw.Draw(fundo)
    size = 64
    while size > 30 and ImageFont.truetype(str(fonte), size).getlength(titulo) > W - 200:
        size -= 4
    d.text((W // 2, 880), titulo, font=ImageFont.truetype(str(fonte), size), fill="white", anchor="mm",
           stroke_width=3, stroke_fill="black")
    d.text((W // 2, 960), f"{n} / {total}  ·  {nome}", font=ImageFont.truetype(str(fonte), 34),
           fill=(235, 235, 235), anchor="mm", stroke_width=2, stroke_fill="black")
    fundo.save(saida, quality=92)


def capa_mix(capa: Path, minutos: int, vol: int, nome: str, fonte: Path, saida: Path):
    from PIL import Image, ImageDraw, ImageFont
    im = Image.open(capa).convert("RGB")
    im = im.resize((1280, int(1280 * im.height / im.width))).crop((0, 0, 1280, 720))
    d = ImageDraw.Draw(im, "RGBA")
    d.rectangle([0, 0, 1280, 720], fill=(0, 0, 0, 70))
    grande = f"{minutos} MIN" if minutos < 60 else (f"{minutos // 60} HOUR" + ("S" if minutos >= 120 else ""))
    d.text((640, 330), grande, font=ImageFont.truetype(str(fonte), 190), fill="white", anchor="mm",
           stroke_width=8, stroke_fill=(0, 0, 0, 230))
    d.text((640, 500), f"MIX VOL. {vol}", font=ImageFont.truetype(str(fonte), 70), fill=(255, 225, 120), anchor="mm",
           stroke_width=4, stroke_fill=(0, 0, 0, 230))
    d.text((640, 640), nome, font=ImageFont.truetype(str(fonte), 44), fill="white", anchor="mm",
           stroke_width=3, stroke_fill=(0, 0, 0, 230))
    im.save(saida, quality=90)


# ------------------------------------------------------------------ um canal
def fazer(slug: str, forcar: bool, enviar: bool) -> str:
    c = CANAIS[slug]
    if c.get("ativo") is False:
        return "canal desligado"
    hoje = dt.datetime.now(dt.timezone.utc).date()
    ep = RAIZ / "estado" / f"{slug}.json"
    estado = json.loads(ep.read_text()) if ep.exists() else {"musicas": []}
    mixes = estado.setdefault("coletaneas", [])
    if not forcar:
        if hoje.weekday() != dia_do_canal(slug):
            return "não é o dia deste canal"
        if mixes and (hoje - dt.date.fromisoformat(mixes[-1]["data"])).days < INTERVALO_DIAS:
            return "mix recente"
    ch = None
    longo_ok = False
    if enviar:
        from yt_channel import Channel
        ch = Channel(slug)
        longo_ok = ch.me().get("status", {}).get("longUploadsStatus") == "allowed"
    teto, minimo = (90 * 60, 8) if longo_ok else (14 * 60 + 30, 4)
    minimo = int(os.environ.get("COLETANEA_MIN", minimo))      # só para ensaio
    usadas = {d for m in mixes for d in m["musicas"]}
    videos = {m["data"]: m.get("videos", {}).get("longo") for m in estado["musicas"]}
    titulos = {m["data"]: m.get("title") for m in estado["musicas"]}
    disp = {d: v for d, v in acervo(slug).items() if d not in usadas and dt.date.fromisoformat(d) <= hoje}
    if len(disp) < minimo:
        return f"só {len(disp)} músicas novas lançadas (mínimo {minimo})"
    pasta = TRAB / slug
    pasta.mkdir(parents=True, exist_ok=True)
    faixas, total = [], 0.0
    for d in sorted(disp):
        mp3 = baixar(disp[d]["mp3"], pasta / f"{d}.mp3")
        s = dur(mp3)
        if total + s > teto:
            break
        meta = json.loads(baixar(disp[d]["json"], pasta / f"{d}.json").read_text())
        faixas.append({"data": d, "mp3": mp3, "jpg": baixar(disp[d]["jpg"], pasta / f"{d}.jpg"), "s": s,
                       "title": meta.get("title") or titulos.get(d) or d, "video": meta.get("video") or videos.get(d)})
        total += s
    if len(faixas) < minimo:
        return f"só {len(faixas)} músicas cabem em {teto // 60} min (mínimo {minimo})"
    vol = len(mixes) + 1
    minutos = int(total // 60)
    fonte = RAIZ / "fontes" / c["fonte"]
    log(f"{slug}: mix vol. {vol}, {len(faixas)} músicas, {ts(total)}")

    # vídeo: um quadro por música (capa + título), áudio emendado; capítulos no tempo exato de cada faixa
    lista_img, lista_aud, cap, t = [], [], [], 0.0
    for i, f in enumerate(faixas, 1):
        img = pasta / f"q{i:02d}.jpg"
        quadro(f["jpg"], f["title"], i, len(faixas), c["nome"], fonte, img)
        lista_img += [f"file '{img}'", f"duration {f['s']:.3f}"]
        lista_aud.append(f"file '{f['mp3']}'")
        cap.append((t, f["title"], f["video"]))
        t += f["s"]
    lista_img.append(f"file '{pasta / f'q{len(faixas):02d}.jpg'}'")
    (pasta / "img.txt").write_text("\n".join(lista_img) + "\n")
    (pasta / "aud.txt").write_text("\n".join(lista_aud) + "\n")
    video = pasta / "mix.mp4"
    sh(["ffmpeg", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(pasta / "img.txt"),
        "-f", "concat", "-safe", "0", "-i", str(pasta / "aud.txt"),
        "-vf", f"fps={FPS},format=yuv420p", "-c:v", "libx264", "-preset", "veryfast", "-tune", "stillimage", "-crf", "24",
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-shortest", "-movflags", "+faststart", str(video)])
    thumb = pasta / "thumb.jpg"
    capa_mix(faixas[0]["jpg"], minutos, vol, c["nome"], fonte, thumb)

    nome = titulo_mix(c, faixas, minutos, vol, [m.get("title", "") for m in mixes])
    linhas = [f"{ts(a)} {b}" for a, b, _ in cap]
    links = [f"{b}: https://youtu.be/{v}" for _, b, v in cap if v]
    desc = (f"{nome['hook']}\n\n{c['nome']} - Mix Vol. {vol} ({len(faixas)} songs, {ts(total)})\n\nTracklist:\n"
            + "\n".join(linhas) + ("\n\nFull song videos with lyrics:\n" + "\n".join(links) if links else "")
            + f"\n\n{AVISO}")
    tags = c["tags"] + [c["nome"], f"{c['tags'][0]} mix", f"{c['tags'][0]} playlist", "music mix"]
    reg = {"vol": vol, "data": hoje.isoformat(), "title": nome["title"], "musicas": [f["data"] for f in faixas],
           "segundos": round(total)}
    if not enviar:
        log("sem envio: mix pronto em", video)
        return "pronto sem enviar"
    quando = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:00Z")
    pl = ch.playlist(f"{c['nome']}: Long Mixes", f"Long non-stop mixes of original songs from {c['nome']}.")
    if pl:
        desc = desc.replace(f"\n\n{AVISO}", f"\n\nMore long mixes: https://www.youtube.com/playlist?list={pl}\n\n{AVISO}")
    v = ch.upload(video, nome["title"], desc[:5000], tags, publish_at=quando, thumbnail=thumb)
    reg["video"] = v["id"]
    if pl:
        log("playlist:", "ok" if ch.playlist_add(pl, v["id"]) else "falhou")
    mixes.append(reg)
    ep.write_text(json.dumps(estado, indent=1))
    log(f"{slug}: mix enviado https://youtu.be/{v['id']} (vai ao ar {quando})",
        "capa ok" if v.get("thumbnail_ok") else "sem capa própria")
    return "enviado " + v["id"]


def main():
    alvo = sys.argv[1] if len(sys.argv) > 1 else "todos"
    forcar, enviar = "--forcar" in sys.argv, "--sem-enviar" not in sys.argv and bool(MODO.get("publicar"))
    if not MODO.get("coletanea", True) and not forcar:
        log("coletânea desligada em estudio/modo.json"); return 0
    slugs = list(CANAIS) if alvo == "todos" else [s for s in alvo.split(",") if s in CANAIS]
    falhas = 0
    for s in slugs:
        try:
            log(f"{s}: {fazer(s, forcar, enviar)}")
        except Exception as e:  # noqa: BLE001  (um canal com problema não para os outros)
            falhas += 1
            log(f"{s}: FALHOU {type(e).__name__}: {str(e)[:300]}")
    return 1 if slugs and falhas == len(slugs) else 0


if __name__ == "__main__":
    sys.exit(main())
