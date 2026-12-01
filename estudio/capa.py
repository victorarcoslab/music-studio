"""Capa/ilustração da música em CPU: SDXL base (licença OpenRAIL++) + LCM-LoRA, poucas etapas.

Carrega em duas fases para caber com folga na memória do runner (16 GB): primeiro só os codificadores de
texto, depois só a UNet e o VAE.

uso: python estudio/capa.py "prompt" saida.jpg [seed]
"""
import gc, sys, time
import torch
from diffusers import StableDiffusionXLPipeline, LCMScheduler

MODELO = "stabilityai/stable-diffusion-xl-base-1.0"
prompt, out = sys.argv[1], sys.argv[2]
seed = int(sys.argv[3]) if len(sys.argv) > 3 else 0
prompt += ", painterly digital illustration, rich colors, cinematic lighting, no text, no letters, no watermark"

t = time.time()
enc = StableDiffusionXLPipeline.from_pretrained(MODELO, unet=None, vae=None, torch_dtype=torch.float32,
                                                variant="fp16", use_safetensors=True)
with torch.no_grad():
    pe, _, ppe, _ = enc.encode_prompt(prompt, device="cpu", num_images_per_prompt=1, do_classifier_free_guidance=False)
del enc
gc.collect()
print("texto codificado em", round(time.time() - t), "s", flush=True)

t = time.time()
pipe = StableDiffusionXLPipeline.from_pretrained(MODELO, text_encoder=None, text_encoder_2=None, tokenizer=None,
                                                 tokenizer_2=None, torch_dtype=torch.float32, variant="fp16",
                                                 use_safetensors=True)
pipe.scheduler = LCMScheduler.from_config(pipe.scheduler.config)
pipe.load_lora_weights("latent-consistency/lcm-lora-sdxl")
pipe.fuse_lora()
pipe.unload_lora_weights()
pipe.vae.enable_tiling()
gc.collect()
print("carregado em", round(time.time() - t), "s", flush=True)

t = time.time()
img = pipe(prompt_embeds=pe, pooled_prompt_embeds=ppe, num_inference_steps=6, guidance_scale=1.0, width=1344, height=768,
           generator=torch.Generator().manual_seed(seed)).images[0]
img.save(out, quality=92)
print("imagem em", round(time.time() - t), "s", flush=True)
