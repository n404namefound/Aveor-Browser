"""Release signing utility for Aveor Browser (Ed25519 + SHA-256).

Usage:
  python tools/sign_release.py --gen-key path/to/aveor_release_private.pem
  python tools/sign_release.py --version 1.1.1 --file dist/Aveor-Setup-1.1.1.exe --key path/to/aveor_release_private.pem
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def generate_keypair(private_key_out: Path) -> str:
    priv = Ed25519PrivateKey.generate()
    pem = priv.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    private_key_out.parent.mkdir(parents=True, exist_ok=True)
    private_key_out.write_bytes(pem)
    pub_hex = priv.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    ).hex()
    return pub_hex


def sign_release(version: str, installer_path: Path, private_key_path: Path, out_dir: Path) -> tuple[Path, Path]:
    priv = serialization.load_pem_private_key(private_key_path.read_bytes(), password=None)
    if not isinstance(priv, Ed25519PrivateKey):
        raise TypeError("Expected Ed25519 private key")

    sha256_hex = hashlib.sha256(installer_path.read_bytes()).hexdigest()
    size = installer_path.stat().st_size
    manifest = {
        "version": version.lstrip("vV"),
        "filename": installer_path.name,
        "sha256": sha256_hex,
        "size": size,
    }
    manifest_bytes = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
    sig_bytes = priv.sign(manifest_bytes)

    out_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = out_dir / "update.json"
    sig_path = out_dir / "update.json.sig"
    manifest_path.write_bytes(manifest_bytes)
    sig_path.write_bytes(sig_bytes)
    return manifest_path, sig_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Sign Aveor Browser release manifest (update.json)")
    parser.add_argument("--gen-key", type=Path, help="Generate a new Ed25519 private key PEM at this path")
    parser.add_argument("--version", help="Release version, e.g. 1.1.1")
    parser.add_argument("--file", type=Path, help="Path to Aveor-Setup-<version>.exe")
    parser.add_argument("--key", type=Path, help="Path to Ed25519 private key PEM")
    parser.add_argument("--out-dir", type=Path, default=None, help="Output directory (defaults to installer dir)")
    args = parser.parse_args()

    if args.gen_key:
        pub_hex = generate_keypair(args.gen_key)
        print(f"Private key saved to: {args.gen_key}")
        print(f"Public key hex (embed in power_tools.py): {pub_hex}")
        return

    if not (args.version and args.file and args.key):
        parser.error("Provide --gen-key OR (--version, --file, and --key)")

    out_dir = args.out_dir or args.file.parent
    manifest_path, sig_path = sign_release(args.version, args.file, args.key, out_dir)
    print(f"Created {manifest_path} and {sig_path}")


if __name__ == "__main__":
    main()
