"""The API key in the operating system's own secret store, through what the system already has:
macOS Keychain (the `security` tool), Windows Credential Manager (advapi32 through ctypes), Linux Secret Service
(the `secret-tool` command from libsecret, which talks to GNOME Keyring or KWallet). Nothing to install.
"""
import getpass, os, shutil, subprocess, sys


def get(service, account):
    """(key, where), or (None, why there is none)."""
    if sys.platform == "darwin":
        r = subprocess.run(["security", "find-generic-password", "-s", service, "-a", account, "-w"],
                           capture_output=True, text=True)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip(), f"macOS Keychain ({service} / {account})"
        return None, f"no key in the macOS Keychain under {service} / {account}"
    if os.name == "nt":
        k = _win_read(f"{service}:{account}")
        return (k, f"Windows Credential Manager ({service}:{account})") if k else \
            (None, f"no key in the Windows Credential Manager under {service}:{account}")
    if not shutil.which("secret-tool"):
        return None, "no secret-tool on this system (install libsecret-tools, or use the environment variable)"
    r = subprocess.run(["secret-tool", "lookup", "service", service, "account", account], capture_output=True, text=True)
    if r.returncode == 0 and r.stdout.strip():
        return r.stdout.strip(), f"Secret Service ({service} / {account})"
    return None, f"no key in the Secret Service under {service} / {account}"


def set_interactive(service, account):
    """Ask for the key on the terminal, without echo, and store it. Returns a line for the user."""
    if sys.platform == "darwin":  # security asks for it itself, so the key never appears in a process list
        print("Paste the Anthropic API key when asked (twice); it is not shown.")
        r = subprocess.run(["security", "add-generic-password", "-U", "-s", service, "-a", account, "-w"])
        if r.returncode:
            sys.exit("the Keychain did not store the key")
        return f"stored in the macOS Keychain as {service} / {account}"
    k = getpass.getpass("Anthropic API key (from console.anthropic.com, not shown): ").strip()
    if not k.startswith("sk-ant-"):
        sys.exit("that doesn't look like an Anthropic API key (they start with sk-ant-); nothing stored")
    if os.name == "nt":
        _win_write(f"{service}:{account}", k)
        return f"stored in the Windows Credential Manager as {service}:{account}"
    if not shutil.which("secret-tool"):
        sys.exit("no secret-tool here: install libsecret-tools (Debian/Ubuntu) or libsecret (Fedora/Arch), "
                 "or set the key in an environment variable instead")
    r = subprocess.run(["secret-tool", "store", "--label", f"{service} API key", "service", service, "account", account],
                       input=k, text=True)  # on stdin, not in the argument list
    if r.returncode:
        sys.exit("the Secret Service did not store the key (is a keyring daemon running and unlocked?)")
    return f"stored in the Secret Service as {service} / {account}"


def delete(service, account):
    if sys.platform == "darwin":
        subprocess.run(["security", "delete-generic-password", "-s", service, "-a", account], capture_output=True)
    elif os.name == "nt":
        _win_delete(f"{service}:{account}")
    elif shutil.which("secret-tool"):
        subprocess.run(["secret-tool", "clear", "service", service, "account", account], capture_output=True)


# ---------------------------------------------------------------- Windows Credential Manager, through ctypes

def _win():
    import ctypes
    from ctypes import wintypes

    class CREDENTIAL(ctypes.Structure):
        _fields_ = [("Flags", wintypes.DWORD), ("Type", wintypes.DWORD), ("TargetName", wintypes.LPWSTR),
                    ("Comment", wintypes.LPWSTR), ("LastWritten", wintypes.FILETIME),
                    ("CredentialBlobSize", wintypes.DWORD), ("CredentialBlob", ctypes.POINTER(ctypes.c_char)),
                    ("Persist", wintypes.DWORD), ("AttributeCount", wintypes.DWORD), ("Attributes", ctypes.c_void_p),
                    ("TargetAlias", wintypes.LPWSTR), ("UserName", wintypes.LPWSTR)]

    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    adv.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.POINTER(CREDENTIAL))]
    adv.CredWriteW.argtypes = [ctypes.POINTER(CREDENTIAL), wintypes.DWORD]
    adv.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    adv.CredFree.argtypes = [ctypes.c_void_p]
    return ctypes, adv, CREDENTIAL


CRED_TYPE_GENERIC, CRED_PERSIST_LOCAL_MACHINE = 1, 2


def _win_read(target):
    ctypes, adv, CREDENTIAL = _win()
    p = ctypes.POINTER(CREDENTIAL)()
    if not adv.CredReadW(target, CRED_TYPE_GENERIC, 0, ctypes.byref(p)):
        return None
    try:
        c = p.contents
        return ctypes.string_at(c.CredentialBlob, c.CredentialBlobSize).decode("utf-8").strip() or None
    finally:
        adv.CredFree(p)


def _win_write(target, secret):
    ctypes, adv, CREDENTIAL = _win()
    blob = secret.encode("utf-8")
    c = CREDENTIAL()
    c.Type, c.TargetName, c.Persist = CRED_TYPE_GENERIC, target, CRED_PERSIST_LOCAL_MACHINE
    c.CredentialBlobSize, c.CredentialBlob = len(blob), ctypes.cast(ctypes.create_string_buffer(blob, len(blob)),
                                                                     ctypes.POINTER(ctypes.c_char))
    c.UserName = target.split(":", 1)[-1]
    if not adv.CredWriteW(ctypes.byref(c), 0):
        raise OSError(ctypes.get_last_error(), "CredWriteW failed")


def _win_delete(target):
    ctypes, adv, _ = _win()
    adv.CredDeleteW(target, CRED_TYPE_GENERIC, 0)
