"""管理可选 HTTPS 入口的本地证书生命周期。"""

import datetime as dt
import ipaddress
from taleshelf_factory.config import network, ENV
import os
from pathlib import Path
import ssl
import tempfile

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

HOME = ENV.parent / "data" / ".secrets" / "https"
PEM = serialization.Encoding.PEM
DAY = dt.timedelta(days=1)


def write(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        stream.write(data)
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def settings(home=HOME):
    return network(ENV if home == HOME else home / ".env", https=True)


def private(key):
    return key.private_bytes(PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())


def issue(now, days, address=None, issuer=None, signer=None):
    ca = issuer is None
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name(
        [x509.NameAttribute(NameOID.COMMON_NAME, "Factory private CA" if ca else "Factory HTTPS")]
    )
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name if ca else issuer.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=10))
        .not_valid_after(now + days * DAY)
        .add_extension(x509.BasicConstraints(ca, 0 if ca else None), True)
        .add_extension(x509.KeyUsage(not ca, False, False, False, False, ca, ca, False, False), True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key((signer or key).public_key()), False
        )
    )
    if not ca:
        cert = cert.add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.IPv4Address(address))]), False
        ).add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False)
    return cert.sign(signer or key, hashes.SHA256()).public_bytes(PEM) + private(key)


def provision(home=HOME):
    cfg = settings(home)
    now = dt.datetime.now(dt.timezone.utc)
    ca = home / "ca.pem"
    if not ca.exists():
        if any((home / n).exists() for n in ("client-ca.crt", "server.pem")):
            raise RuntimeError("Restore existing CA before continuing")
        with ca.open("xb") as f:
            f.write(issue(now, 1825))
    cert = x509.load_pem_x509_certificate(ca.read_bytes())
    public = home / "client-ca.crt"
    if public.exists() and public.read_bytes() != cert.public_bytes(PEM):
        raise ValueError("CA mismatch")
    write(public, cert.public_bytes(PEM))
    renew(home, cfg["bind"], now)


def renew(home, address, now):
    ca = (home / "ca.pem").read_bytes()
    issuer = x509.load_pem_x509_certificate(ca)
    path = home / "server.pem"
    if path.exists():
        cert = x509.load_pem_x509_certificate(path.read_bytes())
        cert.verify_directly_issued_by(issuer)
        names = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        if (
            cert.not_valid_after_utc > now + 30 * DAY
            and x509.IPAddress(ipaddress.IPv4Address(address)) in names
        ):
            return False
    if issuer.not_valid_after_utc < now + 90 * DAY:
        raise RuntimeError("Roll over the client CA before issuing a new certificate")
    key = serialization.load_pem_private_key(ca, None)
    if key.public_key() != issuer.public_key():
        raise ValueError("CA key mismatch")
    write(path, issue(now, 90, address, issuer, key))
    return True


def context(home=HOME, now=None, *, config=None):
    now = now or dt.datetime.now(dt.timezone.utc)
    cfg = config if config is not None else settings(home)
    renew(home, cfg["bind"], now)
    legacy = home / "migration.pem"
    path = home / "server.pem"
    if legacy.exists():
        old = x509.load_pem_x509_certificate(legacy.read_bytes())
        names = old.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        if (
            now < old.not_valid_after_utc - DAY
            and x509.IPAddress(ipaddress.IPv4Address(cfg["bind"])) in names
        ):
            path = legacy
    cert = x509.load_pem_x509_certificate(path.read_bytes())
    if not cert.not_valid_before_utc <= now < cert.not_valid_after_utc:
        raise ValueError("Invalid certificate dates")
    names = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    if x509.IPAddress(ipaddress.IPv4Address(cfg["bind"])) not in names:
        raise ValueError("Certificate address mismatch")
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.set_alpn_protocols(["http/1.1"])
    ctx.load_cert_chain(path)
    return ctx, path.name, cert.not_valid_after_utc


if __name__ == "__main__":
    if os.name == "posix":
        from taleshelf_factory.linux import private_directory, secrets_home

        settings()
        secrets_home(HOME.parents[1], create=True)
        private_directory(HOME, create=True)
    provision()
    print("Public client CA:", HOME / "client-ca.crt")
