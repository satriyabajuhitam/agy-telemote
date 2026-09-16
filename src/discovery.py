import os
import re
import json
import socket
from pathlib import Path
from . import config

import urllib.request
import urllib.error

def is_socket_alive(addr_str: str) -> bool:
    if not addr_str or ":" not in addr_str:
        return False
    try:
        host, port_str = addr_str.strip().split(":", 1)
        with socket.create_connection((host, int(port_str)), timeout=0.2):
            return True
    except Exception:
        return False

def is_credentials_valid(addr: str, token: str) -> bool:
    if not addr or not token or not is_socket_alive(addr):
        return False
    try:
        url = f"http://{addr}/exa.language_server_pb.LanguageServerService/GetConversationMetadata"
        req = urllib.request.Request(
            url,
            data=b'{"conversation_id":"probe-check"}',
            headers={
                "Content-Type": "application/json",
                "x-codeium-csrf-token": token,
                "Connect-Protocol-Version": "1",
            },
            method="POST"
        )
        with urllib.request.urlopen(req, timeout=0.8) as resp:
            return resp.status == 200
    except urllib.error.HTTPError as e:
        if e.code == 401:
            return False
        return True
    except Exception:
        return False

class CredentialManager:
    def __init__(self):
        self.cached_addr = config.ANTIGRAVITY_LS_ADDRESS
        self.cached_token = config.ANTIGRAVITY_CSRF_TOKEN

    def _save_active_credentials(self, addr: str, token: str) -> None:
        try:
            cache_file = config.USER_HOME_DIR / ".gemini/antigravity-cli/.active_ls.json"
            cache_file.write_text(json.dumps({"address": addr, "token": token}), encoding="utf-8")
        except Exception as e:
            config.logger.debug("Failed to save credentials to cache: %s", e)

        # Update .env file so subsequent restarts inherit the active token
        try:
            env_file = config.BASE_DIR / ".env"
            if env_file.exists():
                content = env_file.read_text(encoding="utf-8")
                content = re.sub(r'ANTIGRAVITY_LS_ADDRESS=.*', f'ANTIGRAVITY_LS_ADDRESS="{addr}"', content)
                content = re.sub(r'ANTIGRAVITY_CSRF_TOKEN=.*', f'ANTIGRAVITY_CSRF_TOKEN="{token}"', content)
                env_file.write_text(content, encoding="utf-8")
        except Exception as e:
            config.logger.debug("Failed to sync .env: %s", e)

    def get_credentials(self, force_refresh: bool = False) -> tuple[str, str]:
        # 1. In-memory cache validation
        if not force_refresh and self.cached_addr and self.cached_token:
            if is_credentials_valid(self.cached_addr, self.cached_token):
                return self.cached_addr, self.cached_token

        # 2. Check current process environment
        env_addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
        env_token = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
        if env_addr and env_token and is_credentials_valid(env_addr, env_token):
            self.cached_addr = env_addr
            self.cached_token = env_token
            self._save_active_credentials(env_addr, env_token)
            return env_addr, env_token

        # 3. Check .active_ls.json cache file
        cache_file = config.USER_HOME_DIR / ".gemini/antigravity-cli/.active_ls.json"
        if cache_file.exists():
            try:
                c_data = json.loads(cache_file.read_text(encoding="utf-8"))
                c_addr = c_data.get("address", "")
                c_token = c_data.get("token", "")
                if c_addr and c_token and is_credentials_valid(c_addr, c_token):
                    self.cached_addr = c_addr
                    self.cached_token = c_token
                    return c_addr, c_token
            except Exception as e:
                config.logger.debug("Failed to parse active_ls.json: %s", e)

        # 4. Scan /proc/*/environ across active processes
        my_pid = os.getpid()
        candidate_ports = set()
        candidate_tokens = set()

        # Seed known tokens
        if config.ANTIGRAVITY_CSRF_TOKEN:
            candidate_tokens.add(config.ANTIGRAVITY_CSRF_TOKEN)

        try:
            for pid_dir in sorted(Path("/proc").glob("[0-9]*"), key=lambda p: int(p.name), reverse=True):
                if pid_dir.name == str(my_pid):
                    continue
                try:
                    env_bytes = (pid_dir / "environ").read_bytes()
                    if b"ANTIGRAVITY_LS_ADDRESS" in env_bytes or b"ANTIGRAVITY_CSRF_TOKEN" in env_bytes:
                        f_addr, f_token = None, None
                        for item in env_bytes.split(b"\x00"):
                            if item.startswith(b"ANTIGRAVITY_LS_ADDRESS="):
                                f_addr = item.split(b"=", 1)[1].decode("utf-8", errors="ignore")
                            elif item.startswith(b"ANTIGRAVITY_CSRF_TOKEN="):
                                f_token = item.split(b"=", 1)[1].decode("utf-8", errors="ignore")
                        if f_addr:
                            candidate_ports.add(f_addr)
                        if f_token:
                            candidate_tokens.add(f_token)
                        if f_addr and f_token and is_credentials_valid(f_addr, f_token):
                            self.cached_addr = f_addr
                            self.cached_token = f_token
                            self._save_active_credentials(f_addr, f_token)
                            config.logger.info("Auto-discovered active credentials from /proc: %s", f_addr)
                            return f_addr, f_token
                except Exception:
                    continue
        except Exception as e:
            config.logger.debug("Proc scanning error: %s", e)

        # 5. Scan recent CLI logs for active port
        log_dir = config.USER_HOME_DIR / ".gemini/antigravity-cli/log"
        if log_dir.is_dir():
            log_files = sorted(log_dir.glob("cli-*.log"), key=lambda p: p.stat().st_mtime, reverse=True)
            for log_f in log_files[:3]:
                try:
                    lines = log_f.read_text(encoding="utf-8", errors="ignore").splitlines()[-200:]
                    for line in reversed(lines):
                        m = re.search(r"Language server listening on random port at (\d+) for HTTP", line)
                        if m:
                            candidate_ports.add(f"localhost:{m.group(1)}")
                except Exception as e:
                    config.logger.debug("Log scan error: %s", e)

        # Cross-test any candidate ports with candidate tokens
        for p in candidate_ports:
            for t in candidate_tokens:
                if is_credentials_valid(p, t):
                    self.cached_addr = p
                    self.cached_token = t
                    self._save_active_credentials(p, t)
                    config.logger.info("Successfully matched active credentials: %s", p)
                    return p, t

        # 6. Fallback from config if valid
        if config.ANTIGRAVITY_LS_ADDRESS and config.ANTIGRAVITY_CSRF_TOKEN:
            if is_credentials_valid(config.ANTIGRAVITY_LS_ADDRESS, config.ANTIGRAVITY_CSRF_TOKEN):
                self.cached_addr = config.ANTIGRAVITY_LS_ADDRESS
                self.cached_token = config.ANTIGRAVITY_CSRF_TOKEN
                return self.cached_addr, self.cached_token

        config.logger.error("Could not discover valid LS credentials dynamically.")
        raise RuntimeError("No active LS credentials found or CSRF token is invalid.")

manager = CredentialManager()
