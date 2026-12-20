import base64
import struct
import time

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from nacl.public import PublicKey, SealedBox

TAG = "#PWD_BROWSER"
VERSION = 5

# ---------------------------------------------------------------------------
# EnvelopeEncryption.encrypt
# ---------------------------------------------------------------------------

def _envelope_encrypt(key_id: int, public_key_hex: str, plaintext: bytes, aad: bytes) -> bytes:
    """
    Mirrors EnvelopeEncryption.encrypt(key_id, public_key_hex, plaintext, aad).

    Envelope layout:
      [0]      version = 1
      [1]      key_id
      [2:4]    sealed_box length (uint16 LE) = 80
      [4:84]   sealed_box = ephemeral_pub(32) || poly1305_tag(16) || enc_key(32)
      [84:100] AES-GCM tag (16 bytes)
      [100:]   AES-GCM ciphertext (len(plaintext) bytes)

    Total = 100 + len(plaintext)
    """
    # --- Validate public key ---
    if len(public_key_hex) != 64:
        raise ValueError("public key must be 64 hex chars (32 bytes)")
    pubkey_bytes = bytes.fromhex(public_key_hex)

    # 1. Generate random AES-256 key (mirrors crypto.subtle.generateKey)
    aes_key = AESGCM.generate_key(bit_length=256)   # 32 bytes

    # 2. AES-256-GCM encrypt password
    #     IV = 12 zero bytes (matches JS: new Uint8Array(12))
    #     AAD = provided
    #     tagLen = 16 (cryptography's AESGCM default)
    aesgcm = AESGCM(aes_key)
    iv = b"\x00" * 12
    ct_and_tag = aesgcm.encrypt(iv, plaintext, aad)
    ciphertext = ct_and_tag[:-16]
    aes_tag = ct_and_tag[-16:]

    # 3. NaCl sealed box of the AES key
    #     tweetnacl-sealedbox-js.seal(aes_key, server_pubkey)
    #     = ephemeral_pub(32) || poly1305_tag(16) || enc_key(32) = 80 bytes
    sealed_box = SealedBox(PublicKey(pubkey_bytes)).encrypt(aes_key)

    # 4. Assemble envelope
    envelope = bytearray()
    envelope.append(1)                            # version = 1
    envelope.append(key_id & 0xFF)                # key_id
    envelope += struct.pack("<H", len(sealed_box))  # sealed_len = 80
    envelope += sealed_box                        # 80 bytes
    envelope += aes_tag                           # 16 bytes (tag BEFORE ciphertext)
    envelope += ciphertext                        # N bytes

    return bytes(envelope)


# ---------------------------------------------------------------------------
# FBBrowserPasswordEncryption.encryptPassword
# ---------------------------------------------------------------------------

def _fb_encrypt_password(
    key_id: int,
    password: str,
    public_key_hex: str,
    timestamp: str,
    version: int = VERSION,
    tag: str = TAG,
) -> str:
    plaintext = password.encode("utf-8")
    aad = timestamp.encode("utf-8")
    envelope = _envelope_encrypt(key_id, public_key_hex, plaintext, aad)
    b64 = base64.b64encode(envelope).decode("ascii")
    return f"{tag}:{version}:{timestamp}:{b64}"


# ---------------------------------------------------------------------------
# CAAWebPasswordEncryption.encryptPassword
# ---------------------------------------------------------------------------

def encrypt_password(public_key_hex: str, key_id: int, password: str) -> str:
    """
    Returns the Output: "#PWD_BROWSER:5:<timestamp>:<base64(envelope)>" string.
    """
    if not public_key_hex or not password or key_id is None:
        return None

    timestamp = str(int(time.time()))
    return _fb_encrypt_password(key_id, password, public_key_hex, timestamp)

