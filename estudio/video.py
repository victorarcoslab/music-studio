"""Monta o vídeo horizontal (letra sincronizada + barras de áudio) e 3 Shorts verticais de uma música.

uso: python estudio/video.py musica.mp3 pedido.json fundo.jpg saida_dir "Título" "Nome do canal" [fonte.ttf]
"""
import json, re, subprocess, sys
from pathlib import Path

import numpy as np


def run(cmd):
    subprocess.run(cmd, check=True)


def duration(path):
    out = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)])
    return float(out.decode())


def norm(w):
    return re.sub(r"[^a-z']", "", w.lower())


def transcribe_words(mp3):
    from faster_whisper import WhisperModel
    pcm = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(mp3), "-f", "s16le", "-ac", "1", "-ar", "16000", "-"],
                         capture_output=True).stdout
    audio = np.frombuffer(pcm, np.int16).astype(np.float32) / 32768.0
    segs, _ = WhisperModel("small.en", device="cpu", compute_type="int8").transcribe(audio, word_timestamps=True)
    return [(norm(w.word), w.start, w.end) for s in segs for w in s.words if norm(w.word)]


def align(lyrics, words, total):
    """Devolve [(inicio, fim, linha, secao)] procurando cada linha da letra, em ordem, nas palavras ouvidas."""
    lines, sec = [], ""
    for raw in lyrics.splitlines():
        raw = raw.strip()
        if not raw:
            continue
        m = re.match(r"\[(.+?)\]", raw)
        if m:
            sec = m.group(1).lower()
            continue
        lines.append((raw, sec))
    starts, p = [], 0
    for text, _ in lines:
        lw = [norm(w) for w in text.split() if norm(w)]
        best, best_score = None, 0.0
        for i in range(p, min(len(words), p + 60)):
            win = [w[0] for w in words[i:i + len(lw)]]
            score = sum(1 for a, b in zip(lw, win) if a == b) / max(1, len(lw))
            if score > best_score:
                best, best_score = i, score
            if score >= 0.99:
                break
        if best is not None and best_score >= 0.5:
            starts.append(words[best][1])
            p = best + max(1, len(lw) - 1)
        else:
            starts.append(None)
    # linhas não encontradas: interpola entre vizinhas conhecidas
    known = [(i, t) for i, t in enumerate(starts) if t is not None]
    if not known:
        starts = [total * (i + 0.5) / (len(lines) + 1) for i in range(len(lines))]
    else:
        for i, t in enumerate(starts):
            if t is None:
                prev = max([k for k in known if k[0] < i], default=None)
                nxt = min([k for k in known if k[0] > i], default=None)
                if prev and nxt:
                    starts[i] = prev[1] + (nxt[1] - prev[1]) * (i - prev[0]) / (nxt[0] - prev[0])
                elif prev:
                    starts[i] = min(total - 1, prev[1] + 3.5 * (i - prev[0]))
                else:
                    starts[i] = max(0.0, nxt[1] - 3.5 * (nxt[0] - i))
    out = []
    for i, (text, sec) in enumerate(lines):
        end = starts[i + 1] if i + 1 < len(lines) else min(total, starts[i] + 6)
        end = max(starts[i] + 0.8, min(end, starts[i] + 7))
        out.append((max(0.0, starts[i] - 0.15), end, text, sec))
    return out


def ts(t):
    t = max(0.0, t)
    return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:05.2f}"


def write_ass(path, cues, w, h, font, size, margin_v, offset=0.0, clip=None, karaoke=False):
    """karaoke=True (Shorts): a linha entra grande, com um salto, e as palavras acendem em amarelo no tempo da música.
    Medição de 15/12: nos Shorts de música 80 a 90% deslizam entre 3 s e 8 s; letra parada sobre a capa não segura."""
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {w}
PlayResY: {h}
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV
Style: L,{font},{size},{'&H0000E6FF' if karaoke else '&H00FFFFFF'},&H00FFFFFF,&H00101010,&H80000000,{-1 if karaoke else 0},1,{6 if karaoke else 3},2,2,70,70,{margin_v}

[Events]
Format: Layer, Start, End, Style, Text
"""
    ev = []
    for a, b, text, _ in cues:
        a, b = a - offset, b - offset
        if clip is not None and (b <= 0 or a >= clip):
            continue
        if clip is not None:
            a, b = max(0, a), min(clip, b)
        if karaoke:
            ws = text.split()
            pesos = [len(x) + 2 for x in ws]
            canto = max(0.4, (b - a) * 0.85)                       # a linha é cantada em ~85% do tempo dela
            ks = "".join(f"{{\\kf{max(1, round(100 * canto * p / sum(pesos)))}}}{x} " for x, p in zip(ws, pesos)).rstrip()
            ev.append(f"Dialogue: 0,{ts(a)},{ts(b)},L,{{\\fad(60,120)\\fscx118\\fscy118\\t(0,180,\\fscx100\\fscy100)}}{ks}")
            continue
        ev.append(f"Dialogue: 0,{ts(a)},{ts(b)},L,{{\\fad(180,180)}}{text}")
    Path(path).write_text(head + "\n".join(ev) + "\n", encoding="utf-8")


def esc(s):
    return s.replace("\\", "\\\\").replace(":", "\\:").replace("'", "’").replace(",", "\\,").replace("%", "\\%")


def render(mp3, bg, ass, out, w, h, title, channel, fontfile, fontsdir, start=None, length=None):
    vertical = h > w
    bars_h = 260 if not vertical else 320
    tsize = 64 if not vertical else 76
    ty = 90 if not vertical else 260
    seek = ["-ss", f"{start:.2f}", "-t", f"{length:.2f}"] if start is not None else []
    total = length if length else duration(mp3)
    fade = f",afade=t=in:d=0.05,afade=t=out:st={total - 0.4:.2f}:d=0.4" if start is not None else ""
    if vertical:
        # Short: a capa NÍTIDA no centro com zoom lento desde o 1º quadro (movimento logo de cara segura o deslize),
        # sobre a mesma capa desfocada; a música entra cantando, sem fade de entrada (ver pick_shorts).
        fg_w = int(w * 0.92)
        base = (
            f"[0:v]split=2[b0][f0];"
            f"[b0]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},gblur=sigma=18,"
            f"eq=brightness=-0.25:saturation=0.9[b1];"
            f"[f0]scale={fg_w}:-2,scale=w='trunc({fg_w}*(1+0.20*t/{total:.2f}+0.012*sin(2*PI*t*1.6))/2)*2':h=-2:eval=frame[f1];"
            f"[b1][f1]overlay=(W-w)/2:(H-h)/2-80,format=yuv420p[bg];"
        )
    else:
        base = (f"[0:v]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},gblur=sigma=6,"
                f"eq=brightness=-0.22:saturation=0.9,format=yuv420p[bg];")
    fc = (
        base +
        f"[1:a]anull{fade},asplit=2[a1][a2];"
        f"[a1]showfreqs=s={w}x{bars_h}:mode=bar:fscale=log:ascale=sqrt:win_size=2048:colors=white@0.85,format=rgba,"
        f"colorchannelmixer=aa=0.55[bars];"
        f"[bg][bars]overlay=0:{h - bars_h}[v1];"
        f"[v1]drawtext=fontfile='{fontfile}':text='{esc(title)}':fontsize={tsize}:fontcolor=white:borderw=3:bordercolor=black@0.6:"
        f"x=(w-text_w)/2:y={ty},"
        f"drawtext=fontfile='{fontfile}':text='{esc(channel)}':fontsize={int(tsize * 0.5)}:fontcolor=white@0.85:borderw=2:"
        f"bordercolor=black@0.6:x=(w-text_w)/2:y={ty + int(tsize * 1.35)},"
        f"ass='{ass}':fontsdir='{fontsdir}'[v]"
    )
    run(["ffmpeg", "-loglevel", "error", "-y", "-loop", "1", "-framerate", "24", "-i", str(bg), *seek, "-i", str(mp3),
         "-filter_complex", fc, "-map", "[v]", "-map", "[a2]", "-t", f"{total:.2f}", "-r", "24",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
         "-movflags", "+faststart", str(out)])


def pick_shorts(cues, total, n=3, max_len=32.0):
    """Escolhe trechos diferentes: 1º refrão, um verso mais adiante e o último refrão."""
    blocks, cur = [], None
    for a, b, _, sec in cues:
        if cur and cur["sec"] == sec and a - cur["end"] < 8:
            cur["end"] = b
        else:
            cur = {"sec": sec, "start": a, "end": b}
            blocks.append(cur)
    chorus = [b for b in blocks if "chorus" in b["sec"]]
    other = [b for b in blocks if "chorus" not in b["sec"]]
    picks = []
    if chorus:
        picks.append(chorus[0])
    if len(other) > 1:
        picks.append(other[1])
    elif other:
        picks.append(other[0])
    if len(chorus) > 1:
        picks.append(chorus[-1])
    for b in blocks:
        if len(picks) >= n:
            break
        if b not in picks:
            picks.append(b)
    out = []
    for b in picks[:n]:
        s = max(0.0, b["start"] - 0.15)          # entra já na voz: silêncio no começo faz deslizar
        length = min(max_len, max(15.0, b["end"] - s + 1.5), total - s)
        out.append((s, length))
    return out


def main():
    mp3, req, bg, outdir, title, channel = sys.argv[1:7]
    fontfile = sys.argv[7] if len(sys.argv) > 7 else "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
    fontsdir = str(Path(fontfile).parent)
    from PIL import ImageFont
    font = ImageFont.truetype(fontfile, 20).getname()[0]
    out = Path(outdir)
    out.mkdir(parents=True, exist_ok=True)
    total = duration(mp3)
    cues = align(json.load(open(req))["lyrics"], transcribe_words(mp3), total)
    json.dump([{"inicio": round(a, 2), "fim": round(b, 2), "linha": t, "secao": s} for a, b, t, s in cues],
              open(out / "letra_sincronizada.json", "w"), indent=1)
    write_ass(out / "longo.ass", cues, 1920, 1080, font, 62, 330)
    render(mp3, bg, out / "longo.ass", out / "musica.mp4", 1920, 1080, title, channel, fontfile, fontsdir)
    picks = pick_shorts(cues, total)
    json.dump([{"inicio": round(s, 2), "duracao": round(length, 2),
                "linha": next((t for a, b, t, _ in cues if b > s + 0.5), "")} for s, length in picks],
              open(out / "shorts.json", "w"), indent=1)
    for i, (s, length) in enumerate(picks, 1):
        write_ass(out / f"short{i}.ass", cues, 1080, 1920, font, 96, 560, offset=s, clip=length, karaoke=True)
        render(mp3, bg, out / f"short{i}.ass", out / f"short{i}.mp4", 1080, 1920, title, channel, fontfile, fontsdir, s, length)
    print("ok", total)


if __name__ == "__main__":
    main()
