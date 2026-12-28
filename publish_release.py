"""Copy a matched Windows + Android release into Flask static before changing VERSION."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import uuid
from contextlib import ExitStack


def publish(desktop: Path, mobile: Path):
    target = Path(__file__).resolve().parent / "static"
    version = json.loads((desktop / "package.json").read_text(encoding="utf-8"))["version"]
    if not re.fullmatch(r"[0-9]{1,6}\.[0-9]{1,3}\.[0-9]{1,3}", version):
        raise ValueError("Invalid version")
    release = mobile / "android/app/build/outputs/apk/release"
    metadata = json.loads((release / "output-metadata.json").read_text(encoding="utf-8"))
    item, = metadata["elements"]
    if (metadata["applicationId"] != "com.clody.mobile" or metadata["variantName"] != "release"
            or item["versionName"] != version or item["outputFile"] != "app-release.apk"):
        raise ValueError("Android build does not match desktop release")
    prefix = f"Clody-Setup-{version}"
    files = [(desktop / "dist" / (prefix + ".exe"), b"MZ"),
             (release / "app-release.apk", b"PK")]
    with ExitStack() as cleanup:
        tmp = target / ('.release-' + uuid.uuid4().hex)
        tmp.mkdir()
        cleanup.callback(tmp.rmdir)
        staged = []
        for source, magic in files:
            dest = Path(tmp) / (prefix + source.suffix)
            cleanup.callback(dest.unlink, missing_ok=True)
            shutil.copyfile(source, dest)
            with dest.open("rb") as stream:
                if stream.read(2) != magic:
                    raise ValueError(f"Invalid installer {source}")
                stream.seek(0)
                digest = hashlib.sha256()
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
            checksum = dest.with_name(dest.name + ".sha256")
            cleanup.callback(checksum.unlink, missing_ok=True)
            checksum.write_text(digest.hexdigest() + "\n", encoding="ascii")
            staged.extend([dest, checksum])
        for file in staged:
            file.replace(target / file.name)
            print(file.name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("desktop", type=Path)
    parser.add_argument("mobile", type=Path)
    args = parser.parse_args()
    publish(args.desktop, args.mobile)
