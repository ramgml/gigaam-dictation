import time
import torch
import gigaam

print("torch", torch.__version__, "cuda", torch.cuda.is_available())
if torch.cuda.is_available():
    print("gpu", torch.cuda.get_device_name(0))

t0 = time.time()
model = gigaam.load_model("v4_rnnt")
print(f"model loaded in {time.time() - t0:.2f}s on {model._device}")
if torch.cuda.is_available():
    print("vram allocated MB", round(torch.cuda.memory_allocated() / 2**20, 1))

audio = gigaam.utils.download_short_audio()
t0 = time.time()
result = model.transcribe(audio)
print(f"transcribed in {time.time() - t0:.2f}s")
print("E2E:", result["e2e"].text)
print("RAW:", result["raw"].text)
