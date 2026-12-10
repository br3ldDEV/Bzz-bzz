import collections
import math
import queue
import threading
import time

import numpy as np
import sounddevice as sd

SR = 48000
BLOCK = 480
DB_MIN, DB_MAX = -100.0, 0.0

try:
    from scipy.signal import lfilter as _scipy_lfilter
except Exception:
    _scipy_lfilter = None


def rms_db(x):
    return float(20.0 * np.log10(np.sqrt(np.mean(x * x)) + 1e-9))


class FloatRingBuffer:
    """Pre-allocated single-producer / single-consumer float32 ring buffer.

    Avoids heap allocations inside the real-time PortAudio callback.
    """

    def __init__(self, capacity):
        self._buf = np.zeros(capacity, dtype=np.float32)
        self._cap = capacity
        self._r = 0
        self._w = 0
        self._size = 0
        self._lock = threading.Lock()

    @property
    def size(self):
        return self._size

    def clear(self):
        with self._lock:
            self._r = 0
            self._w = 0
            self._size = 0

    def write(self, data):
        n = len(data)
        if n == 0:
            return
        with self._lock:
            if n >= self._cap:
                data = data[-self._cap:]
                n = self._cap
                self._r = 0
                self._w = 0
                self._size = 0
            free = self._cap - self._size
            if n > free:
                drop = n - free
                self._r = (self._r + drop) % self._cap
                self._size -= drop
            first = min(n, self._cap - self._w)
            self._buf[self._w:self._w + first] = data[:first]
            rem = n - first
            if rem:
                self._buf[0:rem] = data[first:]
            self._w = (self._w + n) % self._cap
            self._size += n

    def trim_to(self, target_size):
        with self._lock:
            if self._size > target_size:
                drop = self._size - target_size
                self._r = (self._r + drop) % self._cap
                self._size = target_size

    def read_into(self, dst):
        n = len(dst)
        with self._lock:
            avail = min(n, self._size)
            if avail > 0:
                first = min(avail, self._cap - self._r)
                dst[:first] = self._buf[self._r:self._r + first]
                rem = avail - first
                if rem:
                    dst[first:avail] = self._buf[0:rem]
                self._r = (self._r + avail) % self._cap
                self._size -= avail
            if avail < n:
                dst[avail:] = 0.0
            return avail


class HighPassFilter:
    """2nd-order Butterworth high-pass filter (Direct Form II Transposed)."""

    def __init__(self, cutoff_hz=80.0, sr=SR):
        self._sr = sr
        self._cutoff = 0.0
        self._b = np.array([1.0, 0.0, 0.0], dtype=np.float64)
        self._a = np.array([1.0, 0.0, 0.0], dtype=np.float64)
        self._zi = np.zeros(2, dtype=np.float64)
        self.set_cutoff(cutoff_hz)

    def set_cutoff(self, cutoff_hz):
        cutoff_hz = float(max(20.0, min(300.0, cutoff_hz)))
        if abs(cutoff_hz - self._cutoff) < 0.1:
            return
        self._cutoff = cutoff_hz
        w0 = 2.0 * math.pi * cutoff_hz / self._sr
        cos_w0 = math.cos(w0)
        alpha = math.sin(w0) / math.sqrt(2.0)
        b0 = (1.0 + cos_w0) * 0.5
        b1 = -(1.0 + cos_w0)
        b2 = (1.0 + cos_w0) * 0.5
        a0 = 1.0 + alpha
        a1 = -2.0 * cos_w0
        a2 = 1.0 - alpha
        self._b = np.array([b0 / a0, b1 / a0, b2 / a0], dtype=np.float64)
        self._a = np.array([1.0, a1 / a0, a2 / a0], dtype=np.float64)
        self._zi[:] = 0.0

    def reset(self):
        self._zi[:] = 0.0

    def process(self, x):
        if _scipy_lfilter is not None:
            y, self._zi = _scipy_lfilter(self._b, self._a, x.astype(np.float64), zi=self._zi)
            return y.astype(np.float32)
        b0, b1, b2 = self._b
        a1, a2 = self._a[1], self._a[2]
        z1, z2 = float(self._zi[0]), float(self._zi[1])
        out = np.empty(len(x), dtype=np.float32)
        for i in range(len(x)):
            xi = float(x[i])
            yi = b0 * xi + z1
            z1 = b1 * xi - a1 * yi + z2
            z2 = b2 * xi - a2 * yi
            out[i] = yi
        self._zi[0], self._zi[1] = z1, z2
        return out


class VoiceCompressor:
    """Gentle speech compressor / auto-leveler (AGC) operating per 10ms block."""

    def __init__(self, threshold_db=-20.0, ratio=3.0, makeup_db=4.5):
        self.threshold_db = threshold_db
        self.ratio = ratio
        self.makeup_db = makeup_db
        self._env_db = -60.0
        self._gain_lin = 1.0

    def reset(self):
        self._env_db = -60.0
        self._gain_lin = 1.0

    def process(self, x, speech_active=True):
        lvl = rms_db(x)
        if speech_active:
            alpha = 0.35 if lvl > self._env_db else 0.06
            self._env_db = (1.0 - alpha) * self._env_db + alpha * lvl
        else:
            # Slowly relax toward unity during silence so noise floor isn't boosted.
            self._env_db = 0.98 * self._env_db + 0.02 * self.threshold_db

        over = self._env_db - self.threshold_db
        if over > 0.0:
            reduction_db = over * (1.0 - 1.0 / self.ratio)
        else:
            reduction_db = 0.0

        # Gentle upward leveling when speech is quiet but clearly present.
        boost_db = 0.0
        if speech_active and -42.0 < self._env_db < self.threshold_db:
            boost_db = min(self.makeup_db, (self.threshold_db - self._env_db) * 0.35)

        target_db = boost_db - reduction_db
        target_lin = float(10.0 ** (target_db / 20.0))
        target_lin = max(0.25, min(2.2, target_lin))

        g0 = self._gain_lin
        g1 = 0.7 * g0 + 0.3 * target_lin
        self._gain_lin = g1
        ramp = np.linspace(g0, g1, len(x), dtype=np.float32)
        return (x * ramp).astype(np.float32)


class RNNoiseDenoiser:
    id = "rnnoise"
    name = "RNNoise"

    def __init__(self):
        from pyrnnoise import RNNoise
        self._d = RNNoise(sample_rate=SR)
        self._out = np.zeros(0, np.float32)

        produced = 0
        for _ in range(6):
            y, _p = self.process(np.zeros(BLOCK, np.float32) + 1e-4)
            produced += len(y)
        if produced < 3 * BLOCK:
            raise RuntimeError("rnnoise returned too little audio")
        self._out = np.zeros(0, np.float32)

    def process(self, x):
        pcm = (np.clip(x, -1.0, 1.0) * 32767.0).astype(np.int16)[None, :]
        probs = []
        chunks = []
        for p, fr in self._d.denoise_chunk(pcm, partial=False):
            probs.append(float(np.mean(p)))
            chunks.append(np.asarray(fr).reshape(-1).astype(np.float32) / 32768.0)
        if chunks:
            self._out = np.concatenate([self._out] + chunks)
        n = len(x)
        if len(self._out) >= n:
            y, self._out = self._out[:n], self._out[n:]
        else:
            y = np.zeros(n, np.float32)
            y[: len(self._out)] = self._out
            self._out = self._out[:0]
        return y, (max(probs) if probs else None)


class DeepFilterDenoiser:
    """Optional neural denoiser powered by DeepFilterNet (`pip install deepfilternet`)."""

    id = "deepfilter"
    name = "DeepFilterNet"

    def __init__(self):
        import torch
        from df.enhance import enhance, init_df
        self._torch = torch
        self._enhance = enhance
        self._model, self._df_state, _ = init_df()
        self._buf = np.zeros(0, dtype=np.float32)
        self._out = np.zeros(0, dtype=np.float32)
        # Process in 40ms (1920-sample) chunks for low overhead and good quality.
        self._chunk = BLOCK * 4

    def process(self, x):
        self._buf = np.concatenate([self._buf, x])
        if len(self._buf) >= self._chunk:
            seg = self._buf[:self._chunk]
            self._buf = self._buf[self._chunk:]
            t = self._torch.from_numpy(seg).unsqueeze(0)
            y_t = self._enhance(self._model, self._df_state, t)
            y_np = y_t.squeeze(0).detach().cpu().numpy().astype(np.float32)
            self._out = np.concatenate([self._out, y_np])
        n = len(x)
        if len(self._out) >= n:
            y, self._out = self._out[:n], self._out[n:]
        else:
            y = np.zeros(n, dtype=np.float32)
            if len(self._out):
                y[:len(self._out)] = self._out
                self._out = self._out[:0]
        return y, None


class SpectralDenoiser:
    id = "spectral"
    name = "Spectral (Soft)"

    def __init__(self, strength=1.6, floor=0.25, id_override=None, name_override=None):
        if id_override:
            self.id = id_override
        if name_override:
            self.name = name_override
        n = BLOCK
        self.n = n
        self._strength = float(strength)
        self._floor = float(floor)
        self.win = np.sin(np.pi * (np.arange(2 * n) + 0.5) / (2 * n)).astype(np.float32)
        self.prev = np.zeros(n, np.float32)
        self.tail = np.zeros(n, np.float32)
        self.ps = None
        self.noise = None
        self.g = None

    def process(self, x):
        n = self.n
        frame = np.concatenate([self.prev, x]).astype(np.float32)
        self.prev = x.copy()
        spec = np.fft.rfft(frame * self.win)
        p = (spec.real ** 2 + spec.imag ** 2) + 1e-12
        if self.ps is None:
            self.ps, self.noise, self.g = p.copy(), p.copy(), np.ones_like(p)
        self.ps = 0.8 * self.ps + 0.2 * p
        self.noise = np.minimum(self.ps, self.noise * 1.002)
        g = np.clip(1.0 - self._strength * self.noise / self.ps, self._floor, 1.0)
        self.g = 0.5 * self.g + 0.5 * g
        y = np.fft.irfft(spec * self.g, 2 * n).astype(np.float32) * self.win
        out = y[:n] + self.tail
        self.tail = y[n:]
        return out, None


def _make_spectral_strong():
    return SpectralDenoiser(
        strength=2.6, floor=0.08,
        id_override="spectral_strong", name_override="Spectral (Strong)",
    )


def _module_available(mod_name):
    import importlib.util
    try:
        return importlib.util.find_spec(mod_name) is not None
    except Exception:
        return False


def available_denoisers():
    """Return list of (id, display_name, is_installed) for usable denoisers."""
    items = []
    if _module_available("pyrnnoise"):
        items.append(("rnnoise", "RNNoise (AI)", True))
    if _module_available("df"):
        items.append(("deepfilter", "DeepFilterNet (AI)", True))
    items.append(("spectral", "Spectral (Soft)", True))
    items.append(("spectral_strong", "Spectral (Strong)", True))
    return items


def make_denoiser(preferred="rnnoise"):
    factories = {
        "deepfilter": (DeepFilterDenoiser, RNNoiseDenoiser, SpectralDenoiser),
        "rnnoise": (RNNoiseDenoiser, SpectralDenoiser),
        "spectral": (SpectralDenoiser,),
        "spectral_strong": (_make_spectral_strong,),
    }.get(preferred, (RNNoiseDenoiser, SpectralDenoiser))
    errors = []
    for fn in factories:
        try:
            return fn(), ""
        except Exception as e:
            errors.append(f"{getattr(fn, '__name__', fn)}: {e}")
            continue
    return SpectralDenoiser(), "; ".join(errors)


def _hostapi():
    apis = sd.query_hostapis()
    for i, a in enumerate(apis):
        if "WASAPI" in a["name"]:
            return i
    return sd.query_devices(kind="input")["hostapi"]


def list_devices(kind):
    api = _hostapi()
    key = "max_input_channels" if kind == "input" else "max_output_channels"
    return [(i, d["name"]) for i, d in enumerate(sd.query_devices())
            if d["hostapi"] == api and d[key] > 0]


def has_virtual_cable(output_devices=None):
    outs = output_devices if output_devices is not None else list_devices("output")
    keywords = ("CABLE Input", "VB-Audio", "VoiceMeeter", "Virtual Audio")
    return any(any(k.lower() in name.lower() for k in keywords) for _, name in outs)


def default_device(kind):
    api = sd.query_hostapis(_hostapi())
    idx = api["default_input_device" if kind == "input" else "default_output_device"]
    return idx if idx is not None and idx >= 0 else None


def _extra(dev):
    try:
        info = sd.query_devices(dev)
        if "WASAPI" in sd.query_hostapis(info["hostapi"])["name"]:
            return sd.WasapiSettings(auto_convert=True)
    except Exception:
        pass
    return None


class Sink:
    PRIME_BLOCKS = 3
    MAX_BLOCKS = 10

    def __init__(self, device):
        ch = 2 if sd.query_devices(device)["max_output_channels"] >= 2 else 1
        self._ch = ch
        self._ring = FloatRingBuffer(BLOCK * (self.MAX_BLOCKS + 4))
        self._tmp = np.zeros(BLOCK, dtype=np.float32)
        self.primed = False
        self.stream = sd.OutputStream(
            samplerate=SR, device=device, channels=ch, dtype="float32",
            blocksize=BLOCK, latency=0.05, extra_settings=_extra(device),
            callback=self._cb)
        self.stream.start()

    def _cb(self, outdata, frames, _t, _status):
        if not self.primed:
            if self._ring.size >= self.PRIME_BLOCKS * BLOCK:
                self.primed = True
            else:
                outdata.fill(0.0)
                return
        if frames == len(self._tmp):
            buf = self._tmp
        else:
            buf = np.zeros(frames, dtype=np.float32)
        got = self._ring.read_into(buf)
        if got < frames:
            self.primed = False
        outdata[:] = buf[:, None]

    def push(self, block):
        self._ring.write(block)
        if self._ring.size > self.MAX_BLOCKS * BLOCK:
            self._ring.trim_to((self.PRIME_BLOCKS + 1) * BLOCK)

    def close(self):
        try:
            self.stream.stop()
            self.stream.close()
        except Exception:
            pass


class AudioPlayback:
    """Plays an in-memory float32 mono array to a selected output device."""

    def __init__(self):
        self._stream = None
        self._data = None
        self._pos = 0
        self._gain = 1.0
        self.playing = False

    def play(self, samples, device, gain=1.0):
        self.stop()
        if samples is None or len(samples) == 0 or device is None:
            return False
        self._data = np.asarray(samples, dtype=np.float32).reshape(-1)
        self._pos = 0
        self._gain = float(gain)
        ch = 2 if sd.query_devices(device)["max_output_channels"] >= 2 else 1
        self.playing = True
        self._stream = sd.OutputStream(
            samplerate=SR, device=device, channels=ch, dtype="float32",
            blocksize=BLOCK, latency=0.05, extra_settings=_extra(device),
            callback=self._cb, finished_callback=self._on_finished)
        self._stream.start()
        return True

    def _cb(self, outdata, frames, _t, _status):
        data = self._data
        if data is None or self._pos >= len(data):
            outdata.fill(0.0)
            raise sd.CallbackStop()
        end = min(self._pos + frames, len(data))
        n = end - self._pos
        chunk = np.clip(data[self._pos:end] * self._gain, -1.0, 1.0)
        outdata[:n] = chunk[:, None]
        if n < frames:
            outdata[n:] = 0.0
            self._pos = end
            raise sd.CallbackStop()
        self._pos = end

    def _on_finished(self):
        self.playing = False

    def stop(self):
        self.playing = False
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None


class Engine:
    LOOKAHEAD = 3
    GATE_FLOOR = 0.03

    def __init__(self, denoiser_id="rnnoise"):
        self.mic_gain = 1.0
        self.monitor_gain = 1.0
        self.threshold_db = -50.0
        self.auto = True
        self.denoise = True
        self.denoise_mix = 1.0
        self.hpf_enabled = True
        self.hpf_cutoff = 80.0
        self.compressor_enabled = False
        self.muted = False
        self.hold_ms = 400
        self.release_ms = 200

        self.level_db = DB_MIN
        self.gate_open = False
        self.error = ""
        self.estimated_latency_ms = 0.0
        self._denoiser_lock = threading.Lock()
        self.denoiser, init_err = make_denoiser(denoiser_id)
        self.denoiser_id = getattr(self.denoiser, "id", denoiser_id)
        self.engine_name = self.denoiser.name
        if init_err and self.denoiser_id != denoiser_id:
            self.error = f"Fallback to {self.engine_name}: {init_err}"

        self._hpf = HighPassFilter(self.hpf_cutoff, SR)
        self._comp = VoiceCompressor()
        self._playback = AudioPlayback()
        self.last_raw = None
        self.last_proc = None

        self._in = None
        self._out = None
        self._mon = None
        self._in_dev = None
        self._out_dev = None
        self._mon_dev = None
        self._q = queue.Queue(maxsize=50)
        self._thread = None
        self._alive = False
        self._last_in_ts = 0.0
        self._g = 0.0
        self._hold = 0
        self._delay = collections.deque()
        self._rec = None
        self._floor = None
        self._n = 0

    def set_denoiser(self, denoiser_id):
        if self.denoiser is not None and denoiser_id == getattr(self.denoiser, "id", None):
            return self.engine_name
        new_d, err = make_denoiser(denoiser_id)
        with self._denoiser_lock:
            self.denoiser = new_d
            self.denoiser_id = getattr(new_d, "id", denoiser_id)
            self.engine_name = new_d.name
            self._floor = None
            self._n = 0
        if err and self.denoiser_id != denoiser_id:
            self.error = f"Fallback to {self.engine_name}: {err}"
        else:
            self.error = ""
        return self.engine_name

    def start(self, in_dev, out_dev, mon_dev):
        self.stop()
        self.error = ""
        self._in_dev = in_dev
        self._out_dev = out_dev
        self._mon_dev = mon_dev
        self._delay.clear()
        self._hpf.reset()
        self._comp.reset()
        self._floor = None
        self._n = 0
        try:
            if out_dev is not None:
                self._out = Sink(out_dev)
            if in_dev is None:
                raise RuntimeError("No microphone selected")
            self._alive = True
            self._last_in_ts = time.monotonic()
            self._thread = threading.Thread(target=self._worker, daemon=True)
            self._thread.start()
            self._in = sd.InputStream(
                samplerate=SR, device=in_dev, channels=1, dtype="float32",
                blocksize=BLOCK, latency="low", extra_settings=_extra(in_dev),
                callback=self._in_cb)
            self._in.start()
            in_lat = float(getattr(self._in, "latency", 0.01) or 0.01) * 1000.0
            out_lat = (Sink.PRIME_BLOCKS * BLOCK / SR) * 1000.0
            look_lat = (self.LOOKAHEAD * BLOCK / SR) * 1000.0
            self.estimated_latency_ms = in_lat + out_lat + look_lat
            return True
        except Exception as e:
            self.error = str(e)
            self.stop()
            return False

    def is_stream_healthy(self):
        if not self._alive or self._in is None:
            return False
        if not getattr(self._in, "active", False):
            return False
        return (time.monotonic() - self._last_in_ts) < 2.5

    def stop(self):
        self._alive = False
        self._playback.stop()
        if self._in is not None:
            try:
                self._in.stop()
                self._in.close()
            except Exception:
                pass
        self._in = None
        for name in ("_out", "_mon"):
            s = getattr(self, name)
            if s is not None:
                s.close()
            setattr(self, name, None)
        self.level_db = DB_MIN
        self.gate_open = False
        self.estimated_latency_ms = 0.0

    def set_monitor(self, on):
        if on and self._mon is None and self._mon_dev is not None:
            try:
                self._mon = Sink(self._mon_dev)
            except Exception as e:
                self.error = str(e)
                return False
        if not on and self._mon is not None:
            self._mon.close()
            self._mon = None
        return True

    def _in_cb(self, indata, _frames, _t, _status):
        self._last_in_ts = time.monotonic()
        try:
            self._q.put_nowait(indata[:, 0].copy())
        except queue.Full:
            pass

    def _worker(self):
        while self._alive:
            try:
                x = self._q.get(timeout=0.1)
            except queue.Empty:
                continue
            try:
                self._process(x)
            except Exception as e:
                self.error = str(e)

    def _process(self, x):
        raw_x = np.clip(x * self.mic_gain, -1.0, 1.0).astype(np.float32)

        if self.hpf_enabled:
            self._hpf.set_cutoff(self.hpf_cutoff)
            x_clean = self._hpf.process(raw_x)
        else:
            x_clean = raw_x

        prob = None
        if self.denoise:
            with self._denoiser_lock:
                denoiser = self.denoiser
                try:
                    y_dn, prob = denoiser.process(x_clean)
                except Exception:
                    self.denoiser = SpectralDenoiser()
                    self.engine_name = self.denoiser.name
                    y_dn, prob = self.denoiser.process(x_clean)
            mix = float(max(0.0, min(1.0, self.denoise_mix)))
            y = (mix * y_dn + (1.0 - mix) * x_clean).astype(np.float32) if mix < 0.999 else y_dn
        else:
            y = x_clean

        lvl = rms_db(y)
        self.level_db = max(lvl, self.level_db - 0.8)
        self._n += 1
        if self._n > 10:
            lvl_f = max(lvl, -85.0)
            self._floor = lvl_f if self._floor is None else min(self._floor + 0.05, lvl_f)

        was_open = self.gate_open
        if self.auto:
            if prob is not None:
                voice = prob > (0.15 if was_open else 0.5)
            else:
                voice = self._floor is not None and lvl > self._floor + (6.0 if was_open else 10.0)
        else:
            voice = lvl > self.threshold_db - (4.0 if was_open else 0.0)

        hold_blocks = max(1, int(self.hold_ms / 10))
        if voice:
            self._hold = hold_blocks
        elif self._hold > 0:
            self._hold -= 1
            voice = True
        self.gate_open = voice and not self.muted

        self._delay.append((raw_x, y))
        if len(self._delay) <= self.LOOKAHEAD:
            return
        xd, yd = self._delay.popleft()

        if self.compressor_enabled:
            yd = self._comp.process(yd, speech_active=voice)

        release_step = 10.0 / max(10.0, float(self.release_ms))
        g0 = self._g
        if self.muted:
            g1 = max(0.0, g0 - max(0.2, release_step))
        elif voice:
            g1 = 1.0
        else:
            g1 = max(self.GATE_FLOOR, g0 - release_step)
        ramp = np.linspace(g0, g1, len(yd), dtype=np.float32)
        self._g = g1
        out = yd * ramp
        out = (0.95 * np.tanh(out / 0.95)).astype(np.float32)

        rec = self._rec
        if rec is not None:
            rec[0].append(xd)
            rec[1].append(out)
        if self._out is not None:
            self._out.push(out)
        mon = self._mon
        if mon is not None:
            mon.push(np.clip(out * self.monitor_gain, -1.0, 1.0))

    def rec_start(self):
        self._rec = ([], [])

    def rec_stop(self, path_raw, path_proc):
        rec, self._rec = self._rec, None
        if not rec or not rec[0]:
            return False
        import wave
        raw_arr = np.concatenate(rec[0]).astype(np.float32)
        proc_arr = np.concatenate(rec[1]).astype(np.float32)
        self.last_raw = raw_arr
        self.last_proc = proc_arr
        for arr, path in ((raw_arr, path_raw), (proc_arr, path_proc)):
            pcm = (np.clip(arr, -1.0, 1.0) * 32767.0).astype(np.int16)
            with wave.open(path, "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(SR)
                w.writeframes(pcm.tobytes())
        return True

    def play_recording(self, which, device=None):
        arr = self.last_raw if which == "raw" else self.last_proc
        dev = device if device is not None else self._mon_dev
        return self._playback.play(arr, dev, gain=self.monitor_gain)

    def stop_playback(self):
        self._playback.stop()

    @property
    def is_playing_recording(self):
        return self._playback.playing
