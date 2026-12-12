"""Buduje osobistą kopię modułu TBP. Wymagany Zig 0.13 dla Windows x64."""
import os
from pathlib import Path
import secrets
import subprocess
import argparse

ROOT = Path(__file__).resolve().parent
BUILD = ROOT / ".venv" / "bat-sdk"
ZIG = BUILD / "build-tools" / "ziglang" / "zig.exe"


def build(stage=False):
    BUILD.mkdir(parents=True, exist_ok=True)
    key = BUILD / "ipc.key"
    if not key.exists():
        with key.open("xb") as f:
            f.write(secrets.token_bytes(32))
    data = key.read_bytes()
    assert len(data) == 32
    (BUILD / "key.h").write_text("static const unsigned char key[32]={"
                                 + ",".join(map(str, data)) + "};\n", encoding="ascii")
    env = dict(os.environ, ZIG_GLOBAL_CACHE_DIR=str(BUILD / "cache"),
               ZIG_LOCAL_CACHE_DIR=str(BUILD / "local"))
    common = [str(ZIG), "cc", "-target", "x86_64-windows-gnu", "-O2", "-Wall", "-Werror",
              "-I", str(BUILD), "-lole32", "-lbcrypt", "-luser32"]
    subprocess.run([*common, "-shared", str(ROOT / "bridge.c"), "-o", "MailTrash.dll"],
                   cwd=BUILD, env=env, check=True)
    subprocess.run([*common, str(ROOT / "test_bridge.c"), "-o", "test_bridge.exe"],
                   cwd=BUILD, env=env, check=True)
    subprocess.run([str(BUILD / "test_bridge.exe")], cwd=BUILD, check=True)
    dest = (BUILD if stage else ROOT) / "MailTrash.tbp"
    (BUILD / "MailTrash.dll").replace(dest)
    print(dest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--stage", action="store_true")
    build(parser.parse_args().stage)
