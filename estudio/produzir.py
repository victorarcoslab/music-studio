"""Produz o próximo dia de um canal: letra -> tomadas -> revisor -> volume -> capa -> vídeo + 3 Shorts -> envio agendado.

uso: python estudio/produzir.py <canal>
ambiente: GEMINI_API_KEY, PUBLICAR=1 (sem isso não envia nada), TOMADAS (padrão 2), DIAS_A_FRENTE (padrão 7),
          ACE_DIR (acestep.cpp compilado, com models/), CANAIS_DIR (pastas com channel.json + .env de cada canal).
"""
from __future__ import annotations
import datetime as dt, json, os, re, shutil, subprocess, sys, time
from pathlib import Path

AQUI = Path(__file__).resolve().parent
RAIZ = AQUI.parent
sys.path.insert(0, str(AQUI))
import letra as letra_mod  # noqa: E402

ACE = Path(os.environ.get("ACE_DIR", "/tmp/ace"))
MODO = json.loads((AQUI / "modo.json").read_text())
PUBLICAR = bool(MODO.get("publicar")) and os.environ.get("DRY_RUN", "0") != "1"
TOMADAS = int(os.environ.get("TOMADAS", "2"))
DIAS = int(os.environ.get("DIAS_A_FRENTE", "7"))
AVISO = "Original song, written and produced with the help of AI tools."


def sh(cmd, **kw):
    return subprocess.run(cmd, check=True, **kw)


def log(*a):
    print(time.strftime("[%H:%M:%S]"), *a, flush=True)


def proximo_dia(estado: dict) -> str | None:
    hoje = dt.datetime.now(dt.timezone.utc).date()
    feitos = sorted(m["data"] for m in estado["musicas"])
    prox = max(hoje + dt.timedelta(days=1), dt.date.fromisoformat(feitos[-1]) + dt.timedelta(days=1)) if feitos \
        else hoje + dt.timedelta(days=1)
    dias = MODO.get("dias_semana")                 # cadência: só nestes dias da semana (0=segunda); ausente = todo dia
    if isinstance(dias, list) and dias:
        while prox.weekday() not in dias:
            prox += dt.timedelta(days=1)
    return None if (prox - hoje).days > DIAS else prox.isoformat()


def tomada(pedido: dict, pasta: Path, i: int) -> dict | None:
    w = pasta / f"t{i}"
    w.mkdir(parents=True, exist_ok=True)
    (w / "req.json").write_text(json.dumps(pedido))
    t = time.time()
    try:
        sh([str(ACE / "build/ace-lm"), "--models", str(ACE / "models"), "--request", "req.json"], cwd=w,
           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        sh([str(ACE / "build/ace-synth"), "--models", str(ACE / "models"), "--request", "req0.json"], cwd=w,
           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        sh(["ffmpeg", "-loglevel", "error", "-y", "-i", "req00.mp3", "-af", "loudnorm=I=-22:TP=-2:LRA=11",
            "-ar", "48000", "-b:a", "192k", "musica.mp3"], cwd=w)
        sh([sys.executable, str(RAIZ / "teste/revisor.py"), "musica.mp3", "req.json", "revisor.json"], cwd=w)
    except subprocess.CalledProcessError as e:
        log(f"tomada {i} falhou: {e}")
        return None
    r = json.loads((w / "revisor.json").read_text())
    r.update(mp3=str(w / "musica.mp3"), segundos=round(time.time() - t))
    alvo = pedido["duration"]
    r["nota"] = r["palavras_da_letra_ouvidas"] - (0.5 if not r["volume_ok"] else 0) - (0.5 if r["duracao_s"] < alvo * 0.8 else 0)
    log(f"tomada {i}: {r['segundos']} s, letra ouvida {r['palavras_da_letra_ouvidas']}, {r['lufs']} LUFS, nota {r['nota']:.2f}")
    return r


def capa_com_titulo(capa: Path, titulo: str, canal: str, fonte: Path, saida: Path):
    from PIL import Image, ImageDraw, ImageFont
    im = Image.open(capa).convert("RGB").resize((1280, 720))
    d = ImageDraw.Draw(im, "RGBA")
    d.rectangle([0, 470, 1280, 720], fill=(0, 0, 0, 120))
    size = 92
    while size > 40 and ImageFont.truetype(str(fonte), size).getlength(titulo) > 1180:
        size -= 4
    f = ImageFont.truetype(str(fonte), size)
    d.text((640, 570), titulo, font=f, fill="white", anchor="mm", stroke_width=4, stroke_fill=(0, 0, 0, 220))
    d.text((640, 665), canal, font=ImageFont.truetype(str(fonte), 40), fill=(255, 255, 255, 230), anchor="mm",
           stroke_width=2, stroke_fill=(0, 0, 0, 220))
    im.save(saida, quality=90)


def main():
    slug = sys.argv[1]
    canal = json.loads((AQUI / "canais.json").read_text())[slug]
    if canal.get("ativo") is False:
        log(f"{slug}: canal ainda não ativo, nada a fazer")
        return
    estado_p = RAIZ / "estado" / f"{slug}.json"
    estado = json.loads(estado_p.read_text()) if estado_p.exists() else {"musicas": []}
    data = proximo_dia(estado)
    if not data:
        log(f"{slug}: já tem {DIAS} dias à frente, nada a fazer")
        return
    # horário de ir ao ar perto demais (menos de 3 h): esta música fica para o dia seguinte
    agora = dt.datetime.now(dt.timezone.utc)
    if dt.datetime.fromisoformat(data).replace(hour=canal["hora_utc"], tzinfo=dt.timezone.utc) < agora + dt.timedelta(hours=3):
        data = (dt.date.fromisoformat(data) + dt.timedelta(days=1)).isoformat()
        while isinstance(MODO.get("dias_semana"), list) and MODO["dias_semana"] and \
                dt.date.fromisoformat(data).weekday() not in MODO["dias_semana"]:
            data = (dt.date.fromisoformat(data) + dt.timedelta(days=1)).isoformat()
    if os.environ.get("RODADA") == "extra":
        # 2ª rodada do dia: só recupera canal atrasado ou enche a folga de 1 em cada 5 canais por dia,
        # para o total de envios ficar bem abaixo do limite diário de uploads do YouTube.
        hoje = dt.datetime.now(dt.timezone.utc).date()
        a_frente = (dt.date.fromisoformat(data) - hoje).days - 1
        todos = list(json.loads((AQUI / "canais.json").read_text()))
        if a_frente >= 2 and todos.index(slug) % 5 != hoje.toordinal() % 5:
            log(f"{slug}: rodada extra, {a_frente} dia(s) à frente e não é a vez deste canal; nada a fazer")
            return
    seed = int(data.replace("-", "")) + len(estado["musicas"])
    pasta = Path(os.environ.get("TRABALHO", "/tmp/prod")) / slug / data
    shutil.rmtree(pasta, ignore_errors=True)
    pasta.mkdir(parents=True)
    log(f"{slug}: produzindo {data}")

    # 1. letra
    if os.environ.get("GEMINI_API_KEY"):
        L = letra_mod.nova_letra(canal, estado["musicas"], seed)
    else:   # só para teste sem chave: usa a letra fixa de teste
        ped = json.loads((RAIZ / "teste" / f"{slug}.json").read_text())
        L = {"title": "Test Song " + data, "theme": "teste", "lyrics": ped["lyrics"], "image_prompt": canal["arte"],
             "hook": "A new song.", "pedido": ped}
        log("sem GEMINI_API_KEY: usando a letra de teste")
    (pasta / "letra.json").write_text(json.dumps(L, indent=1))
    log("letra:", L["title"])

    # 2. tomadas + revisor
    tomadas = [t for t in (tomada(L["pedido"], pasta, i) for i in range(1, TOMADAS + 1)) if t]
    if not tomadas:
        raise SystemExit("nenhuma tomada saiu")
    melhor = max(tomadas, key=lambda r: r["nota"])
    if melhor["nota"] < 0.7 and len(tomadas) < TOMADAS + 1:
        extra = tomada(L["pedido"], pasta, TOMADAS + 1)
        if extra:
            tomadas.append(extra)
            melhor = max(tomadas, key=lambda r: r["nota"])
    if melhor["nota"] < 0.55:
        raise SystemExit(f"revisor reprovou todas as tomadas (melhor nota {melhor['nota']:.2f}); nada foi enviado")
    mp3 = Path(melhor["mp3"])

    # 3. capa
    capa = pasta / "capa.jpg"
    t = time.time()
    try:
        sh([sys.executable, str(AQUI / "capa.py"), (canal['arte'] if canal.get("capa_sem_prompt_da_letra") else f"{L['image_prompt']}, {canal['arte']}"), str(capa), str(seed)],
           timeout=1200)
    except Exception as e:   # a capa nunca segura a música: cai para um fundo simples
        log("capa por IA falhou, usando fundo simples:", type(e).__name__)
        from PIL import Image
        import random as _r
        r = _r.Random(seed)
        a, b = [tuple(r.randint(10, 90) for _ in range(3)) for _ in range(2)]
        im = Image.new("RGB", (1344, 768))
        im.putdata([tuple(int(a[k] + (b[k] - a[k]) * (y / 768)) for k in range(3)) for y in range(768) for _ in range(1344)])
        im.save(capa, quality=90)
    log(f"capa: {round(time.time() - t)} s")
    fonte = RAIZ / "fontes" / canal["fonte"]
    thumb = pasta / "thumb.jpg"
    capa_com_titulo(capa, L["title"], canal["nome"], fonte, thumb)

    # 4. vídeo + Shorts
    t = time.time()
    (pasta / "pedido.json").write_text(json.dumps(L["pedido"]))
    sh([sys.executable, str(AQUI / "video.py"), str(mp3), str(pasta / "pedido.json"), str(capa), str(pasta / "video"),
        L["title"], canal["nome"], str(fonte)])
    log(f"vídeos: {round(time.time() - t)} s")

    # 5. envio agendado
    reg = {"data": data, "title": L["title"], "theme": L["theme"], "nota": round(melhor["nota"], 2),
           "lufs": melhor["lufs"], "tomadas": len(tomadas), "videos": {}}
    letra_txt = re.sub(r"\n{3,}", "\n\n", L["lyrics"].strip())
    tags = canal["tags"] + [canal["nome"]]
    if PUBLICAR:
        from yt_channel import Channel
        ch = Channel(slug)
        hora = dt.datetime.fromisoformat(data).replace(hour=canal["hora_utc"], tzinfo=dt.timezone.utc)
        sobre = f"About {canal['nome']}: a fictional band and its own world. {canal['mundo']}\n\n" if canal.get("mundo") else ""
        desc = f"{L['hook']}\n\n{L['title']} - {canal['nome']}\n\nLyrics:\n{letra_txt}\n\n{sobre}{AVISO}"
        try:
            tlongo = canal["titulo_longo"].format(nome=canal["nome"], **{k: v for k, v in L.items() if isinstance(v, str)})
        except Exception:
            tlongo = f"{L['title']} | {canal['nome']} (Lyrics)"
        pl = ch.playlist(f"{canal['nome']}: All Songs", f"Every original song from {canal['nome']}, newest first.")
        if pl:
            desc += f"\n\nAll songs: https://www.youtube.com/playlist?list={pl}"
        v = ch.upload(pasta / "video/musica.mp4", tlongo, desc, tags,
                      publish_at=hora.strftime("%Y-%m-%dT%H:%M:%SZ"), thumbnail=thumb)
        reg["videos"]["longo"] = v["id"]
        if pl:
            log("playlist:", "ok" if ch.playlist_add(pl, v["id"]) else "falhou")
        log("longo enviado:", v["id"], "capa ok" if v.get("thumbnail_ok") else "sem capa própria")
        for i in range(1, int(MODO.get("shorts_por_musica", 3)) + 1):
            f = pasta / f"video/short{i}.mp4"
            if not f.exists():
                continue
            quando = hora + dt.timedelta(hours=3 * i)
            sdesc = f"Full song: https://youtu.be/{v['id']}\n\n{L['title']} - {canal['nome']}\n\n{AVISO}\n#shorts"
            try:
                linha = json.loads((pasta / "video/shorts.json").read_text())[i - 1]["linha"].strip().rstrip(",.;")
            except Exception:
                linha = ""
            resto = f" | {L['title']} #shorts"
            stitulo = (linha[:100 - len(resto)].rstrip() + resto) if linha else f"{L['title']} | {canal['nome']} #shorts"
            s = ch.upload(f, stitulo[:100], sdesc, tags,
                          publish_at=quando.strftime("%Y-%m-%dT%H:%M:%SZ"))
            reg["videos"][f"short{i}"] = s["id"]
            log(f"short {i} enviado:", s["id"])
    else:
        # sem publicar: guarda amostras pequenas para conferência
        am = RAIZ / "amostras" / slug
        am.mkdir(parents=True, exist_ok=True)
        shutil.copy(thumb, am / "thumb.jpg")
        shutil.copy(pasta / "video/short1.mp4", am / "short1.mp4")
        sh(["ffmpeg", "-loglevel", "error", "-y", "-ss", "45", "-i", str(pasta / "video/musica.mp4"), "-frames:v", "1",
            "-vf", "scale=960:-1", str(am / "quadro_longo.jpg")])
        (am / "resumo.json").write_text(json.dumps({**reg, "letra": letra_txt, "tomadas_detalhe": [
            {k: t[k] for k in ("segundos", "palavras_da_letra_ouvidas", "lufs", "nota")} for t in tomadas]}, indent=1))
        log("PUBLICAR desligado: amostras salvas, estado não alterado")
        return
    # repostagem: guarda os arquivos finais por alguns dias (o workflow sobe para a Release reenvio-<canal>)
    rv = RAIZ / "reenvio_novo"
    rv.mkdir(exist_ok=True)
    for k, vid in reg["videos"].items():
        f = pasta / ("video/musica.mp4" if k == "longo" else f"video/{k}.mp4")
        if f.exists():
            shutil.copy(f, rv / f"{vid}.mp4")
    if reg["videos"].get("longo"):
        shutil.copy(thumb, rv / f"{reg['videos']['longo']}.jpg")
    # acervo: guarda áudio, capa e letra sincronizada para as coletâneas longas (o workflow envia para a Release do canal)
    ac = RAIZ / "acervo_novo"
    ac.mkdir(exist_ok=True)
    shutil.copy(mp3, ac / f"{data}.mp3")
    shutil.copy(capa, ac / f"{data}.jpg")
    (ac / f"{data}.json").write_text(json.dumps({"data": data, "title": L["title"], "video": reg["videos"].get("longo"),
                                                 "duracao_s": melhor["duracao_s"]}, indent=1))
    estado["musicas"].append(reg)
    estado_p.parent.mkdir(exist_ok=True)
    estado_p.write_text(json.dumps(estado, indent=1))
    log(f"{slug}: {data} agendado")


if __name__ == "__main__":
    main()
