"""Best-effort local Ollama startup; never changes SQL server or connects externally."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from urllib.parse import urlsplit
from urllib.request import urlopen

from dotenv import load_dotenv

load_dotenv()
host_url = os.getenv('OLLAMA_HOST', 'http://127.0.0.1:11434').rstrip('/')
url = urlsplit(host_url)

def healthy() -> bool:
    try:
        with urlopen(host_url + '/api/tags', timeout=2) as response:
            return response.status == 200
    except Exception:
        return False


def main() -> int:
    if healthy():
        print(f'Ollama ready: {host_url}')
        return 0
    # Never start a process to service a non-loopback URL.
    if url.hostname not in {'127.0.0.1', 'localhost', '::1'}:
        print(f'Ollama is unavailable at {host_url}; check the remote service/OLLAMA_HOST.')
        return 1
    executable = shutil.which('ollama')
    if not executable and os.name == 'nt':
        program = Path(os.environ.get('LOCALAPPDATA', '')) / 'Programs' / 'Ollama' / 'ollama.exe'
        if program.is_file():
            executable = str(program)
    if not executable:
        print('Ollama is not running or not found. Install Ollama or launch the Ollama desktop app.')
        return 1
    print('Starting local Ollama service...')
    try:
        options = {'creationflags': subprocess.CREATE_NEW_CONSOLE} if os.name == 'nt' else {'start_new_session': True, 'stdout': subprocess.DEVNULL, 'stderr': subprocess.DEVNULL}
        subprocess.Popen([executable, 'serve'], **options)
    except OSError as exc:
        print(f'Could not start local Ollama: {type(exc).__name__}')
        return 1
    for _ in range(20):
        if healthy():
            print(f'Ollama ready: {host_url}')
            return 0
        time.sleep(1)
    print(f'Ollama did not become ready at {host_url}. Check the Ollama service logs.')
    return 1

if __name__ == '__main__':
    sys.exit(main())
