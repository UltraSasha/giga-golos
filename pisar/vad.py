"""Детектор голоса: Silero VAD (ONNX, 2,3 МБ, процессор).

Нужен, чтобы дослушать фразу: клавишу часто отпускают (или жмут второй
раз) раньше, чем договорили. Громкость тут не годится — фон есть всегда,
а вентилятор, музыка и стук клавиш бывают громче тихого голоса. Silero
отличает именно речь. Считает кадры по 32 мс, на кадр ~0,1 мс.

Файл модели — install.sh кладёт его в model/ рядом с GigaAM и сверяет
SHA-256. Нет файла — дослушивание просто выключено.
"""
from __future__ import annotations

import hashlib
import os

import numpy as np

URL = "https://github.com/snakers4/silero-vad/raw/v6.2.3/src/silero_vad/data/silero_vad.onnx"
SHA256 = "1a153a22f4509e292a94e67d6f9b85e8deb25b4988682b7e174c65279d8788e3"
FILE = "silero_vad.onnx"
RATE = 16000
FRAME = 512      # 32 мс: столько модель берёт за раз на 16 кГц
CONTEXT = 64     # хвост прошлого кадра, его модель ждёт перед новым

_session = None


def find_model() -> str | None:
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for d in (os.environ.get("PISAR_MODEL_DIR", ""), os.path.join(root, "model")):
        path = os.path.join(d, FILE) if d else ""
        if path and os.path.exists(path):
            return path
    return None


def verify(path: str) -> bool:
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest() == SHA256


class Stream:
    """Поток звука одной записи: подаём байты s16le, получаем вероятности речи."""

    def __init__(self, path: str):
        global _session
        if _session is None:
            import onnxruntime as rt
            opts = rt.SessionOptions()
            opts.intra_op_num_threads = 1   # модель крошечная, потоки только мешают
            opts.inter_op_num_threads = 1
            _session = rt.InferenceSession(path, providers=["CPUExecutionProvider"], sess_options=opts)
        self.state = np.zeros((2, 1, 128), dtype=np.float32)
        self.context = np.zeros((1, CONTEXT), dtype=np.float32)
        self.pending = np.zeros(0, dtype=np.float32)
        self.sr = np.array(RATE, dtype=np.int64)

    def feed(self, pcm: bytes) -> list[float]:
        """Вероятности речи для каждого полного кадра в поданном куске."""
        a = np.frombuffer(pcm[:len(pcm) // 2 * 2], dtype=np.int16).astype(np.float32) / 32768
        self.pending = np.concatenate([self.pending, a])
        probs = []
        while len(self.pending) >= FRAME:
            frame = self.pending[:FRAME].reshape(1, FRAME)
            self.pending = self.pending[FRAME:]
            x = np.concatenate([self.context, frame], axis=1)
            out, self.state = _session.run(None, {"input": x, "state": self.state, "sr": self.sr})
            self.context = frame[:, -CONTEXT:]
            probs.append(float(out[0][0]))
        return probs
