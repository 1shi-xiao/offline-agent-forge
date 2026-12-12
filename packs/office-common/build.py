"""Fetch official locked wheels or assemble the office overlay; never use global pip."""
import argparse
import csv
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import shutil
import stat
import sys
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[2]
PACK = ROOT / "packs" / "office-common"
CACHE = ROOT / "research" / "cache" / "office-common"
PINS = [("openpyxl", "3.0.10", "MIT"), ("et_xmlfile", "1.1.0", "MIT"),
        ("python-pptx", "0.6.23", "MIT"), ("Pillow", "9.5.0", "HPND"),
        ("XlsxWriter", "3.1.9", "BSD-2-Clause"), ("pypdf", "3.17.4", "BSD-3-Clause"),
        ("reportlab", "3.6.13", "BSD-3-Clause"), ("typing_extensions", "4.7.1", "PSF-2.0"),
        ("defusedxml", "0.7.1", "PSF-2.0")]
MODULES = [{"name": module, "version": version, "distribution": name} for name, module, version in [
    ("python-docx", "docx", "0.8.11"), ("lxml", "lxml", "4.9.4"),
    ("openpyxl", "openpyxl", "3.0.10"), ("et_xmlfile", "et_xmlfile", "1.1.0"),
    ("python-pptx", "pptx", "0.6.23"), ("Pillow", "PIL", "9.5.0"),
    ("XlsxWriter", "xlsxwriter", "3.1.9"), ("pypdf", "pypdf", "3.17.4"),
    ("reportlab", "reportlab", "3.6.13"), ("typing_extensions", "typing_extensions", "4.7.1"),
    ("defusedxml", "defusedxml", "0.7.1")]]


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def inventory(directory):
    return [{"path": path.relative_to(directory).as_posix(), "sha256": digest(path), "bytes": path.stat().st_size}
            for path in sorted(directory.rglob("*")) if path.is_file()]


def write_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def fetch(refresh=False):
    CACHE.mkdir(parents=True, exist_ok=True)
    lock_path = PACK / "dependencies.lock.json"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    if lock_path.exists() and not refresh:
        lock = json.loads(lock_path.read_text(encoding="utf-8"))
    else:
        lock = {"schemaVersion": 1, "python": "3.7.9", "platform": "win_amd64", "packages": []}
        for name, version, license_id in PINS:
            metadata_url = "https://pypi.org/pypi/%s/%s/json" % (name, version)
            metadata_bytes = opener.open(metadata_url, timeout=60).read()
            metadata = json.loads(metadata_bytes)
            (CACHE / (name + "-" + version + ".json")).write_bytes(metadata_bytes)
            files = [item for item in metadata["urls"] if item["filename"].endswith(".whl") and
                     ("none-any" in item["filename"] or "cp37-cp37m-win_amd64" in item["filename"])]
            if len(files) != 1 or files[0].get("yanked"):
                raise ValueError("Expected one non-yanked compatible official wheel: " + name)
            item, info = files[0], metadata["info"]
            lock["packages"].append({"name": name, "version": version, "filename": item["filename"],
                "sourceUrl": item["url"], "sha256": item["digests"]["sha256"], "bytes": item["size"],
                "metadataUrl": metadata_url, "metadataSha256": hashlib.sha256(metadata_bytes).hexdigest(),
                "requiresPython": info.get("requires_python") or "not specified upstream; CP37 acceptance required",
                "requiresDist": info.get("requires_dist") or [], "license": license_id,
                "upstreamAdvisories": [{"id": advisory.get("id"), "link": advisory.get("link"),
                    "fixedIn": advisory.get("fixed_in", [])} for advisory in metadata.get("vulnerabilities", [])]})
        write_json(lock_path, lock)
    for package in lock["packages"]:
        target = CACHE / package["filename"]
        if not target.exists():
            data = opener.open(package["sourceUrl"], timeout=120).read()
            if hashlib.sha256(data).hexdigest() != package["sha256"] or len(data) != package["bytes"]:
                raise ValueError("Downloaded wheel checksum mismatch: " + target.name)
            target.write_bytes(data)
        if digest(target) != package["sha256"] or target.stat().st_size != package["bytes"]:
            raise ValueError("Cached wheel checksum mismatch: " + target.name)
        print("verified " + target.name, flush=True)


def checked_members(archive):
    members = archive.infolist()
    if sum(item.file_size for item in members) > 128 * 1024 * 1024:
        raise ValueError("Wheel too large")
    for item in members:
        name = item.filename
        if ("\\" in name or ":" in name or "\x00" in name or name.startswith("/") or
                ".." in PurePosixPath(name).parts or stat.S_ISLNK(item.external_attr >> 16)):
            raise ValueError("Unsafe wheel member: " + repr(name))
        if ((".data/" in name and name != "XlsxWriter-3.1.9.data/scripts/vba_extract.py") or
                "__pycache__" in name or name.endswith((".pyc", ".pyo"))):
            raise ValueError("Unsupported wheel layout: " + name)
    return members


def build(base, stage):
    lock = json.loads((PACK / "dependencies.lock.json").read_text(encoding="utf-8"))
    overlay = PACK / "overlay"
    archive_path = PACK / "office-common-cp37-win_amd64.zip"
    if overlay.exists() or archive_path.exists() or stage.exists():
        raise ValueError("Immutable output already exists; use a new pack version/stage")
    sources = []
    for package in lock["packages"]:
        source = CACHE / package["filename"]
        if digest(source) != package["sha256"] or source.stat().st_size != package["bytes"]:
            raise ValueError("Wheel checksum mismatch: " + source.name)
        with zipfile.ZipFile(str(source)) as archive:
            checked_members(archive)
        sources.append(source)
    overlay.mkdir(parents=True)
    excluded = []
    licenses = PACK / "licenses"
    for package, source in zip(lock["packages"], sources):
        package["licenseFiles"] = []
        with zipfile.ZipFile(str(source)) as archive:
            for member in checked_members(archive):
                if member.is_dir():
                    continue
                name = member.filename
                data = archive.read(member)
                # No bundled font programs: basic PDF uses built-in font metrics only.
                reason = ("no-font-redistribution" if name.startswith("reportlab/fonts/") else
                          "macro-helper-out-of-scope" if name == "XlsxWriter-3.1.9.data/scripts/vba_extract.py" else None)
                if reason:
                    excluded.append({"package": package["name"], "path": name, "reason": reason})
                    continue
                if package["name"] in ("reportlab", "XlsxWriter") and name.endswith(".dist-info/RECORD"):
                    records = list(csv.reader(io.StringIO(data.decode("utf-8"))))
                    filtered = io.StringIO(newline="")
                    writer = csv.writer(filtered, lineterminator="\n")
                    writer.writerows(row for row in records if not row[0].startswith("reportlab/fonts/") and
                                     row[0] != "XlsxWriter-3.1.9.data/scripts/vba_extract.py")
                    data = filtered.getvalue().encode("utf-8")
                destination = overlay.joinpath(*PurePosixPath(name).parts)
                if destination.exists():
                    raise ValueError("Wheel path collision: " + name)
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(data)
                if any(token in Path(name).name.lower() for token in ("license", "licence", "copying", "notice")):
                    target = licenses / package["name"] / Path(name).name
                    if target.exists() and target.read_bytes() != data:
                        raise ValueError("License name collision: " + str(target))
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(data)
                    package["licenseFiles"].append({"path": target.relative_to(PACK).as_posix(), "sha256": digest(target)})
        if not package["licenseFiles"]:
            raise ValueError("Missing redistributable license: " + package["name"])
    files = inventory(overlay)
    if any(item["path"].split("/")[0] in ("docx", "lxml") for item in files):
        raise ValueError("Frozen base replacement forbidden")
    with zipfile.ZipFile(str(archive_path), "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for item in files:
            info = zipfile.ZipInfo(item["path"], (2026, 10, 15, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            archive.writestr(info, (overlay / item["path"]).read_bytes())
    frozen = []
    libraries = base / "Lib" / "site-packages"
    for name, version, module in [("python-docx", "0.8.11", "docx"), ("lxml", "4.9.4", "lxml")]:
        frozen.append({"name": name, "version": version, "modules": [module],
                       "files": [{"path": module + "/" + row["path"], "sha256": row["sha256"], "bytes": row["bytes"]}
                                 for row in inventory(libraries / module) if "__pycache__" not in row["path"] and not row["path"].endswith((".pyc", ".pyo"))]})
    manifest = {"schemaVersion": 1, "id": "office-common", "version": "1.0.0", "runtime_id": "office-common",
        "python": {"version": "3.7.9", "implementation": "CPython", "platform": "win_amd64"},
        "frozenBase": frozen, "modules": MODULES, "packages": lock["packages"], "excludedFiles": excluded,
        "overlay": {"directory": "overlay", "archive": archive_path.name, "sha256": digest(archive_path),
                    "bytes": archive_path.stat().st_size, "files": files},
        "acceptance": {"script": "acceptance.py", "report": "acceptance-results.json", "artifactsDirectory": "acceptance-artifacts"}}
    write_json(PACK / "manifest.json", manifest)
    stage.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(str(base), str(stage), ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"))
    target = stage / "Lib" / "site-packages"
    for row in files:
        destination = target / row["path"]
        if destination.exists():
            raise ValueError("Frozen runtime file collision: " + row["path"])
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(str(overlay / row["path"]), str(destination))
    print(json.dumps({"overlayFiles": len(files), "archiveBytes": manifest["overlay"]["bytes"], "archiveSha256": manifest["overlay"]["sha256"], "stage": str(stage)}))


def verify(pack):
    manifest = json.loads((pack / "manifest.json").read_text(encoding="utf-8"))
    overlay = manifest["overlay"]
    archive = pack / overlay["archive"]
    if digest(archive) != overlay["sha256"] or archive.stat().st_size != overlay["bytes"]:
        raise ValueError("Overlay archive mismatch")
    if inventory(pack / overlay["directory"]) != overlay["files"]:
        raise ValueError("Overlay files mismatch")
    for package in manifest["packages"]:
        for license_file in package["licenseFiles"]:
            if digest(pack / license_file["path"]) != license_file["sha256"]:
                raise ValueError("License checksum mismatch")
    print("verified office-common: %d files, %d packages" % (len(overlay["files"]), len(manifest["packages"])))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("fetch", "build", "verify"))
    parser.add_argument("--refresh-lock", action="store_true")
    parser.add_argument("--base", type=Path)
    parser.add_argument("--stage", type=Path)
    parser.add_argument("--pack", type=Path, default=PACK)
    args = parser.parse_args()
    if args.command == "fetch":
        fetch(args.refresh_lock)
    elif args.command == "build":
        if args.base is None or args.stage is None:
            parser.error("build requires --base and --stage")
        build(args.base.resolve(), args.stage.resolve())
    else:
        verify(args.pack.resolve())


if __name__ == "__main__":
    main()
