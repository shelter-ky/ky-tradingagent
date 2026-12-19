"""Run the installed TQQQ minute strategy with the user's existing model settings."""
import json
import msvcrt
import os
from pathlib import Path
import subprocess
import sys


def main():
    root = Path(__file__).resolve().parents[1]
    python = Path(sys.executable)
    config = Path.home()/".tradingagents"
    if not python.is_file():
        sys.exit("未找到股票 Agent 安装目录。")
    config.mkdir(exist_ok=True)
    with (config/"tqqq-minute-launch.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            print("TQQQ 分钟监测已在运行。")
            return 0
        # The user may already have started the same CLI without this launcher.
        probe = r"""$p=Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction Stop |
            Where-Object {$_.CommandLine -match '-m\s+cli\.main\s+--mode\s+intraday\s+--ticker\s+TQQQ(?:\s|$)'}
            if ($p) { Write-Output 'active' }"""
        existing = subprocess.run(["powershell","-NoProfile","-Command",probe], capture_output=True, timeout=15, check=True)
        if existing.stdout.strip() == b"active":
            print("TQQQ 分钟监测已在运行。")
            return 0
        env = {**os.environ, "PYTHONUTF8":"1"}
        prefs = config/"cli_prefs.json"
        if prefs.is_file():
            saved = json.loads(prefs.read_text(encoding="utf-8-sig"))
            for field in ("llm_provider","output_language","quick_think_llm","deep_think_llm","backend_url"):
                if saved.get(field):
                    name = "LLM_BACKEND_URL" if field == "backend_url" else field.upper()
                    env["TRADINGAGENTS_"+name] = saved[field]
        return subprocess.call([python,"-X","utf8","-m","cli.main","--mode","intraday","--ticker","TQQQ"],cwd=root,env=env)


if __name__ == "__main__":
    sys.exit(main())
