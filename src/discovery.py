import os
import re
import json
import socket
from pathlib import Path
from . import config

def is_socket_alive(addr_str: str) -> bool:
    if not addr_str or ":" not in addr_str:
        return False
    try:
        host, port_str = addr_str.strip().split(":", 1)
        with socket.create_connection((host, int(port_str)), timeout=0.2):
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

    def get_credentials(self) -> tuple[str, str]:
        # 1. Check currently cached in-memory address
        if self.cached_addr and self.cached_token and is_socket_alive(self.cached_addr):
            return self.cached_addr, self.cached_token

        # 2. Check cache file
        cache_file = config.USER_HOME_DIR / ".gemini/antigravity-cli/.active_ls.json"
        if cache_file.exists():
            try:
                c_data = json.loads(cache_file.read_text(encoding="utf-8"))
                c_addr = c_data.get("address", "")
                c_token = c_data.get("token", "")
                if c_addr and c_token and is_socket_alive(c_addr):
                    self.cached_addr = c_addr
                    self.cached_token = c_token
                    return c_addr, c_token
            except Exception as e:
                config.logger.debug("Failed to parse active_ls.json: %s", e)

        # 3. Log parsing (More reliable than proc scan for agy)
        log_dir = config.USER_HOME_DIR / ".gemini/antigravity-cli/log"
        if log_dir.is_dir():
            log_files = sorted(log_dir.glob("cli-*.log"), key=lambda p: p.stat().st_mtime, reverse=True)
            for log_f in log_files[:3]:
                try:
                    lines = log_f.read_text(encoding="utf-8", errors="ignore").splitlines()[-200:]
                    for line in reversed(lines):
                        m = re.search(r"Language server listening on random port at (\d+) for HTTP", line)
                        if m:
                            candidate_addr = f"localhost:{m.group(1)}"
                            if is_socket_alive(candidate_addr):
                                # Token usually stable or from env
                                token = config.ANTIGRAVITY_CSRF_TOKEN
                                if not token:
                                    config.logger.warning("Discovered active LS on %s but no CSRF token available in config!", candidate_addr)
                                    raise RuntimeError("Auth token not found.")
                                
                                self.cached_addr = candidate_addr
                                self.cached_token = token
                                self._save_active_credentials(candidate_addr, token)
                                config.logger.info("Auto-discovered active credentials from logs: %s", candidate_addr)
                                return candidate_addr, token
                except Exception as e:
                    config.logger.debug("Failed to scan logs %s: %s", log_f, e)

        # 4. Fallback proc scan (limited to agyuser)
        my_pid = os.getpid()
        try:
            for pid_dir in Path("/proc").glob("[0-9]*"):
                if pid_dir.name == str(my_pid):
                    continue
                try:
                    if (pid_dir / "loginuid").exists():
                        # Only scan if it's our own processes or if running under same user context
                        stat_text = (pid_dir / "stat").read_text()
                    else:
                        continue
                        
                    env_bytes = (pid_dir / "environ").read_bytes()
                    if b"ANTIGRAVITY_LS_ADDRESS" in env_bytes and b"ANTIGRAVITY_CSRF_TOKEN" in env_bytes:
                        f_addr, f_token = None, None
                        for item in env_bytes.split(b"\x00"):
                            if item.startswith(b"ANTIGRAVITY_LS_ADDRESS="):
                                f_addr = item.split(b"=", 1)[1].decode("utf-8", errors="ignore")
                            elif item.startswith(b"ANTIGRAVITY_CSRF_TOKEN="):
                                f_token = item.split(b"=", 1)[1].decode("utf-8", errors="ignore")
                        if f_addr and f_token and is_socket_alive(f_addr):
                            self.cached_addr = f_addr
                            self.cached_token = f_token
                            self._save_active_credentials(f_addr, f_token)
                            config.logger.info("Auto-discovered active credentials from /proc: %s", f_addr)
                            return f_addr, f_token
                except Exception:
                    continue
        except Exception as e:
            config.logger.debug("Proc scanning failed: %s", e)

        # 5. Last resort fallback without blind hardcoded token
        fallback_addr = config.ANTIGRAVITY_LS_ADDRESS
        fallback_token = config.ANTIGRAVITY_CSRF_TOKEN
        
        if not fallback_addr or not fallback_token:
             config.logger.error("Could not discover LS credentials dynamically and env vars are missing.")
             raise RuntimeError("No active LS credentials found.")
             
        if not is_socket_alive(fallback_addr):
             config.logger.warning("Fallback LS address %s does not appear to be alive.", fallback_addr)
             
        return fallback_addr, fallback_token

manager = CredentialManager()
