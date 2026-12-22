"""使用生产编码器和小文件验证帧边界。"""

import subprocess
import pytest

from taleshelf_factory.audio.assembly import FF, HIDDEN, _encoder, _finalize_info, _tag_crc, decode_count
from test_service import tone


def encoded(folder, samples):
    path = folder / "test.mp3"
    block = tone()
    pcm = (block * (1 + 2 * samples // len(block)))[: samples * 2]
    with _encoder(path) as pipe:
        pipe.write(pcm[:84])
        pipe.write(pcm[84:])
    return path


@pytest.mark.parametrize("tail", [0, 1, 17, 24, 46, 47, 48, 512, 575])
def test_encoder_preserves_final_partial_frame(tmp_path, tail):
    samples = 576 * 23 + tail
    path = encoded(tmp_path, samples)
    assert decode_count(path, lambda: None) == samples
    raw = path.read_bytes()
    tag = raw.index(b"Info")
    assert raw[tag + 4 : tag + 8] == (15).to_bytes(4, "big")
    frame = bytearray(raw[tag - 13 : tag - 13 + 288])
    stored = frame[167:169]
    frame[167:169] = bytes(2)
    assert stored == _tag_crc(frame)


def test_large_file_header_preserves_audio_and_seek(tmp_path):
    # Force the same fixed-rate frame layout without writing 4 GiB in the default suite.
    samples = 24_000 * 12 + 17
    path = encoded(tmp_path, samples)

    def decoded(from_seconds):
        return subprocess.check_output(
            [*FF, "-ss", str(from_seconds), "-i", str(path), "-f", "s16le", "pipe:1"],
            creationflags=HIDDEN,
        )

    before = path.read_bytes()
    initial = decoded(0)
    seek = decoded(8)
    with path.open("r+b") as file:
        _finalize_info(file, samples, large=True)
    after = path.read_bytes()
    tag = after.index(b"Info")
    frame = bytearray(after[tag - 13 : tag - 13 + 288])
    assert len(before) == len(after) and before[tag - 13 + 288 :] == after[tag - 13 + 288 :]
    assert frame[17:21] == (9).to_bytes(4, "big")
    stored = frame[63:65]
    frame[63:65] = bytes(2)
    assert stored == _tag_crc(frame)
    assert len(initial) == 2 * samples and decoded(0) == initial
    assert len(seek) == len(decoded(8)) == 2 * (samples - 8 * 24_000)
    assert decoded(8)[48000:] == initial[-len(seek) + 48000 :]


def test_invalid_header_and_lost_pcm_do_not_get_repaired(tmp_path):
    path = encoded(tmp_path, 24_000 * 6)
    with path.open("r+b") as file:
        with pytest.raises(ValueError, match="unexpected_mp3_padding"):
            _finalize_info(file, 24_000 * 5, large=True)
        file.seek(0)
        tag = file.read(4096).index(b"Info")
        file.seek(tag)
        file.write(b"Test")
        with pytest.raises(ValueError, match="unexpected_mp3_info"):
            _finalize_info(file, 24_000 * 6, large=True)
