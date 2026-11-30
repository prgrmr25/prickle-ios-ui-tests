"""Verify a private device archive with Apple's macOS signing tools."""
import datetime as dt
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import plistlib
import re
import stat
import subprocess
import sys
import tempfile
import urllib.request
from urllib.parse import urlsplit
import zipfile


def require(value):
    if not value:
        raise ValueError()


def command(*args):
    return subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True).stdout


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_):
        raise ValueError()


def fetch(config, path):
    url = urlsplit(config["url"])
    require(url.scheme == "https" and url.hostname == "release-assets.githubusercontent.com" and not url.username and not url.fragment)
    require(0 < config["size"] <= 2 * 1024**3 and re.fullmatch("[a-f0-9]{64}", config["digest"]))
    digest = hashlib.sha256()
    count = 0
    with urllib.request.build_opener(NoRedirect()).open(config["url"], timeout=60) as response, path.open("wb") as file:
        require(response.status == 200)
        while chunk := response.read(1024 * 1024):
            count += len(chunk)
            require(count <= config["size"])
            digest.update(chunk)
            file.write(chunk)
    require(count == config["size"] and digest.hexdigest() == config["digest"])


def extract(path, dest):
    with zipfile.ZipFile(path) as archive:
        entries = archive.infolist()
        require(0 < len(entries) < 50000 and sum(x.file_size for x in entries) < 8 * 1024**3)
        names = set()
        for entry in entries:
            name = PurePosixPath(entry.filename)
            require(not name.is_absolute() and ".." not in name.parts and "\\" not in entry.filename)
            require(not stat.S_ISLNK(entry.external_attr >> 16) and name not in names)
            names.add(name)
        require(archive.testzip() is None)
    command("/usr/bin/ditto", "-x", "-k", path, dest)


def bundle_checks(bundle, config, bundle_id, main, temp):
    info = plistlib.loads((bundle / "Info.plist").read_bytes())
    require(info["CFBundleIdentifier"] == bundle_id and info["CFBundleVersion"] == config["build"])
    require(info["CFBundleShortVersionString"] == config["version"] and info["CFBundleSupportedPlatforms"] == ["iPhoneOS"])
    executable = bundle / info["CFBundleExecutable"]
    require(executable.is_file() and executable.parent == bundle)
    require(b"arm64" in command("/usr/bin/lipo", "-archs", executable).split())
    platforms = command("/usr/bin/xcrun", "vtool", "-arch", "arm64", "-show-build", executable)
    require(re.search(rb"(?mi)^\s*platform\s+(IOS|2)\s*$", platforms))
    command("/usr/bin/codesign", "--verify", "--strict", "--deep", bundle)
    entitlements = plistlib.loads(command("/usr/bin/codesign", "-d", "--entitlements", ":-", bundle))
    profile = plistlib.loads(command("/usr/bin/security", "cms", "-D", "-i", bundle / "embedded.mobileprovision"))
    grants = profile["Entitlements"]
    team = config["team"]
    app_id = team + "." + bundle_id
    require(profile["ExpirationDate"] > dt.datetime.now(dt.timezone.utc).replace(tzinfo=None))
    require("ProvisionedDevices" not in profile and not profile.get("ProvisionsAllDevices") and team in profile["TeamIdentifier"])
    require("iOS" in profile["Platform"])
    for obj in [entitlements, grants]:
        require(obj["application-identifier"] == app_id and obj["com.apple.developer.team-identifier"] == team)
        require(not obj.get("get-task-allow") and config["group"] in obj.get("com.apple.security.application-groups", []))
    require(not entitlements.get("com.apple.developer.game-center"))
    if main:
        require("Default" in entitlements.get("com.apple.developer.applesignin", [])
                and config["associated"] in entitlements.get("com.apple.developer.associated-domains", []))
        require("Default" in grants.get("com.apple.developer.applesignin", []))
    prefix = temp / ("identity-main" if main else "identity-extension")
    command("/usr/bin/codesign", "-d", "--extract-certificates=" + str(prefix), bundle)
    require(Path(str(prefix) + "0").read_bytes() in profile["DeveloperCertificates"])


def main():
    # Keep every byte of package content and all tool diagnostics in the
    # ephemeral runner. Never print URLs, digests, identities or file paths.
    phase = "private input"
    try:
        config = json.loads(os.environ.pop("DEVICE_ARCHIVE_INPUT"))
        with tempfile.TemporaryDirectory(dir=os.environ["RUNNER_TEMP"]) as name:
            temp = Path(name)
            path = temp / "archive.ipa"
            fetch(config, path)
            phase = "bundle integrity"
            dest = temp / "unpacked"
            extract(path, dest)
            app, = (dest / "Payload").glob("*.app")
            extension, = (app / "PlugIns").glob("*.appex")
            phase = "application signing and provisioning"
            bundle_checks(app, config, config["app"], True, temp)
            phase = "extension signing and provisioning"
            bundle_checks(extension, config, config["extension"], False, temp)
            phase = "engine architecture and signature"
            framework = app / "Frameworks" / "UnityFramework.framework"
            require(b"arm64" in command("/usr/bin/lipo", "-archs", framework / "UnityFramework").split())
            command("/usr/bin/codesign", "--verify", "--strict", framework)
        print("Signed archive passed.")
    except Exception:
        print("Archive check failed during " + phase + ".", file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
