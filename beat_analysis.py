import math
import shutil
import subprocess
import sys
from array import array
from functools import lru_cache
from statistics import median

from composition import layer_path, read_manifest
from library import find_ffmpeg, stamp


SAMPLE_RATE = 8000
STEP = 0.01
WINDOW_SAMPLES = int(SAMPLE_RATE * STEP)
MAX_ANALYSIS = 1800


@lru_cache(maxsize=12)
def _source_envelope(path, version, start, length):
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise ValueError("生成波形和识别节拍需要 FFmpeg。")
    args = [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error",
            "-protocol_whitelist", "file,pipe", "-ss", str(start), "-i", str(path),
            "-t", str(length), "-map", "0:a:0", "-ac", "1", "-ar", str(SAMPLE_RATE),
            "-c:a", "pcm_s16le", "-f", "s16le", "pipe:1"]
    try:
        process = subprocess.run(args, capture_output=True, timeout=75,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired as error:
        raise ValueError("音频分析超过 75 秒，请缩短待分析片段。") from error
    if process.returncode or not process.stdout:
        raise ValueError("无法从此素材读取音轨。")
    samples = array("h")
    samples.frombytes(process.stdout)
    if sys.byteorder != "little":
        samples.byteswap()
    peaks = []
    rms = []
    for offset in range(0, len(samples), WINDOW_SAMPLES):
        window = samples[offset:offset + WINDOW_SAMPLES]
        minimum, maximum = min(window), max(window)
        peaks.append(max(abs(minimum), abs(maximum)) / 32768)
        rms.append(math.sqrt(sum(sample * sample for sample in window) / len(window)) / 32768)
    return peaks, rms


def _timeline_envelope(layer, analysis_length, period, repeats, peaks, rms):
    fade_in, fade_out = layer.get("fadeIn", 0), layer.get("fadeOut", 0)
    envelope_length = layer.get("envelopeLength", layer["end"] - layer["start"])
    envelope_offset = layer.get("envelopeOffset", 0)
    phase = layer.get("loopPhase", 0)
    rate = layer["rate"]
    p_out, e_out = [], []
    for i in range(math.ceil(analysis_length / STEP)):
        elapsed = i * STEP
        local = (elapsed + phase) % period if repeats else elapsed
        source = round(local * rate / STEP)
        point = elapsed + envelope_offset
        gain = layer["volume"]
        if fade_in:
            gain *= min(1, max(0, point / fade_in))
        if fade_out:
            gain *= min(1, max(0, (envelope_length - point) / fade_out))
        p_out.append(peaks[source] * gain if source < len(peaks) else 0.0)
        e_out.append(rms[source] * gain if source < len(rms) else 0.0)
    return p_out, e_out


def _find_beats(energy):
    if len(energy) < 180 or max(energy) < 0.002:
        return None, None, 0
    # Positive change relative to the previous four 10 ms bins highlights attacks.
    attacks = [max(0, strength - sum(energy[max(0, i - 4):i]) / 4)
               for i, strength in enumerate(energy)]
    limit = max(0.0015, median(attacks) * 2.5, max(attacks) * 0.10)
    hits = []
    for index in range(len(attacks)):
        strength = attacks[index]
        if strength < limit or strength < max(attacks[max(0, index - 2):index + 3]):
            continue
        if hits and index - hits[-1][0] < 11:
            if strength > hits[-1][1]:
                hits[-1] = (index, strength)
            continue
        hits.append((index, strength))
    if len(hits) < 4:
        return None, None, 0
    # Score phase agreement instead of a fixed-lag autocorrelation. This tolerates
    # small deviations in attack time without smearing an otherwise regular tempo.
    stride = max(1, math.ceil(len(hits) / 900))
    hits = hits[::stride]
    maximum = max(value for _, value in hits)
    weights = [(bin * STEP, min(0.65, weight / maximum)) for bin, weight in hits]
    weight_sum = sum(weight for _, weight in weights)
    best = None
    for tick in range(150, 961):
        bpm = tick / 4
        frequency = math.tau * bpm / 60
        x = sum(weight * math.cos(at * frequency) for at, weight in weights)
        y = sum(weight * math.sin(at * frequency) for at, weight in weights)
        agreement = math.hypot(x, y) / weight_sum
        if agreement < 0.42:
            continue
        period = 60 / bpm
        phase = (math.atan2(y, x) / frequency) % period
        occupied = {round((at - phase) / period) for at, _ in weights
                    if abs(at - phase - round((at - phase) / period) * period) <= 0.045}
        theoretical = max(1, round((weights[-1][0] - weights[0][0]) / period) + 1)
        density = min(1, len(occupied) / theoretical * stride)
        # Prefer the shortest well-supported subdivision over its empty double-time grid.
        score = agreement * (0.42 + 0.58 * density) * (1 - 0.09 * abs(math.log2(bpm / 120)))
        if best is None or score > best[0]:
            best = score, bpm, phase, len(occupied)
    if best is None or best[0] < 0.42 or best[3] < 4:
        return None, None, 0
    score, bpm, phase, _ = best
    period = 60 / bpm
    aligned = [(round((at - phase) / period), at, weight) for at, weight in weights
               if abs(at - phase - round((at - phase) / period) * period) <= 0.055]
    normalizer = sum(weight for _, _, weight in aligned)
    center_beat = sum(index * weight for index, _, weight in aligned) / normalizer
    center_time = sum(at * weight for _, at, weight in aligned) / normalizer
    variance = sum((idx - center_beat) ** 2 * weight for idx, _, weight in aligned)
    if variance:
        refined = sum((idx - center_beat) * (at - center_time) * weight
                      for idx, at, weight in aligned) / variance
        if abs(refined - period) < period * 0.005:
            period = refined
            phase = center_time - center_beat * period
    first = phase + min(index for index, _, _ in aligned) * period
    return round(60 / period, 3), max(0.0, first), score


def analyze_audio(project, identifier):
    manifest = read_manifest(project)
    layer = next((item for item in manifest["layers"] if item["id"] == identifier), None)
    if layer is None or layer["kind"] not in ("audio", "video"):
        raise ValueError("请选择要分析的音频或视频片段。")
    length = layer["end"] - layer["start"]
    analysis_length = min(length, MAX_ANALYSIS)
    repeats = bool(layer.get("loops", 1) > 1 or layer.get("loopPhase", 0))
    period = layer.get("loopLength", length) if repeats else analysis_length
    file = layer_path(project, layer)
    required = min(period, analysis_length + layer.get("loopPhase", 0))
    if required > MAX_ANALYSIS:
        raise ValueError("循环单次素材范围过长，请先缩短片段或循环长度。")
    sampled = _source_envelope(file, stamp(file), layer["in"], required * layer["rate"])
    peaks, energy = _timeline_envelope(layer, analysis_length, period, repeats, *sampled)
    bpm, phase, confidence = _find_beats(energy)
    start = layer["start"]
    offset = round(start + phase, 6) if phase is not None else start
    markers = []
    if bpm:
        beat_length = 60 / bpm
        count = max(0, math.ceil((start + analysis_length - offset) / beat_length))
        markers = [round(offset + i * beat_length, 6) for i in range(min(count, 5000))]
    stride = max(1, math.ceil(len(peaks) / 1200))
    waveform = [round(max(peaks[i:i + stride]), 4) for i in range(0, len(peaks), stride)]
    return {"start": start, "duration": analysis_length, "window": stride * STEP, "peaks": waveform,
            "bpm": bpm, "offset": offset, "confidence": round(confidence, 3), "markers": markers,
            "truncated": analysis_length < length}
