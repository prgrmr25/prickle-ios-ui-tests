"""Run the checked-in keyboard tests against a temporary iOS simulator fixture."""
import hashlib
import hmac
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from urllib.parse import urlsplit
from urllib.request import urlopen


def check(condition):
    if not condition:
        raise ValueError("Invalid simulator input")


def download(root, delivery):
    url = urlsplit(delivery["url"])
    check(url.scheme == "https" and url.hostname == "release-assets.githubusercontent.com")
    expected = delivery["sha256"]
    check(re.fullmatch(r"[0-9a-f]{64}", expected))
    archive = root / "fixture.tar.gz"
    digest = hashlib.sha256()
    size = 0
    with urlopen(delivery["url"], timeout=120) as response, archive.open("wb") as output:
        while block := response.read(1024 * 1024):
            size += len(block)
            check(size < 2 * 1024**3)
            digest.update(block)
            output.write(block)
    check(hmac.compare_digest(digest.hexdigest(), expected))
    return archive


def unpack(archive, root):
    with tarfile.open(archive, "r|gz") as source:
        total = 0
        for member in source:
            path = PurePosixPath(member.name)
            check(not path.is_absolute() and ".." not in path.parts and "\\" not in member.name)
            check(member.isdir() or member.isfile())
            target = root.joinpath(*path.parts)
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            total += member.size
            check(total < 8 * 1024**3)
            target.parent.mkdir(parents=True, exist_ok=True)
            with source.extractfile(member) as contents, target.open("xb") as dest:
                shutil.copyfileobj(contents, dest, 1024*1024)
    archive.unlink()


def bind_tests(fixture, test_source):
    target = fixture / "driver" / "KeyboardTests.m"
    config = target.read_text(encoding="utf-8")
    identifier = re.search(r'initWithBundleIdentifier:\s*@"([a-zA-Z0-9.-]+)"', config)
    check(identifier is not None)
    tests = test_source.read_text(encoding="utf-8")
    check(len(re.findall(r"(?m)^- \(void\)test\w+", tests)) == 4)
    target.write_text(f'#define KEYBOARD_TEST_APP_IDENTIFIER @"{identifier[1]}"\n' + tests, encoding="utf-8")


def main():
    delivery = json.loads(os.environ.pop("PRICKLE_TEST_FIXTURE"))
    tests = Path(sys.argv[1]).resolve(strict=True)
    with tempfile.TemporaryDirectory(dir=os.environ["RUNNER_TEMP"]) as temporary:
        root = Path(temporary)
        fixture = root / "fixture"
        fixture.mkdir()
        unpack(download(root, delivery), fixture)
        bind_tests(fixture, tests)
        result = root / "result"
        env = dict(os.environ)
        toolchain = Path("/Applications/Xcode_26.6.app/Contents/Developer")
        if toolchain.is_dir():
            env["DEVELOPER_DIR"] = str(toolchain)
        # The runner gets only the simulator fixture and the public tests.
        with (root / "test.log").open("wb") as log:
            subprocess.run(["bash", "run-simulator.sh", str(result)], cwd=fixture, env=env,
                           check=True, stdout=log, stderr=subprocess.STDOUT)
        report = json.loads((result / "result.json").read_text())
        check(report.get("status") == "passed" and report.get("expectedTests") == 4 and
              report.get("passedTests") == 4 and report.get("failedTests") == 0)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        print("Failed", flush=True)
        sys.exit(1)
    print("Passed", flush=True)
