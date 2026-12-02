"""Letra nova pelo Gemini (free tier), sem repetir temas/títulos já usados no canal. Nunca usa a API do Claude."""
from __future__ import annotations
import json, os, random, re, time

import requests

MODELS = [m for m in os.environ.get(
    "GEMINI_MODELS", "gemini-3.6-flash,gemini-3.5-flash,gemini-3-flash-preview,gemini-3.8-flash,gemini-3.7-flash,"
    "gemini-flash-latest,gemini-3.5-flash-lite,gemini-3.1-flash-lite,gemini-flash-lite-latest").split(",") if m]

SYSTEM = """You write ORIGINAL song lyrics in English for a fictional music project.
Rules:
{ORIGINAL}
- Family friendly: no profanity, no politics, no explicit content.
- Simple, clear, singable words (a singing voice model must pronounce them): short lines of 5 to 9 words, plain vocabulary, no tongue twisters, no numbers written as digits.
- Structure with these exact tags on their own lines: [Verse 1], [Chorus], [Verse 2], [Chorus], [Bridge], [Chorus]. Verses have 4 lines, the chorus 4 lines (repeat the same chorus text every time), the bridge 2 lines.
- The title must be 2 to 6 words and appear in the chorus.
Answer ONLY with JSON: {"title": str, "theme": str (one short sentence), "lyrics": str, "image_prompt": str (a scene for the cover illustration, no people's faces in close-up, no text), "hook": str (one inviting sentence for the video description)}"""


ORIGINAL = "- Fully original. Never mention, quote, imitate or allude to any real artist, band, song, brand, film or copyrighted character."


def _ask(user: str, temperature: float = 1.0, regra: str = ORIGINAL) -> dict:
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        raise RuntimeError("GEMINI_API_KEY ausente")
    last = ""
    for model in MODELS:
        body = {"system_instruction": {"parts": [{"text": SYSTEM.replace("{ORIGINAL}", regra)}]},
                "contents": [{"role": "user", "parts": [{"text": user}]}],
                "generationConfig": {"temperature": temperature, "maxOutputTokens": 8192,
                                     "responseMimeType": "application/json"}}
        try:
            r = requests.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                              params={"key": key}, json=body, timeout=180)
        except requests.RequestException as e:
            last = f"{model}: {type(e).__name__}"
            continue
        if r.status_code != 200:
            last = f"{model}: HTTP {r.status_code}"
            time.sleep(2)
            continue
        try:
            text = "".join(p.get("text", "") for p in r.json()["candidates"][0]["content"]["parts"])
            return json.loads(re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M))
        except Exception as e:
            last = f"{model}: resposta inválida ({type(e).__name__})"
    raise RuntimeError(f"Gemini indisponível: {last}")


def check(d: dict, used_titles: list[str]) -> list[str]:
    errs = []
    title = str(d.get("title", "")).strip()
    lyr = str(d.get("lyrics", ""))
    if not 2 <= len(title.split()) <= 7:
        errs.append("title must have 2 to 6 words")
    if title.lower() in {t.lower() for t in used_titles}:
        errs.append("title already used, choose another")
    tags = re.findall(r"^\[(.+?)\]\s*$", lyr, flags=re.M)
    if [t.lower() for t in tags].count("chorus") < 2 or not any(t.lower().startswith("verse") for t in tags):
        errs.append("lyrics must use the tags [Verse 1], [Chorus], [Verse 2], [Chorus], [Bridge], [Chorus]")
    lines = [l for l in lyr.splitlines() if l.strip() and not l.strip().startswith("[")]
    if not 18 <= len(lines) <= 30:
        errs.append(f"lyrics must have about 22 sung lines, got {len(lines)}")
    if any(len(l.split()) > 12 for l in lines):
        errs.append("some lines are longer than 12 words")
    if re.search(r"\d", "\n".join(lines)):
        errs.append("no digits in lyrics")
    if not d.get("image_prompt"):
        errs.append("image_prompt missing")
    return errs


def nova_letra(canal: dict, historico: list[dict], seed: int) -> dict:
    """Devolve {'title','theme','lyrics','image_prompt','hook','pedido'} — pedido é o JSON para o acestep.cpp."""
    rnd = random.Random(seed)
    som = canal["som"][seed % len(canal["som"])]
    used = [h.get("title", "") for h in historico]
    themes = [h.get("theme", "") for h in historico][-60:]
    user = (f"Project: {canal['nome']}.\nWorld and subjects: {canal['mundo']}\nMusical style of this song: {som}\n"
            f"Titles already used (do not reuse or closely resemble): {json.dumps(used[-80:])}\n"
            f"Themes already used (pick a clearly different one): {json.dumps(themes)}\nWrite the next song."
            + (" " + canal["extra_prompt"] if canal.get("extra_prompt") else ""))
    fb, d = "", {}
    for _ in range(4):
        d = _ask(user + fb, regra=canal.get("regra_original", ORIGINAL))
        errs = check(d, used)
        if not errs:
            break
        fb = "\nYour previous answer was rejected: " + "; ".join(errs) + ". Fix it."
    else:
        raise RuntimeError("letra reprovada: " + "; ".join(errs))
    n = len([l for l in d["lyrics"].splitlines() if l.strip() and not l.strip().startswith("[")])
    bpm = rnd.randint(*canal["bpm"])
    d["pedido"] = {"lm_model": "acestep-5Hz-lm-1.7B-Q8_0.gguf", "synth_model": "acestep-v15-turbo-Q8_0.gguf",
                   "caption": som, "lyrics": d["lyrics"].strip(), "duration": int(min(190, max(140, n * 5.2 + 30))),
                   "bpm": bpm, "keyscale": rnd.choice(canal["tons"]), "vocal_language": "en", "timesignature": "4",
                   "inference_steps": 8, "guidance_scale": 1.0, "shift": 3.0}
    return d
