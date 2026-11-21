import argparse
import base64
import ctypes
import hashlib
import json
import os
import tempfile
import zipfile
from ctypes import wintypes
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]


class DeltaInput(ctypes.Structure):
    _fields_ = [
        ("start", ctypes.c_void_p),
        ("size", ctypes.c_size_t),
        ("editable", wintypes.BOOL),
    ]


def create_delta_function():
    library = ctypes.WinDLL(str(Path(os.environ["SystemRoot"]) / "System32/msdelta.dll"), use_last_error=True)
    create = library.CreateDeltaW
    flags = ctypes.c_int64
    path = wintypes.LPCWSTR
    create.argtypes = [flags, flags, flags, path, path, path, path, DeltaInput, ctypes.c_void_p, wintypes.DWORD, path]
    create.restype = wintypes.BOOL
    return create


def target_bytes(package, record, ui_edits, source):
    name = record["path"]
    if name not in ui_edits:
        return package.read("Resources/" + name)
    target = bytearray(source)
    for edit in reversed(ui_edits[name]):
        offset = edit["offset"]
        target[offset:offset + edit["remove"]] = base64.b64decode(edit["data"])
    return bytes(target)


def build(game):
    create_delta = create_delta_function()
    reference = PROJECT / "SpaceRunGalaxy-KO.zip"
    output = PROJECT / "release" / reference.name
    output.parent.mkdir(exist_ok=True)
    (PROJECT / "$Trash").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT / "$Trash") as temp, zipfile.ZipFile(reference) as package:
        folder = Path(temp)
        manifest = json.loads(package.read("manifest.json"))
        ui_edits = manifest.pop("uiEdits")
        manifest["deltaHashes"] = {}
        with zipfile.ZipFile(folder / reference.name, "w", zipfile.ZIP_DEFLATED) as release:
            for index, record in enumerate(manifest["files"]):
                name = record["path"]
                for parent in (game / "SpaceRunGalaxy-KO-backup", game / "SRGalaxyResources/_Cooking"):
                    original = parent / name
                    if original.is_file():
                        source = original.read_bytes()
                        if hashlib.sha256(source).hexdigest() == record["original"]:
                            break
                else:
                    raise ValueError(f"Verified game original required: {name}")
                target = target_bytes(package, record, ui_edits, source)
                if hashlib.sha256(target).hexdigest() != record["patched"]:
                    raise ValueError(f"Reference mismatch: {name}")
                target_file = folder / "target.bin"
                target_file.write_bytes(target)
                delta = folder / f"{index}.delta"
                if not create_delta(1, 0, 0, str(original), str(target_file), None, None, DeltaInput(), None, 0, str(delta)):
                    raise ctypes.WinError(ctypes.get_last_error())
                data = delta.read_bytes()
                if not data.startswith(b"PA30"):
                    raise ValueError(f"Unexpected delta format: {name}")
                manifest["deltaHashes"][name] = hashlib.sha256(data).hexdigest()
                release.writestr("Deltas/" + name + ".delta", data)
            release.writestr("manifest.json", json.dumps(manifest, indent=2).replace("\n", "\r\n"))
            for name in package.namelist():
                if name.startswith("Licenses/") or name in ("Install.cmd", "Restore.cmd", "KoreanPatch.ps1", "Start-KoreanPatch.ps1"):
                    release.writestr(name, package.read(name))
        (folder / reference.name).replace(output)
    print(output)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description="Build a Windows delta release from the verified Korean patch.")
    cli.add_argument("space_run_galaxy", type=Path)
    build(cli.parse_args().space_run_galaxy)
