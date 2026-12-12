# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 SMC Mixer Control contributors
"""Undocumented Windows audio policy interfaces (what EarTrumpet and SoundVolumeView use).

- set_default_endpoint(): IPolicyConfig::SetDefaultEndpoint (stable since Vista, via pycaw).
- set_app_endpoint(): IAudioPolicyConfigFactory::SetPersistedDefaultAudioEndpoint, the
  per-app output of Settings > System > Sound > Volume mixer. It applies to a whole
  process (all its sessions) and Windows remembers it. Its interface ID changed in
  Windows 10 21H2; both are tried. If neither works, PerAppUnavailable is raised and the
  rest of the app carries on.

Call from a thread that has initialised COM (the audio worker thread, MTA).
"""

from __future__ import annotations

import ctypes
import logging
from ctypes import POINTER, c_void_p
from ctypes.wintypes import UINT

log = logging.getLogger(__name__)

E_RENDER, E_CAPTURE = 0, 1
ROLES = (0, 1, 2)  # eConsole, eMultimedia, eCommunications
APP_ROLES = (0, 1)  # what Windows' own volume mixer sets per app

AUDIO_POLICY_CLASS = "Windows.Media.Internal.AudioPolicyConfig"
# The vtable layout is the same for both; the IID changed with Windows 10 21H2.
FACTORY_IIDS = ("{ab3d4648-e242-459f-b02f-541c70306324}",   # Windows 10 21H2+, Windows 11
                "{2a59116d-6c4f-45e0-a74f-707e3fef9258}")   # Windows 10 1803 - 21H1
MMDEVAPI_TOKEN = "\\\\?\\SWD#MMDEVAPI#"
DEVINTERFACE_AUDIO_RENDER = "#{e6327cad-dcec-4949-ae8a-991e976a79d2}"
DEVINTERFACE_AUDIO_CAPTURE = "#{2eef81be-33fa-4800-9670-1cd474972c3f}"


class PerAppUnavailable(RuntimeError):
    pass


def persisted_device_id(endpoint_id: str, flow: int = E_RENDER) -> str:
    """Endpoint ID ("{0.0.0.00000000}.{guid}") -> the device interface path the factory expects."""
    suffix = DEVINTERFACE_AUDIO_RENDER if flow == E_RENDER else DEVINTERFACE_AUDIO_CAPTURE
    return f"{MMDEVAPI_TOKEN}{endpoint_id}{suffix}"


# --------------------------------------------------------- default device

_policy_config = None


def set_default_endpoint(endpoint_id: str, roles=ROLES):
    global _policy_config
    import comtypes
    from pycaw.api.policyconfig import IPolicyConfig
    from pycaw.constants import CLSID_CPolicyConfigClient

    if _policy_config is None:
        _policy_config = comtypes.CoCreateInstance(CLSID_CPolicyConfigClient, IPolicyConfig, comtypes.CLSCTX_ALL)
    for role in roles:
        _policy_config.SetDefaultEndpoint(endpoint_id, role)


# ----------------------------------------------------------- per-app output

def _factory_interface(iid: str):
    from ctypes import HRESULT  # Windows only

    from comtypes import COMMETHOD, GUID, IUnknown

    methods = [COMMETHOD([], HRESULT, f"_IInspectable{i}") for i in range(3)]  # GetIids, ...
    # add/remove_CtxVolumeChange, ..., add/remove_ChatContextChanged: 19 methods we don't call
    methods += [COMMETHOD([], HRESULT, f"_unused{i}") for i in range(19)]
    methods += [
        COMMETHOD([], HRESULT, "SetPersistedDefaultAudioEndpoint",
                  (["in"], UINT, "processId"), (["in"], UINT, "flow"), (["in"], UINT, "role"),
                  (["in"], c_void_p, "deviceId")),  # HSTRING, NULL = back to the system default
        COMMETHOD([], HRESULT, "GetPersistedDefaultAudioEndpoint",
                  (["in"], UINT, "processId"), (["in"], UINT, "flow"), (["in"], UINT, "role"),
                  (["out"], POINTER(c_void_p), "deviceId")),
        COMMETHOD([], HRESULT, "ClearAllPersistedApplicationDefaultEndpoints"),
    ]
    return type("IAudioPolicyConfigFactory", (IUnknown,), {"_iid_": GUID(iid), "_methods_": methods})


class _HString:
    """A WinRT HSTRING for the duration of a with-block."""

    def __init__(self, text: str | None):
        self.text = text
        self.handle = c_void_p()

    def __enter__(self):
        if self.text:
            hr = _combase().WindowsCreateString(self.text, len(self.text), ctypes.byref(self.handle))
            if hr < 0:
                raise OSError(f"WindowsCreateString failed: {hr & 0xFFFFFFFF:#010x}")
        return self.handle

    def __exit__(self, *exc):
        if self.handle:
            _combase().WindowsDeleteString(self.handle)
        return False


_combase_dll = None


def _combase():
    global _combase_dll
    if _combase_dll is None:
        d = ctypes.WinDLL("combase")
        d.WindowsCreateString.argtypes = [ctypes.c_wchar_p, UINT, POINTER(c_void_p)]
        d.WindowsCreateString.restype = ctypes.c_long
        d.WindowsDeleteString.argtypes = [c_void_p]
        d.WindowsDeleteString.restype = ctypes.c_long
        d.RoGetActivationFactory.argtypes = [c_void_p, c_void_p, c_void_p]  # HSTRING, REFIID, void**
        d.RoGetActivationFactory.restype = ctypes.c_long
        _combase_dll = d
    return _combase_dll


_factory = None
_factory_error: str | None = None


def _get_factory():
    global _factory, _factory_error
    if _factory is not None:
        return _factory
    if _factory_error is not None:
        raise PerAppUnavailable(_factory_error)
    errors = []
    for iid in FACTORY_IIDS:
        iface = _factory_interface(iid)
        ptr = POINTER(iface)()
        try:
            with _HString(AUDIO_POLICY_CLASS) as cls:
                hr = _combase().RoGetActivationFactory(cls, ctypes.byref(iface._iid_), ctypes.byref(ptr))
        except OSError as e:
            errors.append(str(e))
            continue
        if hr >= 0 and ptr:
            log.info("Per-app output switching available (IAudioPolicyConfigFactory %s)", iid)
            _factory = ptr
            return _factory
        errors.append(f"{iid}: {hr & 0xFFFFFFFF:#010x}")
    _factory_error = "IAudioPolicyConfigFactory not available (" + "; ".join(errors) + ")"
    log.warning("Per-app output switching unavailable: %s", _factory_error)
    raise PerAppUnavailable(_factory_error)


def set_app_endpoint(pid: int, endpoint_id: str | None, flow: int = E_RENDER):
    """Send process `pid` to an endpoint; None/"" = follow the system default again."""
    factory = _get_factory()
    with _HString(persisted_device_id(endpoint_id, flow) if endpoint_id else None) as hs:
        for role in APP_ROLES:
            factory.SetPersistedDefaultAudioEndpoint(pid, flow, role, hs)
