# voices/ (Person B)

Voice packs for the core's TTS. Nothing is here yet. The M0 core uses stock
[Kokoro-82M](https://huggingface.co/hexgrad/Kokoro-82M) voices (`af_heart` for English, `hf_alpha` for Hindi), which
are chosen with `--voice-en` / `--voice-hi`.

Planned (M6, Voice Lab):

- Each voice gets a folder with a small manifest (engine, base model, adapter/checkpoint path, language, licence,
  consent record id) and nothing else. **Weights and recordings are never committed** (`*.safetensors`, `*.onnx` and
  `models/` are already git-ignored).
- Checkpoints trained off-device (Kaggle GPU fine-tunes, Hima adapters through `hima-finetune`) are loaded by path
  as another `TTS` engine (`core/hikari_core/engines/`). Engines that can't report phoneme timings get them from the
  aligner (M1) for lip sync.
- A voice can only be used for training or speech after the core has stored a consent record for it
  (DECISIONS 2026-11-26, Voice Lab).
