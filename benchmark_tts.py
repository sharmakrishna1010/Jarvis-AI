import time, statistics, torch
from kokoro import KPipeline

TEXT = ("Good evening. I have checked your calendar, and you have two meetings "
        "tomorrow. Would you like me to set a reminder for both of them?")
SR = 24000  # Kokoro outputs 24 kHz audio
RUNS = 5

def synth(pipe):
    chunks = [a for _, _, a in pipe(TEXT, voice="af_heart")]
    return torch.cat([torch.as_tensor(c) for c in chunks])

def bench(device):
    pipe = KPipeline(lang_code="a", device=device)
    synth(pipe)  # warm-up: first call includes loading/kernel setup, so don't count it
    times = []
    for _ in range(RUNS):
        if device == "cuda":
            torch.cuda.synchronize()  # GPU runs async, so wait before starting the clock
        t = time.perf_counter()
        audio = synth(pipe)
        if device == "cuda":
            torch.cuda.synchronize()  # and wait again before stopping it
        times.append(time.perf_counter() - t)
    dur = len(audio) / SR
    med = statistics.median(times)
    print(f"{device.upper():5} | median {med:.2f}s | audio {dur:.2f}s | RTF {med/dur:.3f} | runs {[round(t,2) for t in times]}")
    return med

cpu = bench("cpu")
gpu = bench("cuda")
print(f"GPU is {cpu/gpu:.1f}x faster, {100*(1-gpu/cpu):.0f}% less generation time")
