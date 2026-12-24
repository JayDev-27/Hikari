"""Small local Kokoro style adapter. Train only a 256-value offset, never the shared model.

Use time-averaged spectra at two resolutions because recordings and synthesized speech have
different durations. This is a timbre approximation, not a speaker verification system.
"""

from __future__ import annotations

import numpy as np

from ..audio import TTS_RATE


def _features(audio):
    import torch

    audio = audio / audio.square().mean().clamp_min(1e-8).sqrt()
    features = []
    for size in (512, 2048):
        win = torch.hann_window(size, device=audio.device)
        spectrum = torch.stft(audio, size, window=win, return_complex=True).abs()
        # Ignore frequencies above 8 kHz, dominated by mic noise and room coloration.
        features.append(spectrum[: size * 8000 // TTS_RATE].mean(dim=1).clamp_min(0.01).log())
    return torch.cat(features)


def distance(a: np.ndarray, b: np.ndarray) -> float:
    import torch

    return float((_features(torch.from_numpy(a)) - _features(torch.from_numpy(b))).abs().mean())


class Fit:
    def __init__(self):
        import torch

        self.delta = torch.zeros(1, 256, requires_grad=True)
        self.optim = torch.optim.Adam([self.delta], lr=0.012)

    def step(self, engine, text: str, target: np.ndarray) -> float:
        import torch

        self.optim.zero_grad()
        prediction = engine.training_audio(text, self.delta)
        loss = (_features(prediction) - _features(torch.from_numpy(target))).abs().mean()
        loss = loss + 2 * self.delta.square().mean()
        loss.backward()
        torch.nn.utils.clip_grad_norm_([self.delta], max_norm=1.0, error_if_nonfinite=True)
        self.optim.step()
        with torch.no_grad():
            self.delta.clamp_(-0.12, 0.12)
        return float(loss.detach())

    def weights(self) -> list[float]:
        return self.delta.detach().flatten().tolist()
