"""Adaptador da repostagem (estudio/reenvio.py) para os canais de música.

uso: python estudio/reenvio_musica.py [canal,canal|todos] [--ids id1,id2]
Liga/desliga: "reenvio" em estudio/modo.json (padrão ligado). Registro em estado/<canal>.json -> "reenvios".
"""
from __future__ import annotations
import json, sys
from pathlib import Path

AQUI = Path(__file__).resolve().parent
RAIZ = AQUI.parent
sys.path.insert(0, str(AQUI))
import reenvio  # noqa: E402
from yt_channel import Channel  # noqa: E402


def main():
    modo = json.loads((AQUI / "modo.json").read_text())
    if not modo.get("publicar") or modo.get("reenvio") is False:
        print("repostagem desligada em estudio/modo.json")
        return
    canais = json.loads((AQUI / "canais.json").read_text())
    alvo = sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("--") else "todos"
    ids = sys.argv[sys.argv.index("--ids") + 1].split(",") if "--ids" in sys.argv else None
    lista = [c for c in canais if alvo == "todos" or c in alvo.split(",")]
    total = []
    for slug in lista:
        if canais[slug].get("ativo") is False:
            continue
        estado_p = RAIZ / "estado" / f"{slug}.json"

        def anotar(reg, slug=slug, estado_p=estado_p):
            est = json.loads(estado_p.read_text()) if estado_p.exists() else {"musicas": []}
            est.setdefault("reenvios", []).append(reg)
            for m in est.get("musicas", []):   # o vídeo novo passa a ser o oficial daquele dia
                for k, v in list(m.get("videos", {}).items()):
                    if v == reg["orig"]:
                        m["videos"][k] = reg["novo"]
            estado_p.write_text(json.dumps(est, indent=1))

        try:
            ch = Channel(slug)
            ch.guard()
            total += reenvio.rodar(ch.h, f"reenvio-{slug}", canais[slug]["nome"], canais[slug].get("mundo", ""),
                                   ids=ids, ao_repostar=anotar)
        except Exception as e:
            print(f"{slug}: repostagem falhou: {type(e).__name__}: {str(e)[:300]}", flush=True)
    print(json.dumps(total, indent=1))


if __name__ == "__main__":
    main()
