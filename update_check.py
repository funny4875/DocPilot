"""Discover and safely download the latest official GitHub release."""
import hashlib
import json
import re
import tempfile
from pathlib import Path
from urllib.request import Request, urlopen

VERSION = "1.1.6"
RELEASE_API = "https://api.github.com/repos/funny4875/DocPilot/releases/latest"


def version_tuple(tag):
    match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", tag)
    return tuple(map(int, match.groups())) if match else None


def latest_version():
    request = Request(RELEASE_API, headers={"User-Agent": "DocPilot-update-check", "Accept": "application/vnd.github+json"})
    with urlopen(request, timeout=10) as response:
        data = json.load(response)
    tag = data.get("tag_name", "")
    version = version_tuple(tag) if isinstance(tag, str) else None
    if not version or version <= version_tuple(VERSION):
        return None
    filename = f"DocPilot-{tag.removeprefix('v')}-x64.msi"
    expected_url = f"https://github.com/funny4875/DocPilot/releases/download/{tag}/{filename}"
    for asset in data.get("assets", []):
        digest = asset.get("digest", "")
        size = asset.get("size")
        if (asset.get("name") == filename and asset.get("browser_download_url") == expected_url
                and isinstance(digest, str) and re.fullmatch(r"sha256:[0-9a-f]{64}", digest)
                and isinstance(size, int) and not isinstance(size, bool) and size > 0):
            return {"tag": tag, "url": expected_url, "name": filename, "size": size, "digest": digest[7:]}
    raise ValueError("新版發行檔缺少可驗證的 Windows 安裝檔。")


def download_update(release):
    directory = Path(tempfile.mkdtemp(prefix="DocPilot-update-"))
    target = directory / release["name"]
    digest = hashlib.sha256()
    total = 0
    try:
        request = Request(release["url"], headers={"User-Agent": "DocPilot-update-check"})
        with urlopen(request, timeout=60) as response, target.open("xb") as output:
            while chunk := response.read(1024 * 1024):
                total += len(chunk)
                if total > release["size"]:
                    raise ValueError("下載檔案大小不正確。")
                digest.update(chunk)
                output.write(chunk)
        if total != release["size"] or digest.hexdigest() != release["digest"]:
            raise ValueError("下載檔案驗證失敗，請稍後再試。")
        return target
    except Exception:
        target.unlink(missing_ok=True)
        directory.rmdir()
        raise
