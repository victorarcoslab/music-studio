"""Repostagem automática de vídeos que foram ao ar e continuam com 0 views (regra do Victor, 2026-12-03).

Para cada vídeo público com 0 views depois de HORAS_MIN no ar (e com no máximo DIAS_MAX dias):
  1. pega o arquivo original (guardado na Release `reenvio-<canal>` no momento do envio; se não houver, tenta yt-dlp);
  2. pede ao Gemini título, descrição e tags NOVOS;
  3. envia de novo como vídeo NOVO, público na hora (com a mesma capa, se guardada);
  4. deixa o antigo privado e troca links para ele nas descrições de outros vídeos do canal.
Cada vídeo é repostado no máximo MAX_GERACOES vezes (a geração fica no nome do arquivo na Release: <id>.g<N>.mp4).
Arquivo autocontido (só requests): o mesmo código roda nos repositórios music-studio, cashflow-studio,
cashflow-long e unshaken-studio, cada um com um adaptador pequeno que entrega `headers()` do canal.
Nunca usa a API do Claude.
"""
from __future__ import annotations
import datetime as dt, json, os, re, subprocess, sys, tempfile, time
from pathlib import Path

import requests

API = "https://www.googleapis.com/youtube/v3"
UPLOAD = "https://www.googleapis.com/upload/youtube/v3"
HORAS_MIN = float(os.environ.get("REENVIO_HORAS_MIN", "6"))
DIAS_MAX = float(os.environ.get("REENVIO_DIAS_MAX", "7"))
MAX_GERACOES = int(os.environ.get("REENVIO_MAX_GERACOES", "2"))
MAX_POR_RODADA = int(os.environ.get("REENVIO_MAX_POR_RODADA", "6"))
SHORT_POR_TAG = os.environ.get("REENVIO_SHORT_POR", "tag") == "tag"
CACHE_DIAS = int(os.environ.get("REENVIO_CACHE_DIAS", "9"))
MODELS = [m for m in os.environ.get(
    "GEMINI_MODELS", "gemini-3.6-flash,gemini-3.5-flash,gemini-3-flash-preview,gemini-flash-latest,"
    "gemini-3.5-flash-lite,gemini-flash-lite-latest").split(",") if m]


def log(*a):
    print(time.strftime("[%H:%M:%S]"), *a, flush=True)


def _iso(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


# --------------------------------------------------------------------------------------------- Release (arquivos)
def _gh(*args, check=True, **kw):
    return subprocess.run(["gh", *args], check=check, capture_output=True, text=True, **kw)


def release_assets(tag: str) -> dict[str, dict]:
    """{nome: {id, created_at}} da Release `tag` (vazio se não existir)."""
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    r = _gh("api", f"repos/{repo}/releases/tags/{tag}", check=False)
    if r.returncode != 0:
        return {}
    rel = json.loads(r.stdout)
    out, page = {}, 1
    while True:
        a = json.loads(_gh("api", f"repos/{repo}/releases/{rel['id']}/assets?per_page=100&page={page}").stdout)
        for x in a:
            out[x["name"]] = {"id": x["id"], "created_at": x["created_at"]}
        if len(a) < 100:
            return out
        page += 1


def guardar(tag: str, arquivos: list[Path]) -> None:
    """Sobe arquivos para a Release `tag` (cria se faltar) e apaga os mais velhos que CACHE_DIAS."""
    if not arquivos:
        return
    if _gh("release", "view", tag, check=False).returncode != 0:
        _gh("release", "create", tag, "--title", tag, "--latest=false",
            "--notes", "Final videos kept for a few days so a video stuck at 0 views can be re-posted.", check=False)
    _gh("release", "upload", tag, *map(str, arquivos), "--clobber")
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    limite = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=CACHE_DIAS)
    for nome, a in release_assets(tag).items():
        if _iso(a["created_at"]) < limite:
            _gh("api", "-X", "DELETE", f"repos/{repo}/releases/assets/{a['id']}", check=False)


def _geracao(nome: str) -> int:
    m = re.search(r"\.g(\d+)\.mp4$", nome)
    return int(m.group(1)) if m else 0


# --------------------------------------------------------------------------------------------- YouTube
class YT:
    def __init__(self, headers):
        self.headers = headers   # função que devolve {"Authorization": "Bearer ..."} do canal

    def get(self, path, **params):
        r = requests.get(f"{API}/{path}", headers=self.headers(), params=params, timeout=60)
        r.raise_for_status()
        return r.json()

    def videos_do_canal(self) -> list[dict]:
        ch = self.get("channels", part="contentDetails", mine="true")["items"][0]
        up = ch["contentDetails"]["relatedPlaylists"]["uploads"]
        ids, tok = [], None
        while True:
            r = self.get("playlistItems", part="contentDetails", playlistId=up, maxResults=50,
                         **({"pageToken": tok} if tok else {}))
            ids += [i["contentDetails"]["videoId"] for i in r.get("items", [])]
            tok = r.get("nextPageToken")
            if not tok or len(ids) >= 300:
                break
        out = []
        for i in range(0, len(ids), 50):
            out += self.get("videos", part="snippet,status,statistics,contentDetails", id=",".join(ids[i:i + 50]))["items"]
        return out

    def privar(self, v: dict) -> None:
        st = {k: x for k, x in v["status"].items() if k in ("embeddable", "license", "publicStatsViewable",
                                                             "selfDeclaredMadeForKids", "containsSyntheticMedia")}
        st["privacyStatus"] = "private"
        r = requests.put(f"{API}/videos", params={"part": "status"}, headers=self.headers(),
                         json={"id": v["id"], "status": st}, timeout=60)
        r.raise_for_status()

    def trocar_link(self, v: dict, velho: str, novo: str) -> bool:
        sn = v["snippet"]
        if velho not in sn.get("description", ""):
            return False
        body = {"id": v["id"], "snippet": {k: sn[k] for k in ("title", "categoryId") if k in sn}}
        body["snippet"]["description"] = sn["description"].replace(velho, novo)
        for k in ("tags", "defaultLanguage", "defaultAudioLanguage"):
            if sn.get(k):
                body["snippet"][k] = sn[k]
        r = requests.put(f"{API}/videos", params={"part": "snippet"}, headers=self.headers(), json=body, timeout=60)
        return r.status_code == 200

    def enviar(self, arquivo: Path, v: dict, titulo: str, descricao: str, tags: list[str], capa: Path | None) -> str:
        sn, st = v["snippet"], v["status"]
        status = {"privacyStatus": "public", "selfDeclaredMadeForKids": False, "embeddable": True,
                  "license": st.get("license", "youtube"),
                  "containsSyntheticMedia": bool(st.get("containsSyntheticMedia", True))}
        body = {"snippet": {"title": titulo[:100], "description": descricao[:5000], "tags": tags,
                            "categoryId": sn.get("categoryId", "22"),
                            "defaultLanguage": sn.get("defaultLanguage", "en"),
                            "defaultAudioLanguage": sn.get("defaultAudioLanguage", "en")}, "status": status}
        size = arquivo.stat().st_size
        r = requests.post(f"{UPLOAD}/videos", params={"uploadType": "resumable", "part": "snippet,status"},
                          headers={**self.headers(), "Content-Type": "application/json; charset=UTF-8",
                                   "X-Upload-Content-Type": "video/mp4", "X-Upload-Content-Length": str(size)},
                          json=body, timeout=60)
        if r.status_code != 200:
            raise RuntimeError(f"início do upload {r.status_code}: {r.text[:300]}")
        with arquivo.open("rb") as f:
            r = requests.put(r.headers["Location"], headers={"Content-Type": "video/mp4", "Content-Length": str(size)},
                             data=f, timeout=3600)
        if r.status_code not in (200, 201):
            raise RuntimeError(f"upload {r.status_code}: {r.text[:300]}")
        novo = r.json()["id"]
        if capa and capa.exists():
            t = requests.post(f"{UPLOAD}/thumbnails/set", params={"videoId": novo},
                              headers={**self.headers(), "Content-Type": "image/jpeg"}, data=capa.read_bytes(), timeout=120)
            if t.status_code != 200:
                log("capa própria não aplicada:", t.status_code)
        return novo


# --------------------------------------------------------------------------------------------- Gemini
PROMPT = """A YouTube video was published and got ZERO views. We are re-uploading the same video file as a new upload,
so it needs completely NEW metadata (different wording, a different angle, not a light edit).
Channel: {canal}. Channel context: {contexto}
Format: {formato}.
Old title: {titulo}
Old description:
{descricao}
Old tags: {tags}

Write new metadata in English. Rules: the title must be clearly different from the old one, curiosity-driven but honest
(no clickbait lies, no ALL CAPS, at most one emoji), max {max_titulo} characters{regra_short}.
The new description must open with 1-2 new sentences, then KEEP every line of the old description that is needed
(lyrics, disclosures such as "made with the help of AI", credits, links) unchanged.
Tags: 8-15 relevant search phrases, different mix from the old ones.
Answer ONLY with JSON: {{"title": str, "description": str, "tags": [str]}}"""


def novos_metadados(v: dict, canal: str, contexto: str, short: bool) -> dict:
    sn = v["snippet"]
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    pedido = PROMPT.format(canal=canal, contexto=contexto or "-", formato="YouTube Short (vertical, under 60 s)" if short
                           else "regular YouTube video", titulo=sn["title"], descricao=sn.get("description", "")[:3500],
                           tags=", ".join(sn.get("tags", [])), max_titulo=90 if short else 95,
                           regra_short="; keep '#shorts' at the end" if short else "")
    ult = ""
    for model in MODELS if key else []:
        for _ in range(2):
            try:
                r = requests.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                                  params={"key": key}, timeout=120, json={
                                      "contents": [{"role": "user", "parts": [{"text": pedido}]}],
                                      "generationConfig": {"temperature": 1.0, "responseMimeType": "application/json"}})
                if r.status_code != 200:
                    ult = f"{model}: HTTP {r.status_code}"
                    time.sleep(3)
                    continue
                txt = "".join(p.get("text", "") for p in r.json()["candidates"][0]["content"]["parts"])
                d = json.loads(re.sub(r"^```(?:json)?|```$", "", txt.strip(), flags=re.M))
                t = str(d["title"]).strip()
                if not t or t.lower() == sn["title"].lower():
                    continue
                if short and "#shorts" not in t.lower():
                    t = t[:90].rstrip() + " #shorts"
                tags = [str(x).strip()[:60] for x in d.get("tags", []) if str(x).strip()][:15]
                desc = str(d.get("description") or "").strip() or sn.get("description", "")
                return {"title": t[:100], "description": desc, "tags": tags or sn.get("tags", [])}
            except Exception as e:
                ult = f"{model}: {type(e).__name__}"
    raise RuntimeError(f"Gemini indisponível para metadados novos ({ult})")


# --------------------------------------------------------------------------------------------- rotina
def _baixar(tag: str, nomes: list[str], pasta: Path) -> None:
    for n in nomes:
        _gh("release", "download", tag, "-p", n, "-D", str(pasta), "--clobber", check=False)


def _ytdlp(vid: str, pasta: Path) -> Path | None:
    dest = pasta / f"{vid}.mp4"
    r = subprocess.run([sys.executable, "-m", "yt_dlp", "-q", "--no-warnings", "-f",
                        "bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/bv*+ba/b", "--merge-output-format", "mp4",
                        "-o", str(dest), f"https://www.youtube.com/watch?v={vid}"], capture_output=True, text=True)
    if r.returncode != 0 or not dest.exists():
        log(f"{vid}: yt-dlp falhou: {(r.stderr or '').strip()[-200:]}")
        return None
    return dest


def rodar(headers, tag: str, canal: str, contexto: str = "", ids: list[str] | None = None,
          ao_repostar=None) -> list[dict]:
    """Roda a repostagem de um canal. `ao_repostar(registro)` é chamado depois de cada repostagem (para o estado do repo)."""
    yt = YT(headers)
    agora = dt.datetime.now(dt.timezone.utc)
    vids = yt.videos_do_canal()
    assets = release_assets(tag)
    ger = {n.split(".")[0]: _geracao(n) for n in assets if n.endswith(".mp4")}
    cand = []
    for v in vids:
        if ids is not None:
            if v["id"] in ids:
                cand.append(v)
            continue
        if v["status"].get("privacyStatus") != "public" or v["status"].get("uploadStatus") != "processed":
            continue
        if int(v.get("statistics", {}).get("viewCount", 0)) > 0:
            continue
        horas = (agora - _iso(v["snippet"]["publishedAt"])).total_seconds() / 3600
        if horas < HORAS_MIN or horas > DIAS_MAX * 24:
            continue
        if ger.get(v["id"], 0) >= MAX_GERACOES:
            log(f"{v['id']}: já repostado {MAX_GERACOES}x, fica como está")
            continue
        cand.append(v)
    log(f"{canal}: {len(cand)} vídeo(s) para repostar")
    feitos = []
    for v in cand[:MAX_POR_RODADA]:
        vid = v["id"]
        txt = (v["snippet"]["title"] + " " + v["snippet"].get("description", "")).lower()
        short = "#shorts" in txt if SHORT_POR_TAG else bool(re.fullmatch(r"PT(\d+S|[12]M(\d+S)?)", v["contentDetails"].get("duration", "")))
        with tempfile.TemporaryDirectory() as tmp:
            pasta = Path(tmp)
            mp4 = [n for n in assets if n.startswith(vid + ".") and n.endswith(".mp4")]
            capa = [n for n in assets if n.startswith(vid + ".") and n.endswith(".jpg")]
            _baixar(tag, mp4 + capa, pasta)
            arq = next(iter(pasta.glob(f"{vid}*.mp4")), None) or _ytdlp(vid, pasta)
            if not arq:
                log(f"{vid}: sem o arquivo original, não dá para repostar")
                feitos.append({"orig": vid, "erro": "sem arquivo"})
                continue
            try:
                meta = novos_metadados(v, canal, contexto, short)
                novo = yt.enviar(arq, v, meta["title"], meta["description"], meta["tags"],
                                 next(iter(pasta.glob(f"{vid}*.jpg")), None))
            except Exception as e:
                log(f"{vid}: repostagem falhou: {e}")
                feitos.append({"orig": vid, "erro": str(e)[:200]})
                continue
            yt.privar(v)
            g = ger.get(vid, 0) + 1
            novo_mp4 = pasta / f"{novo}.g{g}.mp4"
            arq.rename(novo_mp4)
            guardar_lista = [novo_mp4]
            for c in pasta.glob(f"{vid}*.jpg"):
                c2 = pasta / f"{novo}.jpg"
                c.rename(c2)
                guardar_lista.append(c2)
            try:
                guardar(tag, guardar_lista)
            except Exception as e:
                log("não guardou o arquivo do novo vídeo:", e)
            trocados = 0
            for o in vids:
                if o["id"] not in (vid, novo) and yt.trocar_link(o, vid, novo):
                    trocados += 1
            reg = {"orig": vid, "novo": novo, "geracao": g, "titulo_antigo": v["snippet"]["title"],
                   "titulo": meta["title"], "short": short, "links_trocados": trocados,
                   "em": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
            log(f"{vid} -> {novo} ({meta['title']}); antigo privado; {trocados} link(s) trocados")
            feitos.append(reg)
            if ao_repostar:
                ao_repostar(reg)
    return feitos
