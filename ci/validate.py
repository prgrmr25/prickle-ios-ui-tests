"""Run the checked-in keyboard tests against a temporary iOS simulator fixture."""
import hashlib
import hmac
import json
import os
from pathlib import Path, PurePosixPath
import plistlib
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
CHECKPOINTS = {
    "dialog_ready":"Initial dialog", "input_tap":"Tap the text field", "save_tap":"Tap Save",
    "profile_tap":"Tap the profile choice", "system_keyboard":"iOS software keyboard visible",
    "unity_keyboard":"Game sees the software keyboard", "geometry":"Controls above keyboard",
    "delete_key":"Find the visible Delete key", "done_key":"Find the visible Done key",
    "shift_key":"Find the visible Shift key", "letter_key":"Find a visible letter key",
    "letter_updates":"Apply each letter to the draft",
    "delete_dispatch":"Dispatch native Delete", "prefill_cleared":"Clear the prefilled name",
    "type_dispatch":"Dispatch native typing", "draft_retained":"Retain the entered draft",
    "return_dispatch":"Dispatch native Return", "closed":"Close dialog", "callback_count":"Single callback",
    "callback_action":"Chosen action", "callback_value":"Chosen name", "exactly_once":"No duplicate callback",
}


def read_checkpoints(directory):
    latest = {}
    for attachment in directory.rglob("*"):
        if not attachment.is_file() or attachment.is_symlink() or attachment.stat().st_size > 6000:
            continue
        try:
            blob = json.loads(attachment.read_bytes())
        except (ValueError,UnicodeError):
            continue
        if not isinstance(blob,dict) or blob.get("prickleNativeCheckpoints") != 1:
            continue
        method = str(blob.get("test",""))
        name = next((key for key, known in TESTS.items() if known in method),None)
        serial = blob.get("serial")
        if name and type(serial) is int and 0 < serial < 100 and serial > latest.get(name,(0,{}))[0]:
            safe = {k:v for k,v in blob.get("checks",{}).items() if k in CHECKPOINTS and type(v) is bool}
            latest[name] = serial,safe
    return {name:r[1] for name,r in latest.items()}


def checkpoint_report(bundle, env, directory):
    if not bundle.is_dir():
        return {}
    directory.mkdir()
    # Xcode exports into the ephemeral private workspace. Only the booleans
    # carried by our public test's named attachments are read or reported.
    export = subprocess.run(["xcrun","xcresulttool","export","attachments","--path",str(bundle),
                             "--output-path",str(directory)],env=env,check=False,
                            stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    if export.returncode:
        return {}
    checkpoints=read_checkpoints(directory)
    for test, booleans in checkpoints.items():
        for k,title in CHECKPOINTS.items():
            if k in booleans:
                print(TESTS[test]+" / "+title+" — "+("Passed" if booleans[k] else "Failed"))
    return checkpoints
STAGES = ("fixture", "simulator", "toolchain", "compilerprobe", "appbuild", "appinstall", "applaunch", "harness",
          "hostbinary", "runtimebinary", "runnerbinary", "testbinary",
          "compile", "launch", *TESTS)
PREREQUISITES = {
    "toolchain":"Simulator build tools", "compilerprobe":"Start compiler and worker tools", "appbuild":"Build the test application",
    "appinstall":"Install the test application", "applaunch":"Launch the test application",
    "harness":"Build the independent XCTest target", "duplicate":"Unique build outputs",
    "metadata":"Read bundle metadata", "metal":"Metal toolchain", "osruntime":"Runtime compatibility",
    "device_support":"Simulator compatibility", "sandbox":"Build script access",
    "remote":"Resolve external build inputs", "toolset":"Managed runtime for build tools",
    "plist_build":"Process application metadata", "entrypoint":"Resolve module entry points",
    "aot_link":"Link static libraries", "exec_interruption":"Build worker completion",
    "disk":"Runner disk availability", "destination":"Simulator destination",
    "target":"Test scheme selection", "launch":"Test runner startup",
    "signing":"Simulator signing", "link":"Native linker", "tool":"Execute native build tools",
    "native":"Native compiler"
}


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


def has_binary(bundle):
    try:
        with (bundle / "Info.plist").open("rb") as data:
            info = plistlib.load(data)
        binary = bundle / info["CFBundleExecutable"]
        with binary.open("rb") as data:
            return data.read(4) in (bytes.fromhex("cffaedfe"), bytes.fromhex("feedfacf"),
                                    bytes.fromhex("cafebabe"), bytes.fromhex("bebafeca"))
    except (OSError, KeyError, ValueError, plistlib.InvalidFileException):
        return False


def summarize(root, env, states):
    result = root / "result"
    xcresult = result / "test.xcresult"
    stage = read_text(result / "standalone-stage.txt").strip()
    states["simulator"] = "pass" if stage or (result / "xcode-private.log").is_file() else "fail"
    if states["simulator"] != "pass":
        return
    phases = (("checking-toolchain",),("probing-compiler","probing-il2cpp","probing-compile","probing-bee"),
              ("building-game",),("installing-game",),("launching-game",),("building-test-target",),
              ("running-native-tests",),("tests-ran",))
    progress = next((i for i, phases_at_i in enumerate(phases) if stage in phases_at_i),None)
    if progress is not None:
        for index, key in enumerate(("toolchain", "compilerprobe", "appbuild", "appinstall", "applaunch", "harness")):
            if progress >= index:
                states[key] = "pass" if progress > index else "fail"
    log_names = ("xcode-private.log","game-build-private.log","test-build-private.log","install-private.log","launch-private.log")
    logs = "\n".join(read_text(result / name) for name in log_names)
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
    game_products = result / ("game-derived" if stage else "derived") / "Build" / "Products"
    test_products = result / ("harness-derived" if stage else "derived") / "Build" / "Products"
    apps = list(game_products.glob("*/*.app"))
    for product, bundles in {
        "hostbinary": [p for p in apps if not p.name.endswith("-Runner.app")],
        "runnerbinary": list(test_products.glob("*/*-Runner.app")),
        "runtimebinary": list(game_products.glob("*/UnityFramework.framework")) + list(game_products.glob("*/*.app/Frameworks/UnityFramework.framework")),
        "testbinary": list(test_products.glob("*/*.app/PlugIns/*.xctest")) + list(test_products.glob("*/*.xctest")),
    }.items():
        if (progress is not None and progress < 5
                and product in ("testbinary", "runnerbinary")):
            continue
        states[product] = "pass" if any(has_binary(p) for p in bundles) else "fail"
    built = all(states[key]=="pass" for key in ("hostbinary","runtimebinary","runnerbinary","testbinary"))
    states["compile"] = "pass" if executed or built else "fail"
    if not executed:
        if built:
            states["launch"] = "fail"
        build_result = ""
        for bundle in (xcresult, result/"game-build.xcresult", result/"harness-build.xcresult"):
            if bundle.is_dir():
                issues = subprocess.run(["xcrun", "xcresulttool", "get", "build-results", "--path", str(bundle)],
                                        env=env, check=False, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                if issues.returncode == 0:
                    try:
                        build_result += json.dumps(json.loads(issues.stdout).get("errors", []))
                    except ValueError:
                        pass
        lower = (logs + summary + build_result).lower()
        # Codes describe common public toolchain checks. Never copy compiler
        # output, filesystem paths or application identifiers into CI output.
        signatures = {
            "il2cpp": ("il2cpp did not run", "failed to run il2cpp", "failed to load il2cpp", "il2cpp.exe not found"),
            "missing_program": ("no such file or directory", "could not find executable", "could not find a part of the path", "a required executable could not be found"),
            "entry": ("no suitable image found", "symbol not found", "missing required architecture","incompatible architecture","wrong architecture"),
            "permissions": ("operation not permitted", "permission denied", "is not executable"),
            "simdevice": ("core simulator service connection", "failed to boot", "no devices are booted", "coredeviceerror"),
            "runtime": ("failed to load the test bundle", "could not load the test bundle", "library not loaded", "dlopen(", "could not be loaded because"),
            "timeout": ("timed out", "time out", "watchdog", "test runner exited during launch", "operation never finished bootstrapping"),
            "install": ("failed to install", "failed to load infoplist", "invalid bundle", "bundle identifier is missing", "no bundle url"),
            "testplan": ("cannot test target", "could not find test host", "test target is not included", "could not be hosted","could not be found in the xctestrun file","no test bundle found","not built for testing"),
            "signverify": ("unsealed contents present", "errsecinternalcomponent", "resource fork", "unsigned code", "requires a provisioning profile", "a valid provisioning profile", "signed resource has been added"),
            "bad_libraries": ("cannot be linked directly", "invalid binary", "building for 'ios-simulator'", "building for ios simulator, but linking"),
            "header": ("file not found", "module not found", "module map file"),
            "response": ("response file", "responsefile", "tundra", "bee_backend"),
            "testobjc": ("no visible @interface", "use of undeclared identifier", "call to undeclared", "incompatible type", "no known instance method", "does not have a member"),
            "phase": ("phasescriptexecution failed", "script phase failed", "script returned non-zero"),
            "disk": ("no space left", "disk is full"),
            "duplicate": ("multiple commands produce","duplicate symbol","duplicate output file"),
            "metadata": ("failed to read plist","could not read data from","property list error","not a valid info.plist"),
            "metal": ("metal toolchain","failed to build metal","unable to find utility metal","cannot execute tool 'metal'"),
            "osruntime": ("incompatible with","minimumosversion","runtime profile not found","minimum deployment target", "supported platform"),
            "device_support": ("does not support the required architectures","does not support any of its architectures","devicefamily","missing a compatible architecture","supported device families"),
            "sandbox": ("sandbox:","sandbox denial","sandbox violation","deny(1) file"),
            "remote": ("could not resolve package","failed to resolve package dependencies","could not connect to","the internet connection appears to be offline"),
            "toolset": ("a compatible .net sdk","required library libhost","unable to load hostpolicy","failed to initialize coreclr","compatible framework version"),
            "plist_build": ("processinfoplistfile","builtin-infoplistutility","error validating the info.plist","infoplist.strings"),
            "entrypoint": ("missing main","_main, referenced from","undefined symbol: _main","undefined symbol: _unity","could not build module","could not build objective-c module"),
            "aot_link": ("static library","archive member","malformed","found architecture","unexpected tbd","linker input file"),
            "exec_interruption": ("killed: 9","signal: killed","signal 9","out of memory","signal 6","internal compiler error","segmentation fault","bus error"),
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
                states["code_"+group] = "fail"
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
    for name, title in PREREQUISITES.items():
        state = states.get("code_"+name, states.get(name))
        if state in ("pass", "fail"):
            print(title + " — " + ("Passed" if state == "pass" else "Failed"))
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
        checkpoints = checkpoint_report(result/"test.xcresult", env, root/"checkpoints")
        check(run.returncode == 0)
        report = json.loads((result / "result.json").read_text())
        check(report.get("status") == "passed" and report.get("expectedTests") == 4 and
              report.get("passedTests") == 4 and report.get("failedTests") == 0)
        check(set(checkpoints)==set(TESTS) and all(data.get("exactly_once") for data in checkpoints.values()))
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
