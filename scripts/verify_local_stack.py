"""Local Stack Smoke Test & Verification Script.

Executes checks for:
1. NVIDIA GPU / CUDA status via nvidia-smi.
2. Ollama connectivity and model availability.
3. Python environment and core imports.
4. Local storage accessibility.
"""

import os
import shutil
import subprocess
import sys


def check_gpu():
    print("=" * 60)
    print("1. Checking NVIDIA GPU & CUDA")
    print("=" * 60)
    try:
        res = subprocess.run(
            ["nvidia-smi"],
            capture_output=True,
            text=True,
            check=True
        )
        print("nvidia-smi Output:")
        for line in res.stdout.strip().split("\n")[:10]:
            print(f"  {line}")
        print("  [SUCCESS] NVIDIA GPU Detected.")
        return True
    except (subprocess.CalledProcessError, FileNotFoundError) as e:
        print(f"  [WARNING] nvidia-smi failed: {e}")
        return False


def check_ollama():
    print("\n" + "=" * 60)
    print("2. Checking Ollama Local Model Service")
    print("=" * 60)
    ollama_path = shutil.which("ollama")
    if not ollama_path:
        print("  [INFO] 'ollama' CLI is not found in PATH.")
        print("  To run local models, download and install Ollama from https://ollama.com/download")
        return False
    try:
        res = subprocess.run(["ollama", "list"], capture_output=True, text=True, check=True)
        print("  Available Ollama Models:")
        for line in res.stdout.strip().split("\n"):
            print(f"    {line}")
        return True
    except Exception as e:
        print(f"  [WARNING] Could not connect to Ollama daemon: {e}")
        return False


def check_python_environment():
    print("\n" + "=" * 60)
    print("3. Checking Python Environment & Tooling")
    print("=" * 60)
    print(f"  Python Version: {sys.version}")
    print(f"  Python Executable: {sys.executable}")
    
    modules = ["pydantic", "fastapi", "sqlalchemy", "httpx"]
    for m in modules:
        try:
            mod = __import__(m)
            ver = getattr(mod, "__version__", "installed")
            print(f"  [OK] Module '{m}' version {ver}")
        except ImportError:
            print(f"  [NOT INSTALLED] Module '{m}'")


def check_storage_paths():
    print("\n" + "=" * 60)
    print("4. Checking Local Storage Structure")
    print("=" * 60)
    paths = ["data/raw", "data/processed", "data/indexes"]
    for p in paths:
        os.makedirs(p, exist_ok=True)
        print(f"  [OK] Storage path exists: {p}")


if __name__ == "__main__":
    check_gpu()
    check_ollama()
    check_python_environment()
    check_storage_paths()
    print("\n" + "=" * 60)
    print("Verification Completed.")
    print("=" * 60)
