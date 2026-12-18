# -*- coding: utf-8 -*-
"""voice_input 模块单元测试（不依赖真实麦克风和模型）。"""
import os
import tempfile
import unittest
from unittest import mock

import numpy as np

import voice_input


class _FakeInfo:
    language = "zh"


class _FakeSeg:
    def __init__(self, text):
        self.text = text


class _FakeModel:
    def __init__(self):
        self.calls = []

    def transcribe(self, audio, **kwargs):
        self.calls.append((audio, kwargs))
        return iter([_FakeSeg("请帮我"), _FakeSeg("打开文件夹。")]), _FakeInfo()


class TestVoiceInput(unittest.TestCase):
    def test_resample_length(self):
        src = np.sin(np.linspace(0, 20, 4410)).astype(np.float32)
        out = voice_input._resample(src, 44100, 16000)
        self.assertEqual(len(out), 1600)
        self.assertEqual(out.dtype, np.float32)

    def test_silence_rejected(self):
        audio = np.zeros(16000, dtype=np.float32)
        res = voice_input.transcribe_array(audio)
        self.assertFalse(res["ok"])
        self.assertIn("没有检测到声音", res["error"])

    def test_prepare_audio_trims_and_normalizes(self):
        audio = np.zeros(32000, dtype=np.float32)
        audio[8000:16000] = 0.02 * np.sin(np.linspace(0, 50, 8000)).astype(np.float32)
        arr, rate, err = voice_input._prepare_audio(audio, 16000)
        self.assertIsNone(err)
        self.assertEqual(rate, 16000)
        self.assertLess(len(arr), len(audio))
        self.assertGreater(float(np.max(np.abs(arr))), 0.5)

    def test_resolve_explicit_model_dir(self):
        with tempfile.TemporaryDirectory() as d:
            open(os.path.join(d, "model.bin"), "wb").close()
            with open(os.path.join(d, "config.json"), "w", encoding="utf-8") as f:
                f.write("{}")
            self.assertEqual(voice_input.resolve_model_dir(d), os.path.abspath(d))

    def test_transcribe_with_mock_model(self):
        fake = _FakeModel()
        audio = np.zeros(16000, dtype=np.float32)
        audio[4000:8000] = 0.2
        with mock.patch.object(voice_input, "_get_model", return_value=fake):
            res = voice_input.transcribe_array(audio, language="zh")
        self.assertTrue(res["ok"])
        self.assertEqual(res["text"], "请帮我打开文件夹。")
        self.assertEqual(res["language"], "zh")
        _, kwargs = fake.calls[0]
        self.assertEqual(kwargs["language"], "zh")
        self.assertIn("普通话", kwargs["initial_prompt"])
        self.assertIn("项目", kwargs["initial_prompt"])
        self.assertFalse(kwargs["vad_filter"])

    def test_transcribe_auto_language(self):
        fake = _FakeModel()
        audio = np.zeros(16000, dtype=np.float32)
        audio[4000:8000] = 0.2
        with mock.patch.object(voice_input, "_get_model", return_value=fake):
            res = voice_input.transcribe_array(audio, language="auto")
        self.assertTrue(res["ok"])
        _, kwargs = fake.calls[0]
        self.assertIsNone(kwargs["language"])

    def test_stop_without_recording(self):
        voice_input.cancel_recording()
        res = voice_input.stop_and_transcribe()
        self.assertFalse(res["ok"])
        self.assertIn("没有录到音频", res["error"])


if __name__ == "__main__":
    unittest.main()