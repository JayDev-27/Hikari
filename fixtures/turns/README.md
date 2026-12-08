# Recorded turns

Use the [core recorder](../../core/README.md#replay-a-recorded-turn) to capture a turn from a running core. One
JSONL file contains one complete reply, from `turn.start` through `tts.end` and the final idle state. Each line is
a current-protocol WebSocket frame. Audio stays in the `tts.chunk` payloads with their timestamps and phonemes.
Voice input fixtures include the transcript. The recorder leaves the input WAV out of the fixture.

Captures here are ignored by Git by default. Check reply audio and conversation text before sharing a fixture.
