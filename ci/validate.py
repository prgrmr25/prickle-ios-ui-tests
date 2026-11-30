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


TESTS = {
    "save": "testSaveWithKeyboardVisible",
    "return": "testReturnSubmitsName",
    "blank": "testEmptyNameUsesProfile",
    "profile": "testChooseProfileName",
}
STAGES = ("fixture", "simulator", "compile", "launch", *TESTS)


def read_text(path):
    if not path.is_file():
        return ""
    with path.open("rb") as data:
        # Xcode's summary and final diagnostics are at the end.
        data.seek(max(0, path.stat().st_size-8*1024**2))
        return data.read().decode("utf-8", errors="replace")


def test_verdicts(node, states):
    if isinstance(node, list):
        for item in node:
            test_verdicts(item, states)
    elif isinstance(node, dict):
        name = str(node.get("nodeIdentifier", "")) + " " + str(node.get("name", ""))
        outcome = str(node.get("result", "")).lower()
        if outcome in ("passed", "failed"):
            for key, method in TESTS.items():
                if method in name:
                    states[key] = "pass" if outcome == "passed" else "fail"
        for value in node.values():
            if isinstance(value, (dict, list)):
                test_verdicts(value, states)


def summarize(root, env, states):
    result = root / "result"
    xcresult = result / "test.xcresult"
    states["simulator"] = "pass" if (result / "xcode-private.log").is_file() else "fail"
    if states["simulator"] != "pass":
        return
    logs = read_text(result / "xcode-private.log")
    summary = read_text(result / "summary.json")
    if xcresult.is_dir():
        tree = subprocess.run(["xcrun", "xcresulttool", "get", "test-results", "tests", "--path", str(xcresult)],
                              env=env, check=False, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        if tree.returncode == 0:
            try:
                test_verdicts(json.loads(tree.stdout), states)
            except ValueError:
                pass
    try:
        totals = json.loads(summary)
    except ValueError:
        totals = {}
    failures = json.dumps(totals.get("testFailures", []))
    for key, method in TESTS.items():
        if method in failures:
            states[key] = "fail"
        elif (int(totals.get("passedTests",0)) + int(totals.get("failedTests",0)) == len(TESTS)
              and all(any(name in json.dumps(item) for name in TESTS.values()) for item in totals.get("testFailures",[]))
              and len(totals.get("testFailures",[])) == int(totals.get("failedTests",0))):
            states[key] = "pass"
    executed = any(states[k] != "skip" for k in TESTS)
    products = result / "derived" / "Build" / "Products"
    built_runner = products.is_dir() and any(p.is_dir() for p in products.glob("*/*.app/PlugIns/*.xctest"))
    states["compile"] = "pass" if executed or built_runner else "fail"
    if not executed:
        if built_runner:
            states["launch"] = "fail"
        lower = (logs + summary).lower()
        # Codes describe common public toolchain checks. Never copy compiler
        # output, filesystem paths or application identifiers into CI output.
        signatures = {
            "disk": ("no space left", "disk is full"),
            "destination": ("unable to find a destination", "could not find devices", "ineligible destinations"),
            "target": ("not configured for running", "not a member of", "not a test", "not a valid test"),
            "launch": ("failed to launch", "failed to install", "early unexpected exit", "test runner never"),
            "signing": ("provisioning profile", "requires a development team", "code signing is required", "codesign failed"),
            "link": ("undefined symbols", "linker command failed", "building for ios simulator, but linking"),
            "tool": ("permission denied", "bad cpu type", "command not found", "exec format error"),
            "native": ("fatal error:", " error:", "compileswift failed", "compilec failed"),
        }
        for group, needles in signatures.items():
            if any(text in lower for text in needles):
                states["reason"] = group
                break
        return
    # Fixed failure signatures come from this public XCTest source.
    lower = (logs + summary).lower()
    locations = {"open": "expected the dialog", "geometry": "above the software keyboard",
                 "draft": "reflect native keyboard input"}
    states["launch"] = "pass"
    for group, needle in locations.items():
        if needle in lower:
            states["reason"] = group
            if group == "open":
                states["launch"] = "fail"
            break


def outputs(states):
    file = os.environ.get("GITHUB_OUTPUT")
    if file:
        with open(file, "a", encoding="utf-8") as stream:
            for key, state in states.items():
                print(key+"="+state, file=stream)


def main(states):
    delivery = json.loads(os.environ.pop("PRICKLE_TEST_FIXTURE"))
    tests = Path(sys.argv[1]).resolve(strict=True)
    with tempfile.TemporaryDirectory(dir=os.environ["RUNNER_TEMP"]) as temporary:
        root = Path(temporary)
        fixture = root / "fixture"
        fixture.mkdir()
        unpack(download(root, delivery), fixture)
        bind_tests(fixture, tests)
        states["fixture"] = "pass"
        result = root / "result"
        env = dict(os.environ)
        toolchain = Path("/Applications/Xcode_26.6.app/Contents/Developer")
        if toolchain.is_dir():
            env["DEVELOPER_DIR"] = str(toolchain)
        # The runner gets only the simulator fixture and the public tests.
        with (root / "test.log").open("wb") as log:
            run = subprocess.run(["bash", "run-simulator.sh", str(result)], cwd=fixture, env=env,
                                 check=False, stdout=log, stderr=subprocess.STDOUT)
        summarize(root, env, states)
        check(run.returncode == 0)
        report = json.loads((result / "result.json").read_text())
        check(report.get("status") == "passed" and report.get("expectedTests") == 4 and
              report.get("passedTests") == 4 and report.get("failedTests") == 0)
        for key in STAGES:
            states[key] = "pass"


if __name__ == "__main__":
    states = {name: "skip" for name in STAGES}
    states["fixture"] = "fail"
    try:
        main(states)
    except Exception:
        print("Failed", flush=True)
        sys.exit(1)
    finally:
        outputs(states)
    print("Passed", flush=True)
