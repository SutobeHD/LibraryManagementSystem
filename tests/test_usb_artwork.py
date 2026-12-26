"""Cover art for the USB stick, with the real Pillow (B8, 0.1 core-loop test).

Pillow was neither in requirements.txt nor in backend.spec, so every export logged
"Pillow not installed" and PIONEER/Artwork stayed empty.
"""

from __future__ import annotations

import io
from pathlib import Path

import pytest

from app import usb_artwork

Image = pytest.importorskip("PIL.Image")

ROOT = Path(__file__).resolve().parents[1]


def _png_with_alpha(size: tuple[int, int]) -> bytes:
    img = Image.new("RGBA", size, (200, 30, 30, 0))
    for x in range(size[0] // 4, size[0] // 2):
        for y in range(size[1] // 4, size[1] // 2):
            img.putpixel((x, y), (10, 200, 10, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _decode(data: bytes):
    return Image.open(io.BytesIO(data))


@pytest.mark.parametrize(
    ("size", "quality"),
    [
        (usb_artwork.SMALL_SIZE, usb_artwork.JPEG_QUALITY_SMALL),
        (usb_artwork.MEDIUM_SIZE, usb_artwork.JPEG_QUALITY_MEDIUM),
    ],
)
def test_resize_turns_any_image_into_a_bounded_rgb_jpeg(size, quality) -> None:
    out = usb_artwork._resize_to_jpeg(_png_with_alpha((1200, 900)), size, quality)

    assert out is not None
    img = _decode(out)
    assert img.format == "JPEG"
    assert img.mode == "RGB"
    assert img.width <= size[0] and img.height <= size[1]
    assert max(img.size) == max(size)  # aspect kept, longest side fills the box


def test_transparent_pixels_become_white_not_black() -> None:
    out = usb_artwork._resize_to_jpeg(_png_with_alpha((400, 400)), (80, 80), 90)
    corner = _decode(out).getpixel((2, 2))
    assert all(channel > 240 for channel in corner)


def test_garbage_bytes_are_refused_without_raising() -> None:
    assert usb_artwork._resize_to_jpeg(b"not an image", (80, 80), 80) is None


def test_write_artwork_pair_writes_both_cdj_variants(tmp_path: Path) -> None:
    album = tmp_path / "music" / "Album"
    album.mkdir(parents=True)
    audio = album / "track.mp3"
    audio.write_bytes(b"\xff\xfb" + b"\0" * 64)  # no embedded art: cover.jpg is used
    cover = io.BytesIO()
    Image.new("RGB", (700, 700), (20, 40, 160)).save(cover, format="JPEG")
    (album / "cover.jpg").write_bytes(cover.getvalue())
    pioneer = tmp_path / "stick" / "PIONEER"

    result = usb_artwork.write_artwork_pair(audio, 1, pioneer)

    assert result is not None
    small, medium = result
    bucket = pioneer / "Artwork" / "00001"  # F: reference: /PIONEER/Artwork/00001/a1.jpg
    assert (small, medium) == (bucket / "a1.jpg", bucket / "a1_m.jpg")
    assert _decode(small.read_bytes()).size == usb_artwork.SMALL_SIZE
    assert _decode(medium.read_bytes()).size == usb_artwork.MEDIUM_SIZE
    # Rekordbox writes each variant twice, as a* and b*, with the same bytes.
    assert (bucket / "b1.jpg").read_bytes() == small.read_bytes()
    assert (bucket / "b1_m.jpg").read_bytes() == medium.read_bytes()
    assert sorted(p.name for p in album.iterdir()) == ["cover.jpg", "track.mp3"]


@pytest.mark.parametrize(
    ("image_id", "folder"), [(1, "00001"), (19, "00001"), (20, "00002"), (61, "00004")]
)
def test_artwork_folders_hold_twenty_images_from_00001(image_id: int, folder: str) -> None:
    assert usb_artwork._bucket_for(image_id) == folder
    assert usb_artwork.usb_relative_path(image_id) == f"/PIONEER/Artwork/{folder}/a{image_id}.jpg"


def test_pillow_is_pinned_and_bundled() -> None:
    reqs = (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
    pins = [line.strip() for line in reqs if line.strip().lower().startswith("pillow")]
    assert pins == ["Pillow==13.0.0"]
    spec = (ROOT / "backend.spec").read_text(encoding="utf-8")
    assert "_installed('PIL')" in spec  # the build refuses to run without Pillow


# ---------------------------------------------------------------------------
# Source order: library cover (master.db ImagePath) -> embedded -> sidecar
# ---------------------------------------------------------------------------

RED, GREEN, BLUE = (220, 20, 20), (20, 200, 20), (20, 20, 220)


def _jpeg(color: tuple[int, int, int]) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (300, 300), color).save(buf, format="JPEG")
    return buf.getvalue()


def _color(path: Path) -> tuple[int, int, int]:
    img = _decode(path.read_bytes()).convert("RGB")
    return img.getpixel((img.width // 2, img.height // 2))


def _close(a, b, tol: int = 40) -> bool:
    return all(abs(x - y) <= tol for x, y in zip(a, b, strict=True))


@pytest.fixture
def three_covers(tmp_path: Path) -> tuple[Path, Path]:
    """An MP3 with an embedded GREEN cover, a BLUE cover.jpg, a RED library cover."""
    from mutagen.id3 import APIC, ID3

    album = tmp_path / "music" / "Album"
    album.mkdir(parents=True)
    audio = album / "track.mp3"
    audio.write_bytes(b"\xff\xfb" + b"\0" * 64)
    tags = ID3()
    tags.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="", data=_jpeg(GREEN)))
    tags.save(str(audio))
    (album / "cover.jpg").write_bytes(_jpeg(BLUE))
    library = tmp_path / "share" / "artwork.jpg"
    library.parent.mkdir()
    library.write_bytes(_jpeg(RED))
    return audio, library


def test_the_library_cover_wins(three_covers, tmp_path: Path) -> None:
    audio, library = three_covers
    pioneer = tmp_path / "stick" / "PIONEER"

    small, medium = usb_artwork.write_artwork_pair(audio, 1, pioneer, library_image=library)

    assert _close(_color(small), RED) and _close(_color(medium), RED)
    assert usb_artwork.get_artwork_bytes(audio, library) == library.read_bytes()


def test_without_a_library_cover_embedded_then_sidecar(three_covers, tmp_path: Path) -> None:
    audio, _library = three_covers
    pioneer = tmp_path / "stick" / "PIONEER"

    small, _medium = usb_artwork.write_artwork_pair(audio, 1, pioneer)
    assert _close(_color(small), GREEN)

    plain = audio.with_name("plain.mp3")
    plain.write_bytes(b"\xff\xfb" + b"\0" * 64)
    small, _medium = usb_artwork.write_artwork_pair(plain, 2, pioneer)
    assert _close(_color(small), BLUE)


def test_an_undecodable_library_cover_falls_through(three_covers, tmp_path: Path) -> None:
    audio, library = three_covers
    library.write_bytes(b"not a jpeg")
    pioneer = tmp_path / "stick" / "PIONEER"
    manifest: dict[str, str] = {}

    small, _medium = usb_artwork.write_artwork_pair(
        audio, 1, pioneer, manifest, library_image=library
    )

    assert _close(_color(small), GREEN)
    embedded = usb_artwork._extract_embedded(audio)
    assert embedded and manifest == {"1": usb_artwork.source_digest(embedded)}


def test_a_matching_library_cover_is_not_reencoded(
    three_covers, tmp_path: Path, monkeypatch
) -> None:
    audio, library = three_covers
    pioneer = tmp_path / "stick" / "PIONEER"
    manifest: dict[str, str] = {}
    usb_artwork.write_artwork_pair(audio, 1, pioneer, manifest, library_image=library)

    def boom(*_a, **_k):
        raise AssertionError("unchanged library cover re-read from the audio file or re-encoded")

    monkeypatch.setattr(usb_artwork, "_resize_to_jpeg", boom)
    monkeypatch.setattr(usb_artwork, "_extract_embedded", boom)
    monkeypatch.setattr(usb_artwork, "_extract_sidecar", boom)

    assert usb_artwork.write_artwork_pair(audio, 1, pioneer, manifest, library_image=library)


def test_embedded_cover_of_a_wav_is_found(tmp_path: Path) -> None:
    """The cover sits in the ID3 chunk inside the RIFF file (AIFF: same reader)."""
    import wave

    from app import audio_tags

    path = tmp_path / "a.wav"
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(44100)
        w.writeframes(bytes(2 * 4410))
    assert usb_artwork._extract_embedded(path) is None
    assert audio_tags.write_tags(path, {}, artwork=b"\xff\xd8cover", backup=False)
    assert usb_artwork._extract_embedded(path) == b"\xff\xd8cover"
