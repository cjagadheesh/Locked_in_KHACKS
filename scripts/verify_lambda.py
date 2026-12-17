"""Checks build/retrace-decide.zip without AWS (plan T36, §16.6).

1. Size limits.
2. Native libraries: x86-64 only, no symbol newer than Amazon Linux 2023 provides, nothing missing.
3. Parity: the unzipped package, in an isolated interpreter that cannot see this venv, returns exactly what the
   local core returns for the 30 + 30 parity inputs, the made-up personas and two incomplete inputs.

    lambda/build.sh && .venv/bin/python scripts/verify_lambda.py
"""
import json
import re
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from api import seed  # noqa: E402
from core.engine import Engine  # noqa: E402

ZIP = ROOT / "build" / "retrace-decide.zip"
MAX_UNZIPPED, MAX_DIRECT_UPLOAD = 245 * 1024 * 1024, 50 * 1024 * 1024
MAX_GLIBC = (2, 34)  # Amazon Linux 2023, the python3.12 runtime
# provided by the runtime image; everything else must be inside the package
SYSTEM_LIBS = re.compile(r"^(libc|libm|libdl|libpthread|librt|libutil|libgcc_s|libstdc\+\+|libz|ld-linux-x86-64)\.so")

RUNNER = """
import json, resource, sys, sysconfig, time
package = sys.argv[1]
sys.path.insert(0, package)
started = time.monotonic()
import handler
events = json.load(sys.stdin)
replies = [handler.handler(events[0], None)]
cold = time.monotonic() - started
replies += [handler.handler(e, None) for e in events[1:]]
allowed = (package, sysconfig.get_path("stdlib"), sysconfig.get_path("platstdlib"))
leaked = sorted(m.__file__ for m in list(sys.modules.values())
                if getattr(m, "__file__", None) and not m.__file__.startswith(allowed) and m.__name__ != "__main__")
json.dump({"replies": replies, "leaked": leaked, "cold_seconds": cold,
           "peak_mb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024}, sys.stdout)
"""


def cases():
    """(name, event)"""
    art = ROOT / "artifacts"
    for i, row in enumerate(json.loads((art / "credit_parity.json").read_text())):
        yield f"credit parity {i}", {"inputs": row["input"]}
    for i, row in enumerate(json.loads((art / "fraud_parity.json").read_text())):
        yield f"fraud parity {i}", {"inputs": {"application": row["input"], "application_id": f"p{i}"}}
    for name, p in seed.CREDIT.items():
        records = [{"record_id": f"acct-{name}-{m}", "month": m, "status": s, "bill": float(b), "paid": float(q),
                    "version": 1} for m, s, b, q in p["records"]]
        inputs = {"records": records, "limit": p["limit"], "account_id": f"acct-{name}"}
        yield f"persona {name}", {"inputs": inputs}
        yield f"persona {name}, five months", {"inputs": {**inputs, "records": records[1:]}}
    for name, p in seed.FRAUD.items():
        app = p["application"]
        yield f"persona {name}", {"inputs": {"application": app, "application_id": f"app-{name}"}}
        yield f"persona {name}, missing field", {"inputs": {"application": {**app, "source": None},
                                                            "application_id": f"app-{name}"}}


def check_native(package):
    have = {p.name for p in package.rglob("*.so*")}
    newest, problems = (0, 0), []
    for path in package.rglob("*.so*"):
        head = subprocess.run(["objdump", "-p", "-T", str(path)], capture_output=True, text=True, check=True).stdout
        if "elf64-x86-64" not in head:
            problems.append(f"{path.name}: not x86-64")
        for need in re.findall(r"NEEDED\s+(\S+)", head):
            if need not in have and not SYSTEM_LIBS.match(need):
                problems.append(f"{path.name}: needs {need}, which is not in the package")
        for version in re.findall(r"GLIBC_(\d+)\.(\d+)", head):
            newest = max(newest, tuple(map(int, version)))
    if newest > MAX_GLIBC:
        problems.append(f"needs GLIBC {newest[0]}.{newest[1]}, the runtime has {MAX_GLIBC[0]}.{MAX_GLIBC[1]}")
    return newest, len(have), problems


def main():
    if not ZIP.exists():
        raise SystemExit("run lambda/build.sh first")
    problems = []
    with tempfile.TemporaryDirectory() as tmp:
        package = Path(tmp) / "task"
        with zipfile.ZipFile(ZIP) as z:
            unzipped = sum(i.file_size for i in z.infolist())
            z.extractall(package)
        zipped = ZIP.stat().st_size
        print(f"size: {unzipped / 1048576:.1f} MiB unzipped (limit 245), {zipped / 1048576:.1f} MiB zipped"
              + (" (over 50: upload through S3)" if zipped > MAX_DIRECT_UPLOAD else ""))
        if unzipped > MAX_UNZIPPED:
            problems.append("package is over 245 MiB unzipped")

        newest, count, native = check_native(package)
        print(f"native: {count} libraries, newest GLIBC {newest[0]}.{newest[1]}, {len(native)} problems")
        problems += native

        names, events = zip(*cases())
        child = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", RUNNER, str(package)], cwd=tmp,
                               input=json.dumps(events), capture_output=True, text=True, env={})
        if child.returncode:
            raise SystemExit(f"the package failed to run:\n{child.stderr[-3000:]}")
        out = json.loads(child.stdout)
        problems += [f"imported from outside the package: {f}" for f in out["leaked"][:5]]

        engine, different = Engine(), []
        for name, event, reply in zip(names, events, out["replies"]):
            i = event["inputs"]
            local = (engine.credit(i["records"], i["limit"], i["account_id"]) if "records" in i
                     else {"fraud": engine.fraud(i["application"], i["application_id"])})
            if (json.loads(json.dumps(local)) != reply["results"] or reply["model_sha"] != engine.model_sha
                    or reply["policy_sha"] != engine.policy_sha):
                different.append(name)
        print(f"parity: {len(events) - len(different)}/{len(events)} identical to the local core")
        print(f"first call {out['cold_seconds']:.1f} s on this laptop, peak memory {out['peak_mb']:.0f} MB")
        problems += [f"differs: {n}" for n in different[:5]]

    for p in problems:
        print("FAIL:", p)
    raise SystemExit(1 if problems else 0)


if __name__ == "__main__":
    main()
