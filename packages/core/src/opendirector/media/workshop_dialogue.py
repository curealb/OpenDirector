"""Detect speech on the clock of the prepared workshop clip."""

import subprocess


def speech_intervals(clip, duration):
    import webrtcvad

    sample_rate, frame_ms = 16000, 20
    frame_bytes = sample_rate * frame_ms // 1000 * 2
    decoded = subprocess.run(
        ['ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error', '-i', str(clip),
         '-map', '0:a:0?', '-vn', '-sn', '-dn', '-ac', '1', '-ar', str(sample_rate),
         '-af', 'aresample=async=1:first_pts=0', '-t', str(duration), '-f', 's16le', 'pipe:1'],
        capture_output=True, timeout=30,
    )
    if decoded.returncode and b'does not contain any stream' in decoded.stderr:
        return []
    decoded.check_returncode()
    pcm = decoded.stdout
    detector = webrtcvad.Vad(3)
    intervals = []
    for offset in range(0, len(pcm) - frame_bytes + 1, frame_bytes):
        if not detector.is_speech(pcm[offset:offset + frame_bytes], sample_rate):
            continue
        start_ms = offset // frame_bytes * frame_ms
        end_ms = start_ms + frame_ms
        if intervals and start_ms - intervals[-1][1] <= 100:
            intervals[-1][1] = end_ms
        else:
            intervals.append([start_ms, end_ms])
    return [(start / 1000, min(end / 1000, duration)) for start, end in intervals if end - start >= 180]
