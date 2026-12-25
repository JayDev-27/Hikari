"""Runs core's Kokoro path (text -> phonemes -> PL-BERT -> audio) with made-up weights, offline.
usage: voice_paths.py WEIGHTS.pth OUT.npz   (makes WEIGHTS if missing)"""
import hashlib, os, socket, sys, warnings
os.environ.setdefault("OMP_NUM_THREADS", "2")
attempts = []
real = socket.socket.connect
def guard(self, addr):
    if self.family != socket.AF_UNIX and addr[0] not in ("127.0.0.1", "::1"):
        attempts.append(addr); raise OSError("network blocked by test")
    return real(self, addr)
socket.socket.connect = guard
gai = socket.getaddrinfo
def gg(h, *a, **k):
    if h not in ("127.0.0.1", "localhost", "::1", None): attempts.append(h); raise OSError("network blocked by test")
    return gai(h, *a, **k)
socket.getaddrinfo = gg
warnings.simplefilter("ignore")
import numpy as np, torch, transformers
from kokoro import KModel, KPipeline
from hikari_core.engines.tts_kokoro import KokoroTTS, REPO
weights, out = sys.argv[1:3]
TEXT = {"en": ["Hi! What's the plan for today?", "Remind me to call Priya at five thirty."],
        "hi": ["नमस्ते, आप कैसे हैं?", "मुझे कल सुबह सात बजे जगा देना।"]}
pipes = {l: KPipeline(lang_code=l, repo_id=REPO, model=False) for l in "ah"}
ph = {}
for lang, ts in TEXT.items():
    for t in ts: ph[t] = "".join(r.phonemes for r in pipes["a" if lang == "en" else "h"](t))
base = '$;:,.!?¡¿—…"«»“” ' + "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz" + "ɑɐɒæɓʙβɔɕçɗɖðʤəɘɚɛɜɝɞɟʄɡɠɢʛɦɧħɥʜɨɪʝɭɬɫɮʟɱɯɰŋɳɲɴøɵɸθœɶʘɹɺɾɻʀʁɽʂʃʈʧʉʊʋⱱʌɣɤʍχʎʏʑʐʒʔʡʕʢǀǁǂǃˈˌːˑʼʴʰʱʲʷˠˤ˞↓↑→↗↘ᵻᵊ̩̃"
vocab = {c: i + 1 for i, c in enumerate(dict.fromkeys(base)) if i < 177}
cfg = dict(vocab=vocab, n_token=178, hidden_dim=512, style_dim=128, n_layer=3, n_mels=80, max_dur=50, dropout=0.2,
    text_encoder_kernel_size=5,
    istftnet=dict(upsample_kernel_sizes=[20, 12], upsample_rates=[10, 6], gen_istft_hop_size=5, gen_istft_n_fft=20,
        resblock_dilation_sizes=[[1, 3, 5]] * 3, resblock_kernel_sizes=[3, 7, 11], resblock="1", upsample_initial_channel=512)
        if False else dict(upsample_kernel_sizes=[20, 12], upsample_rates=[10, 6], gen_istft_hop_size=5, gen_istft_n_fft=20,
        resblock_dilation_sizes=[[1, 3, 5]] * 3, resblock_kernel_sizes=[3, 7, 11], upsample_initial_channel=512),
    plbert=dict(hidden_size=768, num_attention_heads=12, intermediate_size=2048, max_position_embeddings=512, num_hidden_layers=12, dropout=0.1))
if not os.path.exists(weights):
    torch.manual_seed(1); torch.save({}, weights + ".empty")
    m = KModel(REPO, cfg, weights + ".empty")
    torch.save({n: c.state_dict() for n, c in m.named_children()}, weights)
model = KModel(REPO, cfg, weights).eval()
tts = KokoroTTS("af_heart", "hf_alpha")
for l, v in (("a", "af_heart"), ("h", "hf_alpha")):
    p = KPipeline(lang_code=l, repo_id=REPO, model=model)
    g = torch.Generator().manual_seed(7)
    p.voices[v] = torch.randn(510, 1, 256, generator=g) * 0.1
    tts._pipelines[l] = p
res = {}
print("transformers", transformers.__version__, "torch", torch.__version__, sys.platform)
with torch.no_grad():
    ids = torch.arange(1, 60).unsqueeze(0); res["bert"] = model.bert(ids, attention_mask=torch.ones_like(ids)).numpy()
n = 0
for lang, ts in TEXT.items():
    for t in ts:
        torch.manual_seed(3); s = tts.render(t, lang, None)
        print(lang, ph[t], "| audio", s.samples.shape, "phonemes", len(s.phonemes), s.phoneme_source, "finite", bool(np.isfinite(s.samples).all()))
        assert len(s.samples) and s.phoneme_source == "tts"
        res[f"a{n}"] = s.samples; n += 1
np.savez(out, **res)
print("digest", hashlib.sha256(b"".join(v.tobytes() for v in res.values())).hexdigest()[:16], "| network attempts:", attempts)
