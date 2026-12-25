# Voice Lab

In **Settings → Providers → Voice**, choose **On this Mac → Kokoro 82M**. Open Voice Lab, create a voice, choose the script language and review consent. For another speaker, the app also requires a recorded statement. The core checks attestations, audio format, duration and levels. A human must verify that the speaker really agreed and read the statement.

Record 12 to 24 different English, Hindi or mixed lines. The core accepts mono PCM16 WAV at 24 kHz. Each retake replaces one line and invalidates the previous adapter. Training reserves one line for evaluation. It runs locally in the core even if the Voice Lab window closes. Changing providers or quitting Hikari restarts the core and interrupts training. Accepted clips survive.

Kokoro stays frozen. The optimizer fits a 256-value style offset to two time-averaged spectra of your recordings. The voice is an approximation. The report compares the base and adapted renderings against the reserved recording and measures generation time divided by audio duration. Lower spectral distance describes a closer frequency distribution. It cannot verify identity, pronunciation or naturalness. Listen to both samples in **Compare** before choosing **Use for replies**. Selection applies across characters while local Kokoro is active. **Use stock voice** reverses it.

## Data and deletion

The private database defaults to `~/Library/Application Support/Hikari/voices.sqlite3`. Override it with `HIKARI_VOICE_DB`. It holds consent evidence, PCM, adapter values, evaluation samples and comparisons. The application restricts the file to the current user. It is ordinary SQLite, so use disk encryption and protect backups. Deleting a voice cancels its training and removes these rows together. It cannot erase backups. Keep recordings and checkpoints out of Git.

The [Hima adapter notebook](hima-adapter.ipynb) is a separate research workflow for a local, independently authorized dataset and base model. It never reads Voice Lab. The [Hima model card](https://huggingface.co/Prahaladha/hima-tts-nano-hi) labels the license `other`. The [fine-tuning code](https://github.com/Prahaladha-Reddy/hima-finetune) has separate terms. The app ships no Hima TTS weights and only runs Kokoro style adapters.
