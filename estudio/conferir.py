"""Confere os segredos sem mostrar nenhum valor: Gemini responde? cada canal autentica no YouTube certo?"""
import json, os, sys
from pathlib import Path
import requests
sys.path.insert(0, str(Path(__file__).parent))
out = {}
k = os.environ.get("GEMINI_API_KEY", "").strip()
if not k:
    out["GEMINI_API_KEY"] = "ausente"
else:
    r = requests.get("https://generativelanguage.googleapis.com/v1beta/models", params={"key": k, "pageSize": 1}, timeout=30)
    out["GEMINI_API_KEY"] = "ok" if r.status_code == 200 else f"recusada (HTTP {r.status_code})"
canais = list(json.loads((Path(__file__).parent / "canais.json").read_text()))
if not os.environ.get("ENV_FILES", "").strip():
    out["ENV_FILES"] = "ausente"
else:
    from yt_channel import Channel
    out["ENV_FILES"] = {}
    for c in canais:
        try:
            Channel(c).me()
            out["ENV_FILES"][c] = "ok"
        except Exception as e:
            out["ENV_FILES"][c] = "falhou: " + type(e).__name__
print(json.dumps(out, indent=1))
Path("conferencia.json").write_text(json.dumps(out, indent=1))
