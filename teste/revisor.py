"""Revisor simples: transcreve o mp3 com Whisper (CPU) e mede quanto da letra foi entendido."""
import json, re, sys, subprocess
from faster_whisper import WhisperModel
mp3, req, out = sys.argv[1:4]
lyr = json.load(open(req))["lyrics"]
words = lambda t: re.findall(r"[a-z']+", re.sub(r"\[.*?\]", " ", t.lower()))
ref = set(words(lyr))
import numpy as np
pcm = subprocess.run(["ffmpeg","-loglevel","error","-i",mp3,"-f","s16le","-ac","1","-ar","16000","-"],capture_output=True).stdout
audio = np.frombuffer(pcm, np.int16).astype(np.float32) / 32768.0
segs, info = WhisperModel("small.en", device="cpu", compute_type="int8").transcribe(audio)
hyp_text = " ".join(s.text for s in segs)
hyp = set(words(hyp_text))
dur = float(subprocess.check_output(["ffprobe","-v","error","-show_entries","format=duration","-of","csv=p=0",mp3]).decode())
vol = subprocess.run(["ffmpeg","-i",mp3,"-af","volumedetect","-f","null","-"],capture_output=True,text=True).stderr
mean = re.search(r"mean_volume: ([-\d.]+)", vol); peak = re.search(r"max_volume: ([-\d.]+)", vol)
ln = subprocess.run(["ffmpeg","-i",mp3,"-af","ebur128=peak=true","-f","null","-"],capture_output=True,text=True).stderr
I = re.findall(r"I:\s+([-\d.]+) LUFS", ln); TP = re.findall(r"Peak:\s+([-\d.]+) dBFS", ln)
lufs = float(I[-1]) if I else None; tp = float(TP[-1]) if TP else None
volume_ok = lufs is not None and -23.5 <= lufs <= -20.0 and tp is not None and tp <= -1.5
json.dump({"lufs": lufs, "pico_real_db": tp, "volume_ok": volume_ok, "duracao_s": round(dur,1), "palavras_da_letra_ouvidas": round(len(ref & hyp)/max(1,len(ref)),2),
           "mean_db": float(mean.group(1)) if mean else None, "max_db": float(peak.group(1)) if peak else None,
           "transcricao": hyp_text.strip()[:1500]}, open(out,"w"), indent=2)
