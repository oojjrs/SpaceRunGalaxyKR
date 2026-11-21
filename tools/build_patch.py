import argparse
import base64
import hashlib
import io
import json
import re
import struct
import tempfile
import zipfile
from collections import Counter
from pathlib import Path

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

PROJECT = Path(__file__).resolve().parents[1]
FONT_DIR = PROJECT / "tools/fonts"
FONT_FILES = {
    "Rough": "DoHyeon-Regular.ttf",
    "Glow": "NanumSquareNeo-cBd.ttf",
    "Shadowed": "IBMPlexSansKR-Medium.ttf"
}
OPEN = bytes.fromhex("11 11 bb aa")
CLOSE = bytes.fromhex("22 22 bb aa")
TOKEN = re.compile(r"&[A-Za-z0-9_{}]+~|\{\d+\}")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def strings(data):
    version, zero, flags, count, repeated = struct.unpack_from("<5I", data)
    if (version, zero, flags) != (11, 0, 0) or count != repeated:
        raise ValueError("Unsupported LocalText header")
    offset = 20
    rows = []
    for _ in range(count):
        size, = struct.unpack_from("<I", data, offset)
        offset += 4
        rows.append(data[offset:offset + size].decode("utf-8"))
        offset += size
    if offset != len(data):
        raise ValueError("LocalText length mismatch")
    return rows


def translated_table(source, keys, translation):
    english = strings(source)
    translated = [json.loads(line) for line in translation.read_text("utf-8").splitlines()]
    if len(keys) != len(english) or len(translated) != len(english):
        raise ValueError(f"{translation.name}: expected {len(keys)} rows, found {len(translated)}")
    stream = io.BytesIO()
    stream.write(source[:20])
    for key, original, text in zip(keys, english, translated):
        if not isinstance(text, str) or bool(text.strip()) != bool(original.strip()):
            raise ValueError(f"{translation.name}: empty or invalid row {key}")
        if Counter(TOKEN.findall(original)) != Counter(TOKEN.findall(text)):
            raise ValueError(f"{translation.name}: substitution mismatch at {key}")
        if original.count("@") != text.count("@") or original.count("#") != text.count("#"):
            raise ValueError(f"{translation.name}: markup mismatch at {key}")
        if original.count("\n") != text.count("\n"):
            raise ValueError(f"{translation.name}: line break mismatch at {key}")
        encoded = text.encode("utf-8")
        stream.write(struct.pack("<I", len(encoded)))
        stream.write(encoded)
    return stream.getvalue(), set("".join(translated))


def descriptor(data):
    lines = data.decode("ascii").splitlines()
    glyphs = {}
    for line in lines:
        if line.startswith("char id="):
            glyph = {k: int(v) for k, v in re.findall(r"(\w+)=(-?\d+)", line)}
            glyphs[glyph["id"]] = glyph
    width, height = map(int, re.search(r"scaleW=(\d+) scaleH=(\d+)", lines[1]).groups())
    return lines, glyphs, (width, height)


def dxt_image(data, size):
    width, height, depth, encoding, stored, repeated = struct.unpack_from("<6I", data, 200)
    if (width, height) != size or (depth, encoding) != (0, 5) or stored != repeated:
        raise ValueError("Unsupported Galaxy font texture")
    return Image.frombytes("RGBA", size, data[224:224 + stored], "bcn", 3)


def compress_atlas(image):
    width, height = image.size
    blocks = np.frombuffer(image.tobytes("bcn", 3), np.uint8).copy().reshape(-1, 16)
    alpha = np.asarray(image.getchannel("A"))
    padded = np.pad(alpha, ((0, (-height) % 4), (0, (-width) % 4)), "edge")
    pixels = padded.reshape(padded.shape[0] // 4, 4, padded.shape[1] // 4, 4)
    pixels = pixels.transpose(0, 2, 1, 3).reshape(-1, 16)
    shifts = np.arange(16, dtype=np.uint64) * 3
    for start in range(0, len(pixels), 8192):
        chunk = pixels[start:start + 8192].astype(np.int32)
        low = chunk.min(axis=1)
        high = chunk.max(axis=1)
        encoded = blocks[start:start + len(chunk)]
        encoded[:, 0] = high
        encoded[:, 1] = low
        distance = high - low
        step = ((chunk - low[:, None]) * 7 + distance[:, None] // 2) // np.maximum(distance[:, None], 1)
        indices = np.where(step == 7, 0, np.where(step == 0, 1, 8 - step))
        bits = (indices.astype(np.uint64) << shifts).sum(axis=1)
        for byte in range(6):
            encoded[:, byte + 2] = (bits >> (byte * 8)) & 255
    return blocks.tobytes()


def sequel_texture(template, atlas, original_size):
    previous_size, = struct.unpack_from("<I", template, 216)
    header = bytearray(template[:224])
    size = atlas.width * atlas.height
    struct.pack_into("<6I", header, 200, atlas.width, atlas.height, 0, 5, size, size)
    blocks = bytearray(compress_atlas(atlas))
    old_width, old_height = original_size
    old_stride = old_width * 4
    stride = atlas.width * 4
    for row in range(old_height // 4):
        start = 224 + row * old_stride
        blocks[row * stride:row * stride + old_stride] = template[start:start + old_stride]
    output = io.BytesIO()
    output.write(header)
    output.write(blocks)
    output.write(template[224 + previous_size:224 + previous_size + 9])
    levels = min(atlas.size).bit_length() - 1
    output.write(struct.pack("<I", levels))
    for _ in range(levels):
        atlas = atlas.resize((atlas.width // 2, atlas.height // 2), Image.Resampling.BOX)
        data = compress_atlas(atlas)
        output.write(OPEN + struct.pack("<3I", 4, len(data), len(data)) + data + CLOSE)
    output.write(template[-17:])
    return output.getvalue()


def weathered_title(mask, code):
    alpha = np.array(mask)
    interior = np.asarray(mask.filter(ImageFilter.MinFilter(3))) >= 235
    random = np.random.default_rng(code)
    centers = random.permutation(np.argwhere(interior))
    marks = round(np.count_nonzero(alpha >= 245) / 44)
    occupied = np.zeros(alpha.shape, dtype=bool)
    for y, x in centers:
        if marks == 0:
            break
        if occupied[y, x]:
            continue
        occupied[y - 2:y + 3, x - 2:x + 3] = True
        alpha[y, x] = random.integers(148, 178)
        direction = 1 if random.integers(2) else -1
        neighbors = [(y, x + direction), (y, x - direction), (y + 1, x + direction)]
        for row, column in neighbors[:random.integers(1, 4)]:
            if alpha[row, column] >= 245:
                alpha[row, column] = random.integers(174, 212)
        marks -= 1
    return Image.fromarray(alpha)


def render_glyph(face, code, baseline, line_height, style):
    char = chr(code)
    left, top, right, bottom = face.getbbox(char, anchor="ls")
    padding = 3
    mask = Image.new("L", (right - left + 2 * padding, bottom - top + 2 * padding))
    ImageDraw.Draw(mask).text((padding - left, padding - top), char, 255, face, anchor="ls")
    if not mask.getbbox():
        raise ValueError(f"Empty glyph U+{code:04X}")
    if style == "Rough" and 0xAC00 <= code <= 0xD7A3:
        mask = weathered_title(mask, code)
    tile = Image.new("RGBA", mask.size, (255, 255, 255, 0))
    tile.putalpha(mask)
    if style == "Shadowed":
        shade = Image.new("RGBA", mask.size)
        shade.putalpha(ImageChops.offset(mask, 1, 1).point(lambda a: a * 2 // 3))
        tile = Image.alpha_composite(shade, tile)
    advance = round(line_height * 0.8) if 0xAC00 <= code <= 0xD7A3 else round(face.getlength(char))
    offset = round((advance - face.getlength(char)) / 2)
    metrics = {
        "id": code, "x": 0, "y": 0, "width": tile.width, "height": tile.height,
        "xoffset": offset + left - padding, "yoffset": baseline + top - padding,
        "xadvance": advance, "page": 0, "chnl": 15
    }
    return metrics, tile


def patch_font(name, font, texture, characters):
    lines, glyphs, size = descriptor(font)
    line_height, baseline = map(int, re.search(r"lineHeight=(\d+) base=(\d+)", lines[1]).groups())
    style = Path(name).name.split("_")[1]
    face = ImageFont.truetype(str(FONT_DIR / FONT_FILES[style]), round(line_height * 0.84))
    missing_mask = face.getmask("\uffff", "L")
    missing = sorted(ord(char) for char in characters if ord(char) >= 32 and ord(char) not in glyphs)
    atlas_width = 2048
    x, y, row_height = 2, size[1] + 2, 0
    additions = []
    for code in missing:
        mask = face.getmask(chr(code), "L")
        if mask.size == missing_mask.size and bytes(mask) == bytes(missing_mask):
            raise ValueError(f"{name}: missing glyph U+{code:04X}")
        metrics, tile = render_glyph(face, code, baseline, line_height, style)
        if x + tile.width + 2 > atlas_width:
            x, y, row_height = 2, y + row_height + 2, 0
        metrics.update({"x": x, "y": y})
        additions.append((metrics, tile))
        x += tile.width + 2
        row_height = max(row_height, tile.height)
    atlas_height = 1 << (y + row_height + 1).bit_length()
    if atlas_height > 4096:
        raise ValueError(f"{name}: glyph atlas exceeds 4096px")
    atlas = Image.new("RGBA", (atlas_width, atlas_height), (255, 255, 255, 0))
    atlas.paste(dxt_image(texture, size), (0, 0))
    lines[1] = re.sub(r"scaleW=\d+ scaleH=\d+", f"scaleW={atlas.width} scaleH={atlas.height}", lines[1])
    lines[3] = f"chars count={len(glyphs) + len(additions)}"
    extra = []
    for metrics, tile in additions:
        atlas.paste(tile, (metrics["x"], metrics["y"]))
        extra.append("char " + " ".join(f"{key}={value}" for key, value in metrics.items()))
    entries = lines[4:4 + len(glyphs)] + extra
    lines[4:4 + len(glyphs)] = sorted(entries, key=lambda line: int(line.split()[1][3:]))
    return ("\r\n".join(lines) + "\r\n").encode("ascii"), sequel_texture(texture, atlas, size)


DIALOGUE_LABELS = {
    "CoreGameplay!RunBossMessage": ("QUOTE_LABEL", "Glow StandardParagraph"),
    "MetaGame!CharacterDetailsUiDesc": ("QUOTE_LABEL", "Glow StandardParagraph"),
    "MetaGame!CommunicationElementUiDesc": ("SPEAKER_TEXT_LABEL", "Glow StandardParagraph"),
    "MetaGame!CommunicationGenericUiDesc": ("SPEAKER_TEXT_LABEL", "Glow StandardText"),
    "MetaGame!TipGenericUiDesc": ("SPEAKER_TEXT_LABEL", "Glow StandardText"),
}


def counted(text):
    data = text.encode("ascii")
    return struct.pack("<I", len(data)) + data


def dialogue_resource(data, styles, label, style):
    name = counted(style)
    label_at = data.index(counted(label))
    style_at = data.index(name, label_at)
    start = data.rindex(OPEN, label_at, style_at) + 8
    end = style_at + len(name)
    if data[style_at - 4:style_at] != CLOSE or data[end:end + 4] != CLOSE:
        raise ValueError(f"Invalid text style on {label}")
    font = counted("Font") + counted("SpaceRun_Glow_30.fnt")
    shared = styles.index(name)
    params = styles.index(font, shared) + len(font)
    layout = styles[params:styles.index(CLOSE, params)]
    if len(layout) != 29:
        raise ValueError(f"Unsupported paragraph layout: {style}")
    direct = counted("Font") + counted("SpaceRun_Shadowed_30.fnt") + layout + CLOSE + counted("")
    size_offset = 171
    size = len(data) - size_offset - 12
    if data[-4:] != CLOSE or struct.unpack_from("<II", data, size_offset) != (size, size):
        raise ValueError(f"Unsupported GameStream size on {label}")
    changed_size = size + len(direct) - (end - start)
    changes = [(size_offset, 8, struct.pack("<II", changed_size, changed_size)), (start, end - start, direct)]
    result = bytearray(data)
    for offset, removed, replacement in reversed(changes):
        result[offset:offset + removed] = replacement
    edits = [{"offset": offset, "remove": removed, "data": base64.b64encode(replacement).decode("ascii")}
             for offset, removed, replacement in changes]
    return bytes(result), edits


def build(sequel):
    baseline = json.loads((PROJECT / "tools/galaxy-1.0.5.json").read_text("utf-8"))
    cooking = sequel / "SRGalaxyResources/_Cooking"
    backup = sequel / "SpaceRunGalaxy-KO-backup"
    def original(path):
        for root in (cooking, backup):
            candidate = root / path
            if candidate.is_file():
                data = candidate.read_bytes()
                if digest(data) == baseline[path]:
                    return data
        raise ValueError(f"Build 1.0.5 original required: {path}")

    resources = {}
    characters = set()
    for path in sorted(baseline):
        if not path.endswith(".EN"):
            continue
        name = Path(path).name.split("~")[0]
        keys = strings(original(path[:-3]))
        data, used = translated_table(original(path), keys, PROJECT / f"translations/{name}.ko.txt")
        characters.update(used)
        resources[path] = data
        print(f"{name}: {len(keys)}")
    for path in sorted(baseline):
        if path.endswith(".fnt.Font.gen"):
            texture = path.replace(".fnt.Font.gen", "_0.png.Texture.dxt")
            resources[path], resources[texture] = patch_font(path, original(path), original(texture), characters)
    ui_edits = {}
    folder = "Ot/UiDesc/"
    suffix = ".level.ot.GameStream.gen"
    styles = original(folder + "SpaceRunStyles" + suffix)
    for panel, (label, style) in DIALOGUE_LABELS.items():
        path = folder + panel + suffix
        resources[path], ui_edits[path] = dialogue_resource(original(path), styles, label, style)
    previous = json.loads((PROJECT / "tools/legacy-korean-fonts.json").read_text("utf-8"))
    manifest = {
        "uiEdits": ui_edits,
        "files": [{"path": path, "original": baseline[path], "patched": digest(data), "previous": previous.get(path)} for path, data in resources.items()],
        "keys": {path: sha for path, sha in baseline.items() if path.startswith("Text/") and path.endswith(".gen")}
    }
    trash = PROJECT / "$Trash"
    trash.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=trash) as tmp:
        archive = Path(tmp) / "SpaceRunGalaxy-KO.zip"
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as package:
            for path, data in resources.items():
                if path not in ui_edits:
                    package.writestr("Resources/" + path, data)
            package.writestr("manifest.json", json.dumps(manifest, indent=2).replace("\n", "\r\n"))
            for license_file in sorted(FONT_DIR.glob("*-OFL.txt")):
                package.write(license_file, "Licenses/" + license_file.name)
            for script in ("KoreanPatch.ps1", "Start-KoreanPatch.ps1"):
                content = (PROJECT / "tools" / script).read_text("utf-8-sig")
                package.writestr(script, content.replace("\n", "\r\n").encode("utf-8-sig"))
            for action in ("Install", "Restore"):
                switch = " -Restore" if action == "Restore" else ""
                launcher = (
                    "@echo off\r\nsetlocal DisableDelayedExpansion\r\nchcp 65001 >nul\r\n"
                    '"%SystemRoot%\\System32\\WindowsPowerShell\\v1.0\\powershell.exe" -NoProfile -ExecutionPolicy Bypass '
                    f'-File "%~dp0Start-KoreanPatch.ps1"{switch} %*\r\n'
                    "exit /b %ERRORLEVEL%\r\n"
                )
                package.writestr(action + ".cmd", launcher)
        target = PROJECT / archive.name
        archive.replace(target)
    print(target)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description="Build the Korean patch from Space Run Galaxy and the Korean translation tables (Python 3.10+, NumPy and Pillow with BC3 encoding).")
    cli.add_argument("space_run", nargs="?", type=Path, help=argparse.SUPPRESS)
    cli.add_argument("space_run_galaxy", type=Path)
    args = cli.parse_args()
    build(args.space_run_galaxy)
