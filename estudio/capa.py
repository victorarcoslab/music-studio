"""Capa/ilustração da música em CPU: SDXL base (licença OpenRAIL++) + LCM-LoRA, poucas etapas.

uso: python estudio/capa.py "prompt" saida.jpg [seed]
"""
import sys, time
import torch
from diffusers import StableDiffusionXLPipeline, LCMScheduler

prompt, out = sys.argv[1], sys.argv[2]
seed = int(sys.argv[3]) if len(sys.argv) > 3 else 0
t = time.time()
pipe = StableDiffusionXLPipeline.from_pretrained("stabilityai/stable-diffusion-xl-base-1.0", torch_dtype=torch.float32,
                                                 variant="fp16", use_safetensors=True)
pipe.scheduler = LCMScheduler.from_config(pipe.scheduler.config)
pipe.load_lora_weights("latent-consistency/lcm-lora-sdxl")
pipe.fuse_lora()
pipe.enable_vae_tiling()
print("carregado em", round(time.time() - t), "s", flush=True)
t = time.time()
img = pipe(prompt=prompt + ", painterly digital illustration, rich colors, cinematic lighting, no text, no letters, no watermark",
           negative_prompt=None, num_inference_steps=6, guidance_scale=1.0, width=1344, height=768,
           generator=torch.Generator().manual_seed(seed)).images[0]
img.save(out, quality=92)
print("imagem em", round(time.time() - t), "s", flush=True)
