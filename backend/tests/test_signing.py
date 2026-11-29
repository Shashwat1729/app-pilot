import json

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from apppilot.core.errors import IntegrityError
from apppilot.skills import signing
from apppilot.skills.package import export_package, inspect_package, require_integrity
from tests.test_hardening import _rewrite, build_skill


def test_signed_package_verifies_and_trust_is_a_local_choice(tmp_path):
    key = signing.load_or_create_key(tmp_path / "k")
    assert signing.load_or_create_key(tmp_path / "k").public_key().public_bytes_raw() == key.public_key().public_bytes_raw()  # persisted
    data = export_package(build_skill(irreversible=False), signing_key=key, signer_name="alice")
    _, i = inspect_package(data)
    assert i.signed and i.signature_valid and i.integrity_ok and not i.signer_trusted and any("unknown key" in w for w in i.warnings)
    fp = signing.public_info(key)["fingerprint"]
    _, i2 = inspect_package(data, trusted_signers={fp})
    assert i2.signer_trusted and i2.signer_name == "alice" and i2.signer_fingerprint == fp
    require_integrity(i2)


def test_unsigned_package_is_unsigned():
    _, i = inspect_package(export_package(build_skill(irreversible=False)))
    assert not i.signed and not i.signature_valid


def test_tampered_manifest_or_forged_signature_is_rejected():
    key = Ed25519PrivateKey.generate()
    data = export_package(build_skill(irreversible=False), signing_key=key)
    # change the manifest after signing -> signature no longer matches
    bad = _rewrite(data, lambda n, c: c.replace(b"package_format: 1", b"package_format: 2") if n.endswith("manifest.yaml") else c)
    _, i = inspect_package(bad)
    assert i.signed and not i.signature_valid
    with pytest.raises(IntegrityError):
        require_integrity(i)
    # attacker swaps in their own key and signature but keeps the claimed fingerprint
    other = Ed25519PrivateKey.generate()

    def swap(n, c):
        if n.endswith("signature.json"):
            s = json.loads(c)
            s["public_key"] = signing.public_info(other)["public_key"]
            return json.dumps(s).encode()
        return c
    _, i2 = inspect_package(_rewrite(data, swap))
    assert not i2.signature_valid
    # garbage signature file never raises
    _, i3 = inspect_package(_rewrite(data, lambda n, c: b"not json" if n.endswith("signature.json") else c))
    assert i3.signed and not i3.signature_valid
