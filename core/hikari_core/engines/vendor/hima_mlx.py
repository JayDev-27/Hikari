# Vendored from https://huggingface.co/Prahaladha/hima-asr-mlx-4bit/blob/d29cb7b2786e00f5c0fdcc9ae741181b3aca15ba/hima_mlx.py
# (sha256 8b3b5e710cab1fe81dcdc55bd0c469ee108d495b1cc4d48b1c61b44541fa2514), Copyright 2026 the Hima authors,
# Apache License 2.0 (core/hikari_core/engines/vendor/LICENSE-hima, NOTICE-hima).
#
# Trimmed for Hikari: inference only. Removed:
# - `convert()`, which needs torch;
# - the decision head (`head` / `decide` / `run`), which loads and executes another file from the model folder at
#   runtime;
# - the librosa resampling path (the core resamples to 16 kHz itself).
# `_write` also returns the raw decoded text, so the caller can read the language tag the model writes.
# The model code is otherwise unchanged.
#
# The weights loaded by this code are not covered by the Apache licence alone: the text decoder is a Gemma Model
# Derivative under the Gemma Terms of Use (ai.google.dev/gemma/terms), including its Prohibited Use Policy.
# ruff: noqa
"""Hima-ASR on Apple Silicon with MLX (trimmed; see header)."""
import json, math, os, re, unicodedata
import numpy as np
import mlx.core as mx
import mlx.nn as nn
from mlx_lm.models import gemma3_text

RATE, WINDOW, CHUNK = 16000, 50, 100
LANGUAGE_NAMES = {"as": "assamese", "bn": "bengali", "en": "english", "gu": "gujarati", "hi": "hindi", "kn": "kannada",
                  "ml": "malayalam", "mr": "marathi", "or": "odia", "pa": "punjabi", "ta": "tamil", "te": "telugu"}


# ---------------------------------------------------------------- text helpers (same as the released model)
_JOINERS = {"‌", "‍"}
_TAG = re.compile(r"<[^>]*>|\[[^\]]*\]")
_CHILLU_OF = {"ണ": "ൺ", "ന": "ൻ", "ര": "ർ", "ല": "ൽ", "ള": "ൾ", "ക": "ൿ"}
_CHILLU = re.compile("(?<!്)([ണനരലളക])്‍?(?![ഀ-ൿ])")


def clean_text(text):
    text = unicodedata.normalize("NFC", text or "")
    text = _CHILLU.sub(lambda m: _CHILLU_OF[m.group(1)], text)
    text = _TAG.sub(" ", text)
    out = []
    for i, ch in enumerate(text):
        kind = unicodedata.category(ch)[0]
        if ch in _JOINERS:
            out.append(ch)
        elif ch in "'’" and 0 < i < len(text) - 1 and text[i - 1].isalpha() and text[i + 1].isalpha():
            out.append("'")
        elif kind in "LMN":
            out.append(ch)
        else:
            out.append(" ")
    return " ".join("".join(out).lower().split())


def _loop_length(p):
    for size in range(1, 9):
        times = 6 if size == 1 else 4
        if len(p) >= size * times and p[-size * times:] == p[-size:] * times:
            return size
    for size in range(9, 81):
        if len(p) >= size * 3 and p[-size * 3:] == p[-size:] * 3:
            return size
    return 0


def _cut_loop(p):
    size = _loop_length(p)
    if size == 0:
        return p
    unit = p[-size:]
    while len(p) >= 2 * size and p[-2 * size:] == unit * 2:
        p = p[:-size]
    return p


# ---------------------------------------------------------------- modules
class EncLayer(nn.Module):
    def __init__(self, d, heads, ffn):
        super().__init__()
        self.heads = heads
        self.self_attn_layer_norm = nn.LayerNorm(d)
        self.q_proj, self.k_proj, self.v_proj, self.out_proj = (nn.Linear(d, d) for _ in range(4))
        self.final_layer_norm = nn.LayerNorm(d)
        self.fc1, self.fc2 = nn.Linear(d, ffn), nn.Linear(ffn, d)

    def __call__(self, x, mask):
        n, d = x.shape
        H, D = self.heads, d // self.heads
        h = self.self_attn_layer_norm(x)
        q, k, v = (f(h).reshape(n, H, D).transpose(1, 0, 2)[None] for f in (self.q_proj, self.k_proj, self.v_proj))
        a = mx.fast.scaled_dot_product_attention(q, k, v, scale=D ** -0.5, mask=mask)[0].transpose(1, 0, 2).reshape(n, d)
        x = x + self.out_proj(a)
        return x + self.fc2(nn.gelu(self.fc1(self.final_layer_norm(x))))


class Encoder(nn.Module):
    def __init__(self, c):
        super().__init__()
        ch = c["downsample_hidden_size"]
        self.conv2d1 = nn.Conv2d(1, ch, 3, 2, 1)
        self.conv2d2 = nn.Conv2d(ch, ch, 3, 2, 1)
        self.conv2d3 = nn.Conv2d(ch, ch, 3, 2, 1)
        self.conv_out = nn.Linear(ch * 16, c["d_model"], bias=False)
        self.layers = [EncLayer(c["d_model"], c["encoder_attention_heads"], c["encoder_ffn_dim"]) for _ in range(c["encoder_layers"])]
        self.ln_post = nn.LayerNorm(c["d_model"])
        d = c["d_model"]
        inc = math.log(10000) / (d // 2 - 1)
        t = np.arange(13)[:, None] * np.exp(-inc * np.arange(d // 2))[None]
        self._pos = mx.array(np.concatenate([np.sin(t), np.cos(t)], 1).astype(np.float32))

    def __call__(self, mel, n_frames):
        """mel [128, T] (T a multiple of 100) -> frames [n_frames, d]"""
        nc = mel.shape[1] // CHUNK
        x = mel.reshape(128, nc, CHUNK).transpose(1, 0, 2)[..., None]               # [nc, freq, time, 1]  (NHWC)
        x = nn.gelu(self.conv2d1(x)); x = nn.gelu(self.conv2d2(x)); x = nn.gelu(self.conv2d3(x))
        c, fr, ts, ch = x.shape
        x = self.conv_out(x.transpose(0, 2, 3, 1).reshape(c, ts, ch * fr))           # channel-major, then freq (as in torch)
        x = (x + self._pos[:ts].astype(x.dtype)).reshape(c * ts, -1)[:n_frames]
        i = mx.arange(n_frames)
        mask = (i[:, None] // 104) == (i[None, :] // 104)                            # attention inside its own 8 s window
        for l in self.layers:
            x = l(x, mask)
        return self.ln_post(x)


class Projector(nn.Module):
    def __init__(self, d, hidden, width):
        super().__init__()
        self.linear_1, self.linear_2, self.map = nn.Linear(d, d), nn.Linear(d, hidden), nn.Linear(hidden, width)

    def __call__(self, x):
        return self.map(self.linear_2(nn.gelu(self.linear_1(x))))


class Hima(nn.Module):
    def __init__(self, cfg):
        super().__init__()
        e, t = cfg["audio_encoder_config"], cfg["text_decoder_config"]
        self.audio_encoder = Encoder(e)
        self.projector = Projector(e["d_model"], cfg["projector_hidden_size"], t["hidden_size"])
        args = gemma3_text.ModelArgs(model_type="gemma3_text", hidden_size=t["hidden_size"], num_hidden_layers=t["num_hidden_layers"],
                                     intermediate_size=t["intermediate_size"], num_attention_heads=t["num_attention_heads"],
                                     head_dim=t["head_dim"], rms_norm_eps=t["rms_norm_eps"], vocab_size=len(cfg["keep_ids"]),
                                     num_key_value_heads=t["num_key_value_heads"],
                                     rope_theta=t["rope_parameters"]["full_attention"]["rope_theta"],
                                     rope_local_base_freq=t["rope_parameters"]["sliding_attention"]["rope_theta"],
                                     query_pre_attn_scalar=t["query_pre_attn_scalar"], sliding_window=t["sliding_window"],
                                     sliding_window_pattern=t.get("_sliding_window_pattern", 6))
        self.text_decoder = gemma3_text.Model(args)
        self.start_of_text = mx.zeros((t["hidden_size"],))
        self.head = nn.Linear(t["hidden_size"], len(cfg["keep_ids"]), bias=False)  # output table, kept pieces only


PARTS = {"encoder": "audio_encoder.", "projector": "projector.", "writer": "text_decoder.model.layers.",
         "embed": "text_decoder.model.embed_tokens", "head": "head"}


def _predicate(quant):
    """quant: {part: [bits, group_size]} -> nn.quantize predicate (parts left out stay in float)."""
    def pred(path, m):
        if not isinstance(m, (nn.Linear, nn.Embedding)):
            return False
        for part, prefix in PARTS.items():
            if path.startswith(prefix) and part in quant:
                b, g = quant[part]
                return {"bits": b, "group_size": g} if m.weight.shape[-1] % g == 0 else False
        return False
    return pred


# ---------------------------------------------------------------- inference
def _find(path, name):
    d = os.path.abspath(path)
    for _ in range(3):
        if os.path.exists(os.path.join(d, name)):
            return d
        d = os.path.dirname(d)
    raise FileNotFoundError(f"{name} not found near {path}")


class HimaMLX:
    def __init__(self, path):
        """path: a local model folder (the core downloads it with huggingface_hub at a pinned revision)."""
        from tokenizers import Tokenizer
        self.root = path
        self.cfg = json.load(open(os.path.join(path, "config.json")))
        self.model = Hima(self.cfg)
        q = self.cfg.get("quantization")
        if q:
            nn.quantize(self.model, class_predicate=_predicate(q["parts"]))
        self.model.text_decoder.sanitize({})
        self.model.load_weights(os.path.join(path, "model.safetensors"))
        mx.eval(self.model.parameters())
        self.keep = np.array(self.cfg["keep_ids"])
        self.row = {int(t): i for i, t in enumerate(self.keep)}
        assets = _find(path, "tokenizer.json")
        self.filters = np.load(os.path.join(_find(path, "mel_filters.npy"), "mel_filters.npy"))
        self.tok = Tokenizer.from_file(os.path.join(assets, "tokenizer.json"))
        t = self.cfg["text_decoder_config"]
        self.bos, self.eos = t["bos_token_id"], t["eos_token_id"]
        self.scale = mx.array(t["hidden_size"] ** 0.5, mx.bfloat16).astype(mx.float32)   # what mlx_lm multiplies inputs by
        self.true_scale = t["hidden_size"] ** 0.5
        self.dt = getattr(mx, self.cfg.get("mlx_dtype", "float16"))
        self.dec = self.model.text_decoder

    def _embed(self, ids):
        e = self.dec.model.embed_tokens(mx.array([self.row[i] for i in ids]))       # unscaled rows (kept pieces only)
        return e.astype(mx.float32) * self.true_scale

    def listen(self, audio):
        """audio: float32 mono at 16 kHz."""
        x = np.ascontiguousarray(audio, dtype=np.float32)
        m, n_valid = _log_mel(x, self.filters)
        mel = mx.array(m).astype(self.dt)
        n = sum(_post(min(CHUNK, n_valid - i * CHUNK)) for i in range(mel.shape[1] // CHUNK))
        return self.model.audio_encoder(mel, n)

    def _prefill(self, pre, cache=None):
        """Run the writer over input vectors pre [L, 640]; returns the last normed state."""
        from mlx_lm.models.base import create_attention_mask
        m = self.dec.model
        cache = cache or [None] * len(m.layers)
        h = (pre / self.scale).astype(self.dt)[None]
        h = h * mx.array(m.args.hidden_size ** 0.5, mx.bfloat16).astype(h.dtype)          # exactly what mlx_lm does
        pat = m.sliding_window_pattern
        g = create_attention_mask(h, cache[pat - 1])
        w = create_attention_mask(h, cache[0], window_size=m.window_size)
        for i, (layer, c) in enumerate(zip(m.layers, cache)):
            h = layer(h, g if i % pat == pat - 1 else w, c)
        return m.norm(h)

    def _write(self, frames, language=None, style="native", max_pieces=512):
        """Returns (clean text, raw decoded text including the model's own language/style tag)."""
        sound = self.model.projector(frames).astype(mx.float32)
        parts = [self._embed([self.bos]), sound, self.model.start_of_text[None].astype(mx.float32)]
        if language is not None:
            parts.append(self._embed(self.tok.encode("<%s %s>" % (LANGUAGE_NAMES[language], style), add_special_tokens=False).ids))
        cache = self.dec.make_cache()
        h = self._prefill(mx.concatenate(parts), cache)
        limit = min(max_pieces, int(1.5 * frames.shape[0]) + 8)
        out = []
        for _ in range(limit):
            j = int(mx.argmax(self.model.head(h[0, -1])))
            tok = int(self.keep[j])
            if tok == self.eos:
                break
            out.append(tok)
            if len(out) >= limit:
                break
            if _loop_length(out) > 0:
                out = _cut_loop(out)
                break
            h = self.dec.model(None, cache, input_embeddings=(self._embed([tok]) / self.scale).astype(self.dt)[None])
        raw = self.tok.decode(out, skip_special_tokens=False)
        return clean_text(raw), raw

    def transcribe(self, audio, language=None, style="native", max_pieces=512):
        return self._write(self.listen(audio), language, style, max_pieces)


# ---- audio front end in numpy (same maths as Qwen3ASRFeatureExtractor, no torch) ----
def _log_mel(x, filters):
    """x: float32 mono 16 kHz. Returns (mel [128, T] padded to a multiple of 100, n_valid mel frames)."""
    if len(x) < 8000:
        x = np.pad(x, (0, 8000 - len(x)))                              # short clips: zero-pad to 0.5 s (counted as real)
    n_fft, hop = 400, 160
    xp = np.pad(x, (n_fft // 2, n_fft // 2), mode="reflect")
    n_frames = 1 + (len(xp) - n_fft) // hop
    idx = np.arange(n_fft)[None, :] + hop * np.arange(n_frames)[:, None]
    win = (0.5 - 0.5 * np.cos(2 * np.pi * np.arange(n_fft) / n_fft)).astype(np.float32)   # periodic Hann
    spec = np.fft.rfft(xp[idx] * win, axis=1)
    mag = (spec.real ** 2 + spec.imag ** 2).astype(np.float32)[:-1].T                     # [201, frames-1]
    log = np.log10(np.maximum(filters.T @ mag, 1e-10))
    log = np.maximum(log, log.max() - 8.0)
    log = ((log + 4.0) / 4.0).astype(np.float32)
    n_valid = log.shape[1]
    pad = (-n_valid) % CHUNK
    return np.pad(log, ((0, 0), (0, pad))), n_valid


def _post(n):
    for _ in range(3):
        n = (n - 1) // 2 + 1 if n > 0 else 0
    return n
