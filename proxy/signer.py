# Ed25519 signer utilities
import os, base64
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives import serialization

KEY_PATH = os.getenv("ED25519_SK_FILE", "./keys/dev_ed25519_sk.pem")

def ensure_keypair():
    if not os.path.exists(KEY_PATH):
        sk = Ed25519PrivateKey.generate()
        pem = sk.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption()
        )
        os.makedirs(os.path.dirname(KEY_PATH), exist_ok=True)
        with open(KEY_PATH, "wb") as f:
            f.write(pem)
    return load_signer()

def load_signer():
    with open(KEY_PATH, "rb") as f:
        pem = f.read()
    sk = serialization.load_pem_private_key(pem, password=None)
    pk = sk.public_key()
    # Public key as URL-safe base64 for easy IDs
    pk_bytes = pk.public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw
    )
    signer_id = os.getenv("SIGNER_ID", "dev") + ":" + base64.urlsafe_b64encode(pk_bytes).decode("ascii").rstrip("=")
    return sk, signer_id
