import math
import operator
import subprocess
import sys
from array import array
from functools import lru_cache

from composition import layer_path, read_manifest
from library import find_ffmpeg, stamp


STEP = 0.01                 # analysis hop: one envelope value per 10 ms
RATE = round(1 / STEP)
MAX_ANALYSIS = 1800
TEMPO_WINDOW = 300          # seconds of onset envelope used for the coarse tempo search
MIN_BPM, MAX_BPM = 50, 220
PRIOR_BPM, PRIOR_OCTAVES = 115, 1.0
ONSET_LAG = 0.012
# Band energies (mean square, 100 Hz): full band for the waveform, then kick / snare-vocal / hi-hat bands.
FORMAT = "aformat=sample_fmts=fltp:sample_rates=22050:channel_layouts=mono"
BANDS = ("lowpass=f=160,lowpass=f=160", "highpass=f=200,lowpass=f=3000", "highpass=f=5000")


@lru_cache(maxsize=12)
def _source_envelope(path, version, start, length):
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise ValueError("生成波形和识别节拍需要 FFmpeg。")
    split = "".join(f"[s{i}]" for i in range(len(BANDS) + 1))
    graph = (f"[0:a:0]aformat=sample_fmts=fltp:channel_layouts=mono,aresample=22050,asplit={len(BANDS) + 1}{split};"
             + f"[s0]{FORMAT}[b];"
             + "".join(f"[s{i + 1}]{band},{FORMAT}[b{i}];" for i, band in enumerate(BANDS))
             + "[b]" + "".join(f"[b{i}]" for i in range(len(BANDS)))
             + f"amerge=inputs={len(BANDS) + 1},"
             + "aeval=" + "|".join(f"val({i})*val({i})" for i in range(len(BANDS) + 1)) + ":c=same,"
             + f"aresample={RATE}[out]")
    args = [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error",
            "-protocol_whitelist", "file,pipe", "-ss", str(start), "-i", str(path),
            "-t", str(length), "-filter_complex", graph, "-map", "[out]",
            "-c:a", "pcm_f32le", "-f", "f32le", "pipe:1"]
    try:
        process = subprocess.run(args, capture_output=True, timeout=120,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired as error:
        raise ValueError("音频分析超过 120 秒，请缩短待分析片段。") from error
    if process.returncode or not process.stdout:
        raise ValueError("无法从此素材读取音轨。")
    samples = array("f")
    samples.frombytes(process.stdout[:len(process.stdout) // 4 * 4])
    if sys.byteorder != "little":
        samples.byteswap()
    channels = len(BANDS) + 1
    tracks = [[max(0.0, value) for value in samples[index::channels]] for index in range(channels)]
    count = min(len(track) for track in tracks)
    # Mean-square energy -> peak-like amplitude for the waveform display.
    peaks = tuple(min(1.0, math.sqrt(value * 2)) for value in tracks[0][:count])
    return peaks, tuple(tuple(track[:count]) for track in tracks[1:])


def _timeline_envelope(layer, analysis_length, period, repeats, peaks, bands):
    """Map source-time envelopes onto timeline time (loops, speed, volume and fades)."""
    fade_in, fade_out = layer.get("fadeIn", 0), layer.get("fadeOut", 0)
    envelope_length = layer.get("envelopeLength", layer["end"] - layer["start"])
    envelope_offset = layer.get("envelopeOffset", 0)
    phase = layer.get("loopPhase", 0)
    rate = layer["rate"]
    p_out, b_out = [], [[] for _ in bands]
    size = len(peaks)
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
        inside = source < size
        p_out.append(peaks[source] * gain if inside else 0.0)
        energy_gain = gain * gain
        for band, output in zip(bands, b_out):
            output.append(band[source] * energy_gain if inside else 0.0)
    return p_out, b_out


def _moving_average(values, radius):
    total = [0.0]
    for value in values:
        total.append(total[-1] + value)
    size = len(values)
    return [(total[min(size, i + radius + 1)] - total[max(0, i - radius)]) / (min(size, i + radius + 1) - max(0, i - radius))
            for i in range(size)]


def _onsets(bands, weights):
    """Log-energy rise per band, weighted and summed, with the slow trend removed."""
    size = len(bands[0])
    combined = [0.0] * size
    for band, weight in zip(bands, weights):
        if not weight:
            continue
        loudest = max(band) if band else 0
        if loudest <= 1e-9:
            continue
        scale = 1000 / loudest
        level = [math.log1p(value * scale) for value in band]
        for i in range(2, size):
            rise = level[i] - min(level[i - 1], level[i - 2])
            if rise > 0:
                combined[i] += rise * weight
    trend = _moving_average(combined, 25)
    return [max(0.0, value - average) for value, average in zip(combined, trend)]


def _peaks(envelope, minimum_gap=8):
    """Local maxima of the onset envelope above an adaptive threshold: (index, strength)."""
    if not envelope:
        return []
    ordered = sorted(envelope)
    floor = max(1e-6, ordered[int(len(ordered) * 0.6)] * 1.5, ordered[-1] * 0.05)
    hits = []
    for i in range(1, len(envelope) - 1):
        value = envelope[i]
        if value < floor or value < envelope[i - 1] or value < envelope[i + 1]:
            continue
        if hits and i - hits[-1][0] < minimum_gap:
            if value > hits[-1][1]:
                hits[-1] = (i, value)
            continue
        hits.append((i, value))
    return hits


def _prior(bpm):
    return math.exp(-0.5 * (math.log2(bpm / PRIOR_BPM) / PRIOR_OCTAVES) ** 2)


def _coarse_tempo(envelope):
    data = envelope[:TEMPO_WINDOW * RATE]
    size = len(data)
    shortest, longest = math.floor(60 * RATE / MAX_BPM), math.ceil(60 * RATE / MIN_BPM)
    if size < longest * 3:
        return None, 0
    mean = sum(data) / size
    centered = [value - mean for value in data]
    energy = sum(map(operator.mul, centered, centered)) / size
    if energy <= 0:
        return None, 0
    correlation = {}
    for lag in range(shortest - 1, min(longest * 2, size // 2) + 2):
        correlation[lag] = sum(map(operator.mul, centered[:-lag], centered[lag:])) / (size - lag) / energy
    best = None
    for lag in range(shortest, longest + 1):
        value = correlation[lag]
        if value <= 0 or value < correlation[lag - 1] or value < correlation[lag + 1]:
            continue
        # A real beat period also repeats at twice the lag; weigh by a tempo prior centred on common song tempos.
        support = value + 0.5 * max(0.0, correlation.get(2 * lag, 0.0))
        left, right = correlation[lag - 1], correlation[lag + 1]
        curve = left - 2 * value + right
        exact = lag + (0.5 * (left - right) / curve if curve < 0 else 0)
        bpm = 60 * RATE / exact
        score = support * _prior(bpm)
        if best is None or score > best[0]:
            best = score, bpm, value
    if best is None:
        return None, 0
    return best[1], best[2]


def _agreement(weights, bpm):
    frequency = math.tau * bpm / 60
    x = sum(weight * math.cos(at * frequency) for at, weight in weights)
    y = sum(weight * math.sin(at * frequency) for at, weight in weights)
    return math.hypot(x, y), math.atan2(y, x) / frequency


def _find_beats(bands):
    """Estimate (bpm, first beat seconds, confidence) from band energies sampled every STEP seconds."""
    if not bands or len(bands[0]) < 6 * RATE or max(max(band) for band in bands) < 1e-8:
        return None, None, 0
    tempo_curve = _onsets(bands, (1.0, 0.8, 0.5))
    beat_curve = _onsets(bands, (1.0, 0.6, 0.15))   # kick and snare decide where the beat falls
    coarse, strength = _coarse_tempo(tempo_curve)
    if coarse is None or strength < 0.05:
        return None, None, 0
    hits = _peaks(tempo_curve)
    if len(hits) < 8:
        return None, None, 0
    loudest = max(value for _, value in hits)
    weights = [(index * STEP, min(1.0, value / loudest)) for index, value in hits]
    total = sum(weight for _, weight in weights)
    # Fine search around the coarse tempo by phase agreement of the onset peaks.
    best = None
    for step in range(-60, 61):
        bpm = coarse * (1 + step * 0.0005)
        resultant, _ = _agreement(weights, bpm)
        if best is None or resultant > best[0]:
            best = resultant, bpm
    period = 60 / best[1]
    # Choose the beat phase from kick/snare onsets (hi-hats often sit on the off-beat).
    beat_hits = _peaks(beat_curve) or hits
    loudest = max(value for _, value in beat_hits)
    beat_weights = [(index * STEP, min(1.0, value / loudest)) for index, value in beat_hits]
    phase_scores = []
    for tick in range(int(period / 0.005)):
        phase = tick * 0.005
        score = 0.0
        for at, weight in beat_weights:
            distance = abs((at - phase + period / 2) % period - period / 2)
            if distance < 0.035:
                score += weight * (1 - distance / 0.035)
        phase_scores.append((score, phase))
    phase = max(phase_scores)[1]
    # Least-squares refinement on peaks close to the grid.
    aligned = [(round((at - phase) / period), at, weight) for at, weight in weights
               if abs(at - phase - round((at - phase) / period) * period) <= 0.05]
    if len(aligned) >= 8:
        normalizer = sum(weight for _, _, weight in aligned)
        center_beat = sum(index * weight for index, _, weight in aligned) / normalizer
        center_time = sum(at * weight for _, at, weight in aligned) / normalizer
        variance = sum((index - center_beat) ** 2 * weight for index, _, weight in aligned)
        if variance:
            refined = sum((index - center_beat) * (at - center_time) * weight
                          for index, at, weight in aligned) / variance
            if abs(refined - period) < period * 0.01:
                period = refined
                phase = center_time - center_beat * period
    # The smoothed energy rise peaks slightly after the true attack; measured lag on drums and full mixes ≈ 12 ms.
    phase = (phase - ONSET_LAG) % period
    confidence = sum(weight for _, _, weight in aligned) / total if total else 0
    if confidence < 0.25:
        return None, None, 0
    return round(60 / period, 3), round(phase, 6), confidence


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
    source_peaks, bands = _source_envelope(file, stamp(file), layer["in"], required * layer["rate"])
    loudest = max(source_peaks, default=0)
    peaks, bands = _timeline_envelope(layer, analysis_length, period, repeats, source_peaks, bands)
    if loudest > 0:   # draw relative to the source's loudest moment; clip volume and fades still show
        peaks = [min(1.0, value * 0.95 / loudest) for value in peaks]
    bpm, phase, confidence = _find_beats(bands)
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
