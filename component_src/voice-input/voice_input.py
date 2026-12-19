# -*- coding: utf-8 -*-
"""离线语音识别组件入口（随组件目录 + vendor 自举，不依赖 venv site-packages）。"""
import os as _os
import sys as _sys

_HERE = _os.path.dirname(_os.path.abspath(__file__))
if _HERE not in _sys.path:
    _sys.path.insert(0, _HERE)
_VENDOR = _os.path.join(_HERE, "vendor")
if _os.path.isdir(_VENDOR) and _VENDOR not in _sys.path:
    _sys.path.insert(0, _VENDOR)

# 录音：sounddevice 读取默认麦克风（16 kHz 单声道 float32，失败回退 44.1 kHz 后线性重采样）。
# 转写：faster-whisper（CPU int8 量化），完全离线，不把音频上传到网络。
import glob
import os
import re
import sys
import threading
import time

SAMPLE_RATE = 16000
MAX_RECORD_SECONDS = 60
MIN_RECORD_SECONDS = 0.35
DEFAULT_INITIAL_PROMPT = (
    "以下是普通话语音输入，请使用中文和规范标点。"
    "常见词：项目、文件夹、日志、代码、配置、终端、模型、接口、工作区、插件。"
)


class VoiceError(Exception):
    pass


class _Recorder:
    def __init__(self):
        self._lock = threading.Lock()
        self._stream = None
        self._chunks = []
        self._rate = SAMPLE_RATE
        self._frames = 0
        self._started_at = 0.0
        self._status = ""

    def start(self):
        with self._lock:
            if self._stream is not None:
                return {"ok": True, "already": True, "sample_rate": self._rate,
                        "max_seconds": MAX_RECORD_SECONDS}
            try:
                import sounddevice as sd
            except Exception as exc:
                return {"ok": False, "error": "语音输入组件不可用：%s" % exc}
            try:
                sd.query_devices(kind="input")
            except Exception:
                return {"ok": False, "error": "未检测到可用的麦克风设备"}
            self._chunks = []
            self._frames = 0
            self._status = ""
            self._started_at = time.time()
            stream = None
            last_err = None
            for rate in (SAMPLE_RATE, 44100):
                try:
                    stream = sd.InputStream(
                        samplerate=rate,
                        channels=1,
                        dtype="float32",
                        callback=self._callback,
                    )
                    self._rate = rate
                    self._stream = stream
                    stream.start()
                    break
                except Exception as exc:
                    last_err = exc
                    self._stream = None
                    if stream is not None:
                        try:
                            stream.close()
                        except Exception:
                            pass
                    stream = None
            if stream is None:
                self._chunks = []
                self._frames = 0
                return {
                    "ok": False,
                    "error": "无法打开麦克风：请检查系统隐私设置是否允许本程序使用麦克风，"
                             "或麦克风是否被其他程序占用（%s）" % (last_err,),
                }
            self._stream = stream
            return {"ok": True, "sample_rate": self._rate,
                    "max_seconds": MAX_RECORD_SECONDS}

    def _callback(self, indata, frames, _time, status):
        if status:
            self._status = str(status)
        if self._stream is None:
            return
        if self._frames >= MAX_RECORD_SECONDS * max(1, self._rate):
            return
        try:
            self._chunks.append(indata[:, 0].copy())
            self._frames += int(frames)
        except Exception:
            pass

    def stop(self, cancel=False):
        with self._lock:
            stream = self._stream
            self._stream = None
            chunks = self._chunks
            self._chunks = []
            rate = self._rate or SAMPLE_RATE
            self._frames = 0
        if stream is not None:
            try:
                stream.stop()
            except Exception:
                pass
            try:
                stream.close()
            except Exception:
                pass
        if cancel:
            return None, rate, None
        if not chunks:
            return None, rate, "没有录到音频，请检查麦克风后重试"
        try:
            import numpy as np
            audio = np.concatenate(chunks).astype(np.float32, copy=False)
        except Exception as exc:
            return None, rate, "音频数据读取失败：%s" % exc
        duration = len(audio) / float(rate)
        if duration < MIN_RECORD_SECONDS:
            return None, rate, "录音时间太短，请多说一会儿再结束"
        if rate != SAMPLE_RATE:
            audio = _resample(audio, rate, SAMPLE_RATE)
            rate = SAMPLE_RATE
        return audio, rate, None

    def is_recording(self):
        return self._stream is not None


_RECORDER = _Recorder()
_TRANSCRIBE_LOCK = threading.Lock()
_MODEL_LOCK = threading.Lock()
_MODEL = None
_MODEL_PATH = None


def _resample(audio, src_rate, dst_rate):
    import numpy as np
    src_rate = int(src_rate or 0)
    dst_rate = int(dst_rate or 0)
    if src_rate <= 0 or dst_rate <= 0 or src_rate == dst_rate or len(audio) == 0:
        return np.asarray(audio, dtype=np.float32)
    n = max(1, int(round(len(audio) * dst_rate / float(src_rate))))
    x_old = np.arange(len(audio), dtype=np.float64)
    x_new = np.linspace(0, len(audio) - 1, n, dtype=np.float64)
    out = np.interp(x_new, x_old, audio.astype(np.float64, copy=False))
    return out.astype(np.float32)


def _is_model_dir(path):
    if not path or not os.path.isdir(path):
        return False
    return (os.path.isfile(os.path.join(path, "model.bin"))
            and os.path.isfile(os.path.join(path, "config.json")))


def _search_hf_root(root):
    if not root or not os.path.isdir(root):
        return ""
    if _is_model_dir(root):
        return root
    patterns = (
        os.path.join(root, "models--*faster-whisper*", "snapshots", "*"),
        os.path.join(root, "models--*whisper*", "snapshots", "*"),
    )
    for pat in patterns:
        for snap in sorted(glob.glob(pat), reverse=True):
            if _is_model_dir(snap):
                return snap
    for name in ("faster-whisper-small", "whisper-small", "small"):
        direct = os.path.join(root, name)
        if _is_model_dir(direct):
            return direct
    return ""


def _model_search_roots(explicit=""):
    roots = []
    if explicit:
        p = os.path.expanduser(str(explicit))
        if p:
            roots.append(p)
    env_model = os.environ.get("DEEPBUDDY_WHISPER_MODEL") or os.environ.get("DEEPBUDDY_WHISPER_ROOT")
    if env_model:
        roots.append(os.path.expanduser(env_model))
    if getattr(sys, "frozen", False):
        app_dir = os.path.dirname(os.path.abspath(sys.executable))
        meipass = getattr(sys, "_MEIPASS", "")
    else:
        app_dir = os.path.dirname(os.path.abspath(__file__))
        meipass = ""
    for base in (app_dir, meipass):
        if base:
            roots.append(os.path.join(base, "models"))
            roots.append(os.path.join(base, "models", "faster-whisper-small"))
    # 本机已缓存的模型位置（开发环境 / 现有离线缓存）
    roots.append(r"D:\diff\hf")
    hf_home = os.environ.get("HF_HOME")
    if hf_home:
        roots.append(hf_home)
        roots.append(os.path.join(hf_home, "hub"))
    for user_home in (os.path.expanduser("~"), os.environ.get("USERPROFILE", "")):
        if user_home:
            roots.append(os.path.join(user_home, ".cache", "huggingface", "hub"))
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        roots.append(os.path.join(local_app, "huggingface", "hub"))
    seen = set()
    out = []
    for p in roots:
        p = os.path.abspath(p) if p else ""
        if p and p not in seen:
            seen.add(p)
            out.append(p)
    return out


def resolve_model_dir(explicit=""):
    for root in _model_search_roots(explicit):
        found = _search_hf_root(root)
        if found:
            return found
    return ""


def _get_model(explicit=""):
    global _MODEL, _MODEL_PATH
    model_dir = resolve_model_dir(explicit)
    if not model_dir:
        raise VoiceError(
            "未找到本地语音识别模型（faster-whisper-small）。"
            "请将模型放到程序目录 models\\faster-whisper-small，"
            "或在 config.json 的 voice_input.model_dir 指定模型目录。"
        )
    with _MODEL_LOCK:
        if _MODEL is not None and _MODEL_PATH == model_dir:
            return _MODEL
        try:
            from faster_whisper import WhisperModel
        except Exception as exc:
            raise VoiceError("加载语音识别组件失败：%s" % exc)
        try:
            threads = max(2, min(8, os.cpu_count() or 4))
            model = WhisperModel(
                model_dir,
                device="cpu",
                compute_type="int8",
                cpu_threads=threads,
                local_files_only=True,
            )
        except Exception as exc:
            raise VoiceError("加载本地语音模型失败：%s" % exc)
        _MODEL = model
        _MODEL_PATH = model_dir
        return _MODEL


def _prepare_audio(audio, sample_rate):
    import numpy as np
    if audio is None:
        return None, None, "没有录到音频，请重试"
    arr = np.asarray(audio, dtype=np.float32).reshape(-1)
    if arr.size == 0:
        return None, None, "没有录到音频，请重试"
    if int(sample_rate or 0) != SAMPLE_RATE:
        arr = _resample(arr, sample_rate, SAMPLE_RATE)
    peak = float(np.max(np.abs(arr)))
    rms = float(np.sqrt(np.mean(arr * arr)))
    if peak < 0.004 or rms < 0.0008:
        return None, None, "没有检测到声音，请靠近麦克风再试一次"
    # 掐掉首尾静音，降低 Whisper 在静音段产生幻觉的概率
    idx = np.where(np.abs(arr) > max(0.003, peak * 0.03))[0]
    if idx.size:
        pad = int(0.15 * SAMPLE_RATE)
        start = max(0, int(idx[0]) - pad)
        end = min(len(arr), int(idx[-1]) + pad + 1)
        arr = arr[start:end]
    peak2 = float(np.max(np.abs(arr))) if arr.size else 0.0
    if peak2 > 0:
        arr = arr * (0.85 / peak2)
    return np.ascontiguousarray(arr, dtype=np.float32), SAMPLE_RATE, None


def _clean_text(text):
    text = str(text or "").strip()
    text = text.replace("\r", " ").replace("\n", " ")
    while "  " in text:
        text = text.replace("  ", " ")
    # 中文之间的半角逗号改为全角，其他标点保持原样
    text = re.sub(r"(?<=[\u4e00-\u9fff])\s*,\s*(?=[\u4e00-\u9fff])", "，", text)
    return text.strip()


def transcribe_array(audio, sample_rate=SAMPLE_RATE, language="", model_dir="",
                     initial_prompt=""):
    """把一维 float32 PCM 音频转成文字，返回不会抛异常的结果字典。"""
    started = time.time()
    arr, _, err = _prepare_audio(audio, sample_rate)
    if err:
        return {"ok": False, "error": err}
    try:
        model = _get_model(model_dir)
    except VoiceError as exc:
        return {"ok": False, "error": str(exc)}
    except Exception as exc:
        return {"ok": False, "error": "加载本地语音模型失败：%s" % exc}
    lang = str(language or "").strip().lower()
    if lang in ("", "auto", "detect"):
        lang = None
        prompt = str(initial_prompt or "").strip()
    elif lang.startswith("zh"):
        lang = "zh"
        prompt = str(initial_prompt or DEFAULT_INITIAL_PROMPT).strip()
    else:
        prompt = str(initial_prompt or "").strip()
    try:
        with _TRANSCRIBE_LOCK:
            segments, info = model.transcribe(
                arr,
                language=lang,
                beam_size=2,
                best_of=1,
                temperature=0.0,
                condition_on_previous_text=False,
                vad_filter=False,
                without_timestamps=True,
                initial_prompt=prompt or None,
            )
            text = "".join((seg.text or "") for seg in segments)
    except Exception as exc:
        return {"ok": False, "error": "语音识别失败：%s" % exc}
    text = _clean_text(text)
    if not text:
        return {"ok": False, "error": "没有识别到文字，请靠近麦克风重试"}
    return {
        "ok": True,
        "text": text,
        "language": getattr(info, "language", lang or "") or (lang or ""),
        "duration": round(len(arr) / float(SAMPLE_RATE), 2),
        "elapsed": round(time.time() - started, 2),
    }


def transcribe_file(path, language="", model_dir="", initial_prompt=""):
    """读取 wav 文件并转写（供测试/本地诊断使用）。"""
    import wave
    import numpy as np
    try:
        with wave.open(path, "rb") as wf:
            channels = wf.getnchannels()
            width = wf.getsampwidth()
            rate = wf.getframerate()
            raw = wf.readframes(wf.getnframes())
        if width == 2:
            data = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
        elif width == 1:
            data = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
        else:
            return {"ok": False, "error": "不支持的 wav 位深：%s" % width}
        if channels > 1:
            data = data.reshape(-1, channels).mean(axis=1)
        return transcribe_array(data, rate, language=language, model_dir=model_dir,
                                initial_prompt=initial_prompt)
    except Exception as exc:
        return {"ok": False, "error": "读取音频文件失败：%s" % exc}


def start_recording():
    try:
        return _RECORDER.start()
    except Exception as exc:
        return {"ok": False, "error": "启动录音失败：%s" % exc}


def cancel_recording():
    try:
        _RECORDER.stop(cancel=True)
        return {"ok": True}
    except Exception as exc:
        return {"ok": False, "error": "取消录音失败：%s" % exc}


def stop_and_transcribe(language="zh", model_dir="", initial_prompt=""):
    try:
        audio, rate, err = _RECORDER.stop(cancel=False)
        if err:
            return {"ok": False, "error": err}
        return transcribe_array(audio, rate, language=language, model_dir=model_dir,
                                initial_prompt=initial_prompt)
    except Exception as exc:
        return {"ok": False, "error": "语音输入失败：%s" % exc}


def is_recording():
    return _RECORDER.is_recording()