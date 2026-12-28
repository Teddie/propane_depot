"""Device identity and signed forms for the Propane Depot app protocol."""

from __future__ import annotations

import base64
import hashlib
import secrets
import string
import time
from dataclasses import dataclass
from typing import Any

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from .const import APP_TOKEN, APP_VERSION, BUILD_NUMBER, BUILD_TOKEN


def _random_text(length: int) -> str:
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


def _encode_int(value: int) -> str:
    raw = value.to_bytes((value.bit_length() + 7) // 8, "big")
    return base64.b64encode(raw).decode("ascii")


def _sign(key: rsa.RSAPrivateKey, *parts: str) -> str:
    message = "!".join(parts).encode()
    signature = key.sign(message, padding.PKCS1v15(), hashes.SHA256())
    return base64.b64encode(signature).decode("ascii")


@dataclass(repr=False)
class AuthState:
    """JSON-serializable credentials kept with one Home Assistant config entry."""

    private_key: str = ""
    uuid: str = ""
    key_id: str = ""
    device_id: str = ""
    session_name: str = ""
    session_id: str = ""
    cookie: str = ""
    expires_at: float = 0

    @property
    def session_valid(self) -> bool:
        """Return whether we can attempt a request with the saved session."""
        return bool(
            self.session_name
            and self.session_id
            and self.cookie
            and self.expires_at > time.time()
        )

    def clear_session(self) -> None:
        """Forget the session without discarding the registered device."""
        self.session_name = self.session_id = self.cookie = ""
        self.expires_at = 0

    def clear_device(self) -> None:
        """Discard a device only following explicit rejection from the server."""
        self.private_key = self.uuid = self.key_id = self.device_id = ""

    def _key(self) -> rsa.RSAPrivateKey:
        key = serialization.load_pem_private_key(self.private_key.encode(), None)
        if not isinstance(key, rsa.RSAPrivateKey):
            raise TypeError("Expected an RSA device key")
        return key

    def registration_payload(self) -> dict[str, Any]:
        """Create the device key once, including across registration retries."""
        if not self.private_key:
            # The app protocol specifies a 1024-bit modulus.
            key = rsa.generate_private_key(public_exponent=65537, key_size=1024)
            self.private_key = key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            ).decode("ascii")
            self.uuid = _random_text(22)
        else:
            key = self._key()

        info = {
            "cordova": "0.0",
            "model": "Home Assistant",
            "platform": "python",
            "uuid": self.uuid,
            "version": "1",
            "manufacturer": "Home Assistant",
            "is_virtual": "0",
            "serial": "0",
        }
        pairs = ",".join(f"{k}={v}" for k, v in sorted(info.items()))
        fingerprint = hashlib.sha256(pairs.encode()).hexdigest()
        nonce, ts = _random_text(16), int(time.time())
        if self.key_id:
            registration = {"pubkey_id": self.key_id}
            suffix = [self.key_id]
        else:
            numbers = key.public_key().public_numbers()
            public = f"{_encode_int(numbers.n)}!{_encode_int(numbers.e)}!{key.key_size}"
            registration = {"registerKey": "1", "pub": public, "uuid": self.uuid}
            suffix = [public, self.uuid]
        return {
            "info": info,
            "hash": fingerprint,
            "nonce": nonce,
            "ts": ts,
            "sig": _sign(key, nonce, str(ts), fingerprint, *suffix),
            "siteId": "1",
            "revision": "3",
            **registration,
        }

    def login_form(self, email: str, password: str) -> dict[str, str]:
        """Sign a login using the registered device and a fresh nonce."""
        nonce = _random_text(16)
        return {
            "action": "login",
            "username": email,
            "password": password,
            "deviceId": self.device_id,
            "pubkey_id": self.key_id,
            "nonce": nonce,
            "sig": _sign(
                self._key(), nonce, email, password, APP_TOKEN, BUILD_TOKEN, "0"
            ),
            "app_version": APP_VERSION,
            "build_number": BUILD_NUMBER,
        }
