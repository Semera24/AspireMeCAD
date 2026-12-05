"""Secure credential storage for CNC Vector Studio on macOS using Keychain.

Migrates legacy plaintext QSettings keys to macOS Keychain and provides
secure store/retrieve/delete operations with zero plaintext preference persistence.
"""

from __future__ import annotations

import logging
import subprocess
import sys
from PySide6.QtCore import QSettings

logger = logging.getLogger(__name__)
SERVICE_NAME = "CNCVectorStudio"
LEGACY_SERVICES = ["CNC Vector Studio", "com.cncvectorstudio.app", "com.cncvectorstudio.Assistant"]


def is_keychain_supported() -> bool:
    """Return True if running on macOS with the security CLI available."""
    if sys.platform != "darwin":
        return False
    try:
        res = subprocess.run(["security", "help"], capture_output=True, timeout=2)
        return res.returncode == 0
    except Exception:
        return False


def get_stored_api_key(provider: str) -> str:
    """Retrieve an API key for 'gemini' or 'openai' from macOS Keychain or environment/QSettings."""
    account = f"{provider.lower()}_api_key"
    if is_keychain_supported():
        # Check primary service name and legacy service names
        for svc in [SERVICE_NAME] + LEGACY_SERVICES:
            for acct_variant in [account, provider.lower()]:
                try:
                    cmd = ["security", "find-generic-password", "-s", svc, "-a", acct_variant, "-w"]
                    res = subprocess.run(cmd, capture_output=True, text=True, timeout=3)
                    if res.returncode == 0 and res.stdout.strip():
                        val = res.stdout.strip()
                        # If found in a legacy service, migrate to primary
                        if svc != SERVICE_NAME:
                            store_api_key(provider, val)
                        return val
                except Exception as e:
                    logger.debug(f"Failed to read {acct_variant} from Keychain ({svc}): {e}")

    # Fallback check on QSettings across possible organization/app names
    for org, app in [("CNCVectorStudio", "Assistant"), ("CNC Vector Studio", "Assistant"), ("CNC Vector Studio", "CNC Vector Studio")]:
        settings = QSettings(org, app)
        legacy_key = str(settings.value(f"{provider.lower()}_api_key", "") or "").strip()
        if legacy_key:
            return legacy_key
        legacy_key2 = str(settings.value(f"{provider.lower()}_key", "") or "").strip()
        if legacy_key2:
            return legacy_key2

    return ""


def store_api_key(provider: str, api_key: str) -> bool:
    """Store an API key securely in macOS Keychain and remove any legacy QSettings copy."""
    account = f"{provider.lower()}_api_key"
    key = api_key.strip()
    if not key:
        return delete_api_key(provider)

    success = False
    if is_keychain_supported():
        try:
            cmd = ["security", "add-generic-password", "-s", SERVICE_NAME, "-a", account, "-w", key, "-U"]
            res = subprocess.run(cmd, capture_output=True, timeout=3)
            if res.returncode == 0:
                success = True
        except Exception as e:
            logger.warning(f"Keychain storage failed for {account}: {e}")

    # Remove any plaintext copy from QSettings
    settings = QSettings("CNCVectorStudio", "Assistant")
    if settings.contains(account):
        settings.remove(account)
        settings.sync()

    return success


def delete_api_key(provider: str) -> bool:
    """Remove an API key from macOS Keychain and QSettings."""
    account = f"{provider.lower()}_api_key"
    if is_keychain_supported():
        try:
            cmd = ["security", "delete-generic-password", "-s", SERVICE_NAME, "-a", account]
            subprocess.run(cmd, capture_output=True, timeout=3)
        except Exception:
            pass

    settings = QSettings("CNCVectorStudio", "Assistant")
    if settings.contains(account):
        settings.remove(account)
        settings.sync()
    return True


def migrate_legacy_keys_to_keychain() -> None:
    """Safely migrate any existing plaintext keys from QSettings into macOS Keychain."""
    if not is_keychain_supported():
        return
    settings = QSettings("CNCVectorStudio", "Assistant")
    for prov in ("gemini", "openai"):
        account = f"{prov}_api_key"
        legacy_val = str(settings.value(account, "") or "").strip()
        if legacy_val:
            try:
                # Store in keychain
                cmd = ["security", "add-generic-password", "-s", SERVICE_NAME, "-a", account, "-w", legacy_val, "-U"]
                res = subprocess.run(cmd, capture_output=True, timeout=3)
                if res.returncode == 0:
                    # Verify readback before deleting legacy copy
                    check_cmd = ["security", "find-generic-password", "-s", SERVICE_NAME, "-a", account, "-w"]
                    verify_res = subprocess.run(check_cmd, capture_output=True, text=True, timeout=3)
                    if verify_res.returncode == 0 and verify_res.stdout.strip() == legacy_val:
                        settings.remove(account)
                        settings.sync()
                        logger.info(f"Successfully migrated {prov} API key to macOS Keychain.")
            except Exception as exc:
                logger.warning(f"Keychain migration skipped for {prov}: {exc}")

