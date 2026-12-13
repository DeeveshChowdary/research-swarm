"""OS-owned storage for dashboard API credentials. No shell or plaintext fallback."""

from ctypes import CDLL, POINTER, byref, c_char_p, c_int32, c_uint32, c_void_p, string_at
from pathlib import Path
import json
import sys

from .model import SwarmError, canonical, digest

SERVICE = b"com.research-swarm.provider"
NOT_FOUND = -25300
DUPLICATE = -25299


class Keychain:
    def __init__(self, root: Path):
        self.profile = digest(str(root.resolve()))
        self.security = CDLL("/System/Library/Frameworks/Security.framework/Security")
        self.core = CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        key = [c_void_p, c_uint32, c_char_p, c_uint32, c_char_p]
        self.find = self._function("SecKeychainFindGenericPassword", key + [POINTER(c_uint32), POINTER(c_void_p), POINTER(c_void_p)])
        self.add = self._function("SecKeychainAddGenericPassword", key + [c_uint32, c_void_p, POINTER(c_void_p)])
        self.modify = self._function("SecKeychainItemModifyAttributesAndData", [c_void_p, c_void_p, c_uint32, c_void_p])
        self.delete = self._function("SecKeychainItemDelete", [c_void_p])
        self.free = self._function("SecKeychainItemFreeContent", [c_void_p, c_void_p])
        self.core.CFRelease.argtypes = [c_void_p]
        self.core.CFRelease.restype = None

    def _function(self, name, args):
        call = getattr(self.security, name)
        call.argtypes = args
        call.restype = c_int32
        return call

    def _key(self, name):
        account = f"{self.profile}:{name}".encode()
        return None, len(SERVICE), SERVICE, len(account), account

    @staticmethod
    def _check(status):
        if status != 0:
            raise SwarmError(f"macOS Keychain operation failed (OSStatus {status})")

    def get(self, name):
        size, data = c_uint32(), c_void_p()
        status = self.find(*self._key(name), byref(size), byref(data), None)
        if status == NOT_FOUND:
            return None
        self._check(status)
        try:
            return json.loads(string_at(data, size.value))
        except (ValueError, UnicodeError):
            raise SwarmError("Invalid research-swarm Keychain record") from None
        finally:
            self.free(None, data)

    def put(self, name, value):
        key = self._key(name)
        if value is not None:
            data = canonical(value).encode()
            status = self.add(*key, len(data), data, None)
            if status != DUPLICATE:
                self._check(status)
                return
        item = c_void_p()
        status = self.find(*key, None, None, byref(item))
        if status == NOT_FOUND and value is None:
            return
        self._check(status)
        try:
            self._check(self.delete(item) if value is None else self.modify(item, None, len(data), data))
        finally:
            self.core.CFRelease(item)


def local_store(root):
    return Keychain(root) if sys.platform == "darwin" else None
