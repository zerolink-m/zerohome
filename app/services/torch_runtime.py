"""Configure optional PyTorch backends before loading the first model."""

from threading import Lock

_lock = Lock()
_configured = False


def configure_torch() -> None:
    global _configured
    with _lock:
        if _configured:
            return

        from torch.backends import nnpack

        # Probe once. On unsupported CPUs the probe emits a native warning.
        # Disabling the unavailable backend avoids probing on every inference.
        if not nnpack.is_available():
            nnpack.set_flags(False)
        _configured = True
