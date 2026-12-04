"""Canais de música: autorização OAuth por canal, configuração do canal e upload pelo YouTube Data API.

Cada canal tem a própria pasta (ex.: the-salted-raven/) com:
  channel.json  -> ajustes do canal (id esperado, descrição, país, categoria, palavras-chave, banner)
  .env          -> YOUTUBE_CLIENT_ID / YOUTUBE_CLIENT_SECRET / YOUTUBE_REFRESH_TOKEN (nunca compartilhar)

Uso (sempre com a pasta do canal):
  python yt_channel.py the-salted-raven auth-url
  python yt_channel.py the-salted-raven auth-code "<endereço http://localhost/?code=...>"
  python yt_channel.py the-salted-raven status
  python yt_channel.py the-salted-raven configure          # descrição, país, palavras-chave, público, banner
  python yt_channel.py novo adopt "<endereço http://localhost/?code=...>"   # canal novo: cria a pasta sozinho
  python yt_channel.py the-salted-raven upload video.mp4 --title "..." --description "..." --tags a,b \
         [--publish-at 2026-12-08T15:00:00Z] [--thumbnail capa.jpg] [--privacy private]

Trava: toda chamada confere se o token aponta para o channel_id do channel.json. Se apontar para outro canal, nada é gravado nem enviado. Só usa requests.
"""
from __future__ import annotations
import argparse, json, mimetypes, os, sys, time
from pathlib import Path
from urllib.parse import urlencode, urlparse, parse_qs

import requests

ROOT = Path(os.environ.get("CANAIS_DIR", Path(__file__).resolve().parent.parent / "canais"))
TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/youtube/v3"
UPLOAD = "https://www.googleapis.com/upload/youtube/v3"
REDIRECT = "http://localhost"
SCOPES = ["https://www.googleapis.com/auth/youtube.upload",
          "https://www.googleapis.com/auth/youtube",
          "https://www.googleapis.com/auth/yt-analytics.readonly"]
FORBIDDEN = {x for x in os.environ.get("YT_FORBIDDEN_IDS", "").split(",") if x}   # canais que este código nunca pode tocar


class YTError(RuntimeError):
    pass


def read_env(p: Path) -> dict:
    d = {}
    if p.exists():
        for line in p.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                d[k.strip()] = v.strip()
    return d


def write_env(p: Path, upd: dict) -> None:
    d = read_env(p)
    d.update(upd)
    p.write_text("".join(f"{k}={v}\n" for k, v in d.items()))


class Channel:
    def __init__(self, folder: str):
        self.dir = (ROOT / folder) if not Path(folder).is_absolute() else Path(folder)
        self.cfg = json.loads((self.dir / "channel.json").read_text())
        self.envp = self.dir / ".env"
        self.env = read_env(self.envp)
        self._tok: dict = {}
        self._checked = False

    # --- OAuth ---------------------------------------------------------------------------------------------
    def auth_url(self) -> str:
        return "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode({
            "client_id": self.env["YOUTUBE_CLIENT_ID"], "redirect_uri": REDIRECT, "response_type": "code",
            "scope": " ".join(SCOPES), "access_type": "offline", "prompt": "consent"})

    def auth_code(self, arg: str) -> dict:
        code = parse_qs(urlparse(arg).query).get("code", [arg])[0] if "code=" in arg else arg
        r = requests.post(TOKEN_URL, data={"code": code, "client_id": self.env["YOUTUBE_CLIENT_ID"],
                                           "client_secret": self.env["YOUTUBE_CLIENT_SECRET"],
                                           "redirect_uri": REDIRECT, "grant_type": "authorization_code"}, timeout=30)
        if r.status_code != 200:
            raise YTError(f"troca do código falhou: {r.status_code} {r.text[:300]}")
        tok = r.json()
        if "refresh_token" not in tok:
            raise YTError("o Google não devolveu refresh_token; gerar o link de novo")
        self._tok = {"v": tok["access_token"], "exp": time.time() + tok.get("expires_in", 3600)}
        ch = self.me(check=False)
        self._guard(ch)                      # só grava o token se for o canal certo
        write_env(self.envp, {"YOUTUBE_REFRESH_TOKEN": tok["refresh_token"]})
        self.env = read_env(self.envp)
        return ch

    def token(self) -> str:
        if self._tok.get("exp", 0) > time.time() + 60:
            return self._tok["v"]
        if not self.env.get("YOUTUBE_REFRESH_TOKEN"):
            raise YTError("canal ainda não autorizado: rodar auth-url e auth-code")
        r = requests.post(TOKEN_URL, data={"client_id": self.env["YOUTUBE_CLIENT_ID"],
                                           "client_secret": self.env["YOUTUBE_CLIENT_SECRET"],
                                           "refresh_token": self.env["YOUTUBE_REFRESH_TOKEN"],
                                           "grant_type": "refresh_token"}, timeout=30)
        if r.status_code != 200:
            raise YTError(f"autorização recusada ({r.status_code}): {r.text[:300]}; refazer auth-url/auth-code")
        j = r.json()
        self._tok = {"v": j["access_token"], "exp": time.time() + j.get("expires_in", 3600)}
        return self._tok["v"]

    def h(self) -> dict:
        return {"Authorization": f"Bearer {self.token()}"}

    def _guard(self, ch: dict) -> None:
        want = self.cfg["channel_id"]
        if ch.get("id") in FORBIDDEN or ch.get("id") != want:
            raise YTError(f"TRAVA: o token aponta para '{ch.get('snippet', {}).get('title')}' ({ch.get('id')}), "
                          f"mas esta pasta é do canal {want}. Nada foi gravado nem enviado. "
                          "Refazer a autorização escolhendo o canal certo.")

    def me(self, check: bool = True) -> dict:
        r = requests.get(f"{API}/channels", headers=self.h(), timeout=30,
                         params={"part": "snippet,status,brandingSettings,statistics,contentDetails", "mine": "true"})
        if r.status_code != 200:
            raise YTError(f"channels.list {r.status_code}: {r.text[:300]}")
        items = r.json().get("items") or []
        if not items:
            raise YTError("a conta autorizada não tem canal")
        if check:
            self._guard(items[0])
            self._checked = True
        return items[0]

    def guard(self) -> None:
        if not self._checked:
            self.me()

    # --- playlists (seguram o ouvinte por mais vídeos: horas para o YPP) ----------------------------------------
    def playlist(self, nome: str, descricao: str = "") -> str | None:
        """Id da playlist pública com esse nome (cria se não existir). Falha de permissão: None, sem erro."""
        self.guard()
        try:
            r = requests.get(f"{API}/playlists", headers=self.h(), timeout=30,
                             params={"part": "snippet", "mine": "true", "maxResults": 50})
            if r.status_code != 200:
                return None
            for it in r.json().get("items", []):
                if it["snippet"]["title"] == nome:
                    return it["id"]
            r = requests.post(f"{API}/playlists", params={"part": "snippet,status"}, headers=self.h(), timeout=30,
                              json={"snippet": {"title": nome, "description": descricao},
                                    "status": {"privacyStatus": "public"}})
            return r.json()["id"] if r.status_code == 200 else None
        except requests.RequestException:
            return None

    def playlist_add(self, pl: str, video_id: str, topo: bool = True) -> bool:
        snip = {"playlistId": pl, "resourceId": {"kind": "youtube#video", "videoId": video_id}}
        for extra in (({"position": 0},) if topo else ()) + ({},):
            r = requests.post(f"{API}/playlistItems", params={"part": "snippet"}, headers=self.h(), timeout=30,
                              json={"snippet": {**snip, **extra}})
            if r.status_code == 200:
                return True
        return False

    # --- configuração do canal -----------------------------------------------------------------------------
    def configure(self) -> dict:
        ch = self.me()
        c = self.cfg
        bs = ch.get("brandingSettings", {})
        chan = dict(bs.get("channel", {}))
        chan.update({"description": c["description"], "country": c["country"],
                     "defaultLanguage": c.get("default_language", "en"), "keywords": c.get("keywords", "")})
        chan.pop("title", None)   # nome e identificador só mudam no Studio
        body = {"id": ch["id"], "brandingSettings": {"channel": chan}}
        banner = c.get("banner")
        if banner and (self.dir / banner).exists() and not c.get("banner_done"):
            p = self.dir / banner
            r = requests.post(f"{UPLOAD}/channelBanners/insert", headers={**self.h(), "Content-Type":
                              mimetypes.guess_type(p.name)[0] or "image/jpeg"}, data=p.read_bytes(), timeout=120)
            if r.status_code != 200:
                raise YTError(f"banner {r.status_code}: {r.text[:300]}")
            body["brandingSettings"]["image"] = {"bannerExternalUrl": r.json()["url"]}
        r = requests.put(f"{API}/channels", headers=self.h(), params={"part": "brandingSettings"}, json=body, timeout=30)
        if r.status_code != 200:
            raise YTError(f"channels.update brandingSettings {r.status_code}: {r.text[:400]}")
        if "image" in body["brandingSettings"]:
            c["banner_done"] = True
            (self.dir / "channel.json").write_text(json.dumps(c, indent=2, ensure_ascii=False) + "\n")
        r = requests.put(f"{API}/channels", headers=self.h(), params={"part": "status"}, timeout=30,
                         json={"id": ch["id"], "status": {"selfDeclaredMadeForKids": bool(c.get("made_for_kids", False))}})
        if r.status_code != 200:
            raise YTError(f"channels.update status {r.status_code}: {r.text[:400]}")
        return self.me()

    # --- upload --------------------------------------------------------------------------------------------
    def upload(self, video: Path, title: str, description: str, tags: list[str], publish_at: str | None = None,
               privacy: str = "private", thumbnail: Path | None = None) -> dict:
        """Sobe o vídeo. Com publish_at (UTC, ISO) fica privado e vai ao ar sozinho nessa hora."""
        self.guard()
        c = self.cfg
        status = {"privacyStatus": "private" if publish_at else privacy, "selfDeclaredMadeForKids": False,
                  "embeddable": True, "license": "youtube",
                  "containsSyntheticMedia": bool(c.get("contains_synthetic_media", True))}
        if publish_at:
            status["publishAt"] = publish_at
        body = {"snippet": {"title": title[:100], "description": description[:5000], "tags": tags,
                            "categoryId": str(c.get("category_id", "10")),
                            "defaultLanguage": "en", "defaultAudioLanguage": "en"}, "status": status}
        size = video.stat().st_size
        r = requests.post(f"{UPLOAD}/videos", params={"uploadType": "resumable", "part": "snippet,status"},
                          headers={**self.h(), "Content-Type": "application/json; charset=UTF-8",
                                   "X-Upload-Content-Type": "video/mp4", "X-Upload-Content-Length": str(size)},
                          json=body, timeout=60)
        if r.status_code != 200:
            raise YTError(f"início do upload {r.status_code}: {r.text[:400]}")
        with video.open("rb") as f:
            r = requests.put(r.headers["Location"], headers={"Content-Type": "video/mp4",
                                                              "Content-Length": str(size)}, data=f, timeout=3600)
        if r.status_code not in (200, 201):
            raise YTError(f"upload {r.status_code}: {r.text[:400]}")
        vid = r.json()
        if thumbnail:   # capa própria exige canal com telefone verificado; Shorts não usam
            t = requests.post(f"{UPLOAD}/thumbnails/set", params={"videoId": vid["id"]},
                              headers={**self.h(), "Content-Type": mimetypes.guess_type(thumbnail.name)[0] or "image/jpeg"},
                              data=thumbnail.read_bytes(), timeout=120)
            vid["thumbnail_ok"] = t.status_code == 200
            if t.status_code != 200:
                vid["thumbnail_error"] = t.text[:300]
        return vid


def adopt(arg: str) -> str:
    """Canal novo: troca o código, descobre qual canal é e cria a pasta dele (id + token)."""
    import re
    base = read_env(ROOT / "the-salted-raven" / ".env")
    creds = {k: base[k] for k in ("YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET")}
    code = parse_qs(urlparse(arg).query).get("code", [arg])[0] if "code=" in arg else arg
    r = requests.post(TOKEN_URL, data={"code": code, "client_id": creds["YOUTUBE_CLIENT_ID"],
                                       "client_secret": creds["YOUTUBE_CLIENT_SECRET"],
                                       "redirect_uri": REDIRECT, "grant_type": "authorization_code"}, timeout=30)
    if r.status_code != 200:
        raise YTError(f"troca do código falhou: {r.status_code} {r.text[:300]}")
    tok = r.json()
    if "refresh_token" not in tok:
        raise YTError("o Google não devolveu refresh_token; gerar o link de novo")
    r = requests.get(f"{API}/channels", headers={"Authorization": f"Bearer {tok['access_token']}"}, timeout=30,
                     params={"part": "snippet", "mine": "true"})
    items = r.json().get("items") or []
    if not items:
        raise YTError(f"a conta autorizada não tem canal ({r.status_code})")
    ch = items[0]
    if ch["id"] in FORBIDDEN:
        raise YTError("TRAVA: essa autorização é de um canal proibido. Nada foi gravado.")
    for cj in ROOT.glob("*/channel.json"):
        if json.loads(cj.read_text()).get("channel_id") == ch["id"]:
            folder = cj.parent
            break
    else:
        title = ch["snippet"]["title"]
        slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or ch["id"]
        pre = {}
        pf = ROOT / "presets.json"      # nomes e artes definitivos por estilo (nome provisório -> canal)
        for k, v in (json.loads(pf.read_text()) if pf.exists() else {}).items():
            if any(m in title.lower() for m in v["match"]) or title.lower() == v["name"].lower():
                slug, pre = k, v
                break
        folder = ROOT / slug
        folder.mkdir(exist_ok=True)
        if pre:
            import shutil
            for src, dst in ((f"{pre['art']}_banner.jpg", "banner.jpg"), (f"{pre['art']}_perfil.png", "perfil.png")):
                if (ROOT.parent / src).exists():
                    shutil.copy(ROOT.parent / src, folder / dst)
        (folder / "channel.json").write_text(json.dumps({
            "name": pre.get("name", title), "handle": pre.get("handle", ch["snippet"].get("customUrl", "")),
            "channel_id": ch["id"], "description": pre.get("description", ch["snippet"].get("description", "")),
            "country": "BR", "default_language": "en", "keywords": pre.get("keywords", ""), "category_id": "10",
            "made_for_kids": False, "contains_synthetic_media": True, "banner": "banner.jpg"},
            indent=2, ensure_ascii=False) + "\n")
    write_env(folder / ".env", {**creds, "YOUTUBE_REFRESH_TOKEN": tok["refresh_token"]})
    (folder / ".env").chmod(0o600)
    return f"ok: canal '{ch['snippet']['title']}' ({ch['id']}) autorizado. Pasta: {folder.name}"


def main() -> None:
    if len(sys.argv) >= 4 and sys.argv[2] == "adopt":
        try:
            print(adopt(sys.argv[3]))
        except YTError as e:
            sys.exit(str(e))
        return
    ap = argparse.ArgumentParser()
    ap.add_argument("channel")
    ap.add_argument("cmd", choices=["auth-url", "auth-code", "status", "configure", "upload"])
    ap.add_argument("arg", nargs="?")
    ap.add_argument("--title"); ap.add_argument("--description", default=""); ap.add_argument("--tags", default="")
    ap.add_argument("--publish-at"); ap.add_argument("--thumbnail"); ap.add_argument("--privacy", default="private")
    a = ap.parse_args()
    ch = Channel(a.channel)
    try:
        if a.cmd == "auth-url":
            print(ch.auth_url())
        elif a.cmd == "auth-code":
            c = ch.auth_code(a.arg or sys.exit("faltou o endereço"))
            print(f"ok: canal '{c['snippet']['title']}' ({c['id']}) autorizado. Token salvo em {ch.envp}")
        elif a.cmd in ("status", "configure"):
            c = ch.configure() if a.cmd == "configure" else ch.me()
            b = c.get("brandingSettings", {})
            print(json.dumps({"id": c["id"], "title": c["snippet"]["title"], "handle": c["snippet"].get("customUrl"),
                              "description": c["snippet"].get("description"), "country": c["snippet"].get("country"),
                              "keywords": b.get("channel", {}).get("keywords"),
                              "banner": bool(b.get("image", {}).get("bannerExternalUrl")),
                              "status": c.get("status"), "stats": c.get("statistics")}, indent=2, ensure_ascii=False))
        elif a.cmd == "upload":
            v = ch.upload(Path(a.arg or sys.exit("faltou o vídeo")), a.title or sys.exit("faltou --title"),
                          a.description, [t for t in a.tags.split(",") if t], a.publish_at, a.privacy,
                          Path(a.thumbnail) if a.thumbnail else None)
            print(json.dumps({"id": v["id"], "url": f"https://youtu.be/{v['id']}", "status": v.get("status"),
                              "thumbnail_ok": v.get("thumbnail_ok")}, ensure_ascii=False))
    except YTError as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main()
