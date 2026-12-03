import ctypes
from ctypes import wintypes
import os

from riftlab.config import Credentials


TARGET = "RiftLab/RiotDevelopmentKey"


class Credential(ctypes.Structure):
    _fields_ = [
        ("Flags", wintypes.DWORD), ("Type", wintypes.DWORD), ("TargetName", wintypes.LPWSTR),
        ("Comment", wintypes.LPWSTR), ("LastWritten", wintypes.FILETIME),
        ("CredentialBlobSize", wintypes.DWORD), ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
        ("Persist", wintypes.DWORD), ("AttributeCount", wintypes.DWORD), ("Attributes", ctypes.c_void_p),
        ("TargetAlias", wintypes.LPWSTR), ("UserName", wintypes.LPWSTR),
    ]


def library():
    if os.name != "nt":
        raise ValueError("The desktop credential store requires Windows.")
    native = ctypes.WinDLL("Advapi32", use_last_error=True)
    native.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                ctypes.POINTER(ctypes.POINTER(Credential))]
    native.CredReadW.restype = wintypes.BOOL
    native.CredWriteW.argtypes = [ctypes.POINTER(Credential), wintypes.DWORD]
    native.CredWriteW.restype = wintypes.BOOL
    native.CredFree.argtypes = [ctypes.c_void_p]
    native.CredFree.restype = None
    return native


def read_key():
    native = library()
    result = ctypes.POINTER(Credential)()
    if not native.CredReadW(TARGET, 1, 0, ctypes.byref(result)):
        if ctypes.get_last_error() == 1168:
            raise ValueError("Save a Riot API key in Windows Credential Manager from Settings.")
        raise OSError("Windows Credential Manager could not read the Riot key.")
    try:
        record = result.contents
        key = ctypes.string_at(record.CredentialBlob, record.CredentialBlobSize).decode("utf-16-le")
        return Credentials(key=key)
    finally:
        native.CredFree(result)


def write_key(key):
    key = key.strip()
    if not key or len(key) > 256 or not key.isascii() or any(ord(char) < 33 or ord(char) > 126 for char in key):
        raise ValueError("Enter a valid Riot API key.")
    native = library()
    raw = key.encode("utf-16-le")
    blob = (ctypes.c_ubyte * len(raw)).from_buffer_copy(raw)
    record = Credential(Type=1, TargetName=TARGET, CredentialBlobSize=len(raw), CredentialBlob=blob,
                        Persist=2, UserName="RiftLab")
    try:
        if not native.CredWriteW(ctypes.byref(record), 0):
            raise OSError("Windows Credential Manager could not save the Riot key.")
    finally:
        ctypes.memset(blob, 0, len(raw))


def prompt_window():
    from tkinter import Tk, messagebox, simpledialog

    root = Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        key = simpledialog.askstring("RiftLab credentials", "Riot API key", show="*", parent=root)
        if key is None:
            return 2
        try:
            write_key(key)
        except (OSError, ValueError) as exc:
            messagebox.showerror("RiftLab credentials", str(exc), parent=root)
            return 1
        return 0
    finally:
        root.destroy()
