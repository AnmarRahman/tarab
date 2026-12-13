"""Create a sample music folder that mimics the Spotify Downloader layout.

    python tools/make_sample.py <output_dir>

Needs ffmpeg on PATH (only to synthesise short tones). Produces
<output_dir>/MUSIC/MUSIC PLAYLISTS FULL/<playlist>/*.m4a|*.mp3 with overlapping songs,
Arabic names, an untagged duplicate, a live version that must NOT match, a '%' in a file name,
a cover.jpg in one folder and old .m3u files (UTF-8 and cp1256).
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile

from mutagen.id3 import APIC, COMM, ID3, TALB, TIT2, TPE1, TPE2, TRCK, TSRC, ID3NoHeaderError
from mutagen.mp4 import MP4, MP4Cover, MP4FreeForm

# (key, artist, title, album, seconds, isrc, spotify_id)
SONGS = {
    "s1": ("The Example Band", "Open Road", "Highways", 6.0, "USXXX2400001", "1A2b3C4d5E6f7G8h9I0jK1"),
    "s2": ("Nova Lights", "Midnight Drive (feat. Kay)", "Neon", 7.0, "USXXX2400002", "2A2b3C4d5E6f7G8h9I0jK2"),
    "s3": ("محمد وردي", "الود", "أغاني خالدة", 8.0, "SDXXX2400003", ""),
    "s4": ("سيد خليفة", "المامبو السوداني", "سحر السودان", 9.0, "", ""),
    "s5": ("Quiet Fields", "Slow Morning", "Calm", 10.0, "", ""),
    "s6": ("Quiet Fields", "Slow Morning", "Live at Home", 21.0, "", ""),   # live: different length
    "s7": ("Percent Crew", "100% Pure", "Numbers", 5.0, "", ""),
    "s8": ("عائشة الفلاتية", "يا حبيبي", "سحر السودان", 6.5, "", ""),
}

# playlist folder -> list of (song key, format, variant)
#   variant: "a" = first rendering, "copy" = byte-identical copy of the "a" file, "re" = re-encoded
PLAYLISTS = {
    "Road Trip": [("s1", "m4a", "a"), ("s2", "m4a", "a"), ("s3", "m4a", "a"), ("s7", "m4a", "a")],
    "Chill": [("s2", "m4a", "copy"), ("s5", "m4a", "a"), ("s6", "m4a", "a"), ("s1", "mp3", "re")],
    "سحر السودان": [("s4", "m4a", "a"), ("s8", "mp3", "a"), ("s3", "m4a", "copy")],
    "Gym Mix": [("s1", "m4a", "copy"), ("s4", "mp3", "re"), ("s5", "mp3", "re"), ("s7", "m4a", "copy")],
    "Untagged": [],  # filled below with tag-less files
}

FREQ = {k: 300 + 70 * i for i, k in enumerate(SONGS)}


def ffmpeg(args):
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args], check=True)


def make_cover(path: str, color: str):
    ffmpeg(["-f", "lavfi", "-i", f"color=c={color}:s=300x300", "-frames:v", "1", path])


def render(key: str, fmt: str, out: str, bitrate: str):
    _, _, _, secs, _, _ = SONGS[key]
    tmp = os.path.join(tempfile.gettempdir(), f"mk_{key}.{fmt}")
    codec = ["-c:a", "aac"] if fmt == "m4a" else ["-c:a", "libmp3lame"]
    ffmpeg(["-f", "lavfi", "-i", f"sine=frequency={FREQ[key]}:duration={secs}", *codec, "-b:a", bitrate, tmp])
    shutil.move(tmp, out)


def tag(path: str, key: str, cover: bytes | None, track_no: int):
    artist, title, album, _, isrc, sp = SONGS[key]
    if path.endswith(".m4a"):
        f = MP4(path)
        f["\xa9ART"] = artist
        f["\xa9nam"] = title
        f["\xa9alb"] = album
        f["aART"] = artist
        f["trkn"] = [(track_no, 0)]
        if isrc:
            f["----:com.apple.iTunes:ISRC"] = [MP4FreeForm(isrc.encode())]
        if sp:
            f["\xa9cmt"] = f"https://open.spotify.com/track/{sp}"
        if cover:
            f["covr"] = [MP4Cover(cover, imageformat=MP4Cover.FORMAT_JPEG)]
        f.save()
    else:
        try:
            f = ID3(path)
        except ID3NoHeaderError:
            f = ID3()
        f.add(TPE1(encoding=3, text=artist))
        f.add(TIT2(encoding=3, text=title))
        f.add(TALB(encoding=3, text=album))
        f.add(TPE2(encoding=3, text=artist))
        f.add(TRCK(encoding=3, text=str(track_no)))
        if isrc:
            f.add(TSRC(encoding=3, text=isrc))
        if sp:
            f.add(COMM(encoding=3, lang="eng", desc="", text=f"https://open.spotify.com/track/{sp}"))
        if cover:
            f.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="Cover", data=cover))
        f.save(path, v2_version=3)


def main(out_dir: str):
    music = os.path.join(out_dir, "MUSIC")
    full = os.path.join(music, "MUSIC PLAYLISTS FULL")
    if os.path.exists(music):
        shutil.rmtree(music)
    os.makedirs(full)
    cover_path = os.path.join(tempfile.gettempdir(), "mk_cover.jpg")
    make_cover(cover_path, "teal")
    cover = open(cover_path, "rb").read()

    first: dict[tuple[str, str], str] = {}
    m3u_entries: dict[str, list[str]] = {}
    for pl, items in PLAYLISTS.items():
        d = os.path.join(full, pl)
        os.makedirs(d)
        m3u_entries[pl] = []
        for n, (key, fmt, variant) in enumerate(items, 1):
            artist, title, *_ = SONGS[key]
            extra = " (Live at Home)" if key == "s6" else ""   # same tags, different file name and length
            name = f"{artist} - {title}{extra}.{fmt}".replace("/", "_")
            dst = os.path.join(d, name)
            if variant == "copy" and (key, fmt) in first:
                shutil.copy2(first[(key, fmt)], dst)
            else:
                render(key, fmt, dst, "256k" if variant == "a" else "128k")
                tag(dst, key, cover if variant == "a" else None, n)
                first.setdefault((key, fmt), dst)
            m3u_entries[pl].append(os.path.join(pl, name))

    # untagged duplicates: same file name in two folders, no tags at all
    for pl in ("Untagged", "Chill"):
        dst = os.path.join(full, pl, "Unknown Artist - Field Recording.mp3")
        tmp = os.path.join(tempfile.gettempdir(), "mk_untagged.mp3")
        ffmpeg(["-f", "lavfi", "-i", "sine=frequency=1000:duration=4", "-c:a", "libmp3lame",
                "-b:a", "128k" if pl == "Untagged" else "192k", "-map_metadata", "-1", tmp])
        shutil.move(tmp, dst)
        m3u_entries[pl].append(os.path.join(pl, os.path.basename(dst)))

    # a cover image inside one playlist folder
    make_cover(os.path.join(full, "Road Trip", "cover.jpg"), "orange")

    # old .m3u files next to the folders, like the downloader writes them (reverse order to test ordering)
    for pl, entries in m3u_entries.items():
        if pl == "Untagged":
            continue
        enc = "cp1256" if pl == "سحر السودان" else "utf-8"
        with open(os.path.join(full, f"{pl}.m3u"), "w", encoding=enc, newline="\r\n") as f:
            f.write("#EXTM3U\n")
            for e in reversed(entries):
                f.write(e + "\n")
    print("sample library at", music)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "sample")
